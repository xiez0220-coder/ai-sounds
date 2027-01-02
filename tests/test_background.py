"""Fault injection on the real session dispatcher and job ledger, without model or device I/O.

Run with python -m pytest -q tests/test_background.py. Only local test doubles are used.
The integration check in tools.jobs_check measures the actual models and browser separately.
"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

from aisounds import dialogue
from aisounds.rtc import MUTE, Playout
from aisounds.security import Problem


def drain(session):
    result = []
    while not session.events.empty():
        result.append(session.events.get_nowait())
    return result


class Socket:
    def __init__(self):
        self.closed = False
        self.disconnected = asyncio.Event()
        self.send_json = AsyncMock()
        self.close = AsyncMock(side_effect=self.shutdown)

    async def shutdown(self, **kwargs):
        self.closed = True
        self.disconnected.set()

    async def receive(self, **kwargs):
        await self.disconnected.wait()
        return SimpleNamespace(type=aiohttp.WSMsgType.CLOSED)


@pytest.fixture
async def local_session(monkeypatch):
    sessions = []

    def new(workers):
        peer = SimpleNamespace(out=Playout(), end=asyncio.Event(), close=AsyncMock())
        llm = SimpleNamespace(busy=0, last_use=0, start=AsyncMock())
        gateway = SimpleNamespace(http=None, broker=None, note=Mock())
        monkeypatch.setattr(dialogue, "BrowserPeer", lambda receive: peer)
        s = dialogue.Session(SimpleNamespace(gateway=gateway, llm=llm), Socket())
        s.listener = SimpleNamespace(reset=Mock(), close=AsyncMock())
        s.jobs.workers = workers
        s.ready = True
        sessions.append(s)
        return s

    yield new
    for s in sessions:
        await asyncio.wait_for(s.close(), 2)


async def test_dispatch_rejects_bad_job_requests_without_creating_tasks(local_session):
    action = AsyncMock(return_value="complete")
    s = local_session({"models": action})
    valid = {"type": "submit", "job_id": "check_1", "job": "models"}
    s.ready = False
    with pytest.raises(Problem, match="not_ready"):
        await s.handle(valid)
    s.ready = True
    for changes, code in [
        ({"job_id": ""}, "invalid_request_id"),
        ({"job_id": "p" * 65}, "invalid_request_id"),
        ({"job_id": "../job"}, "invalid_request_id"),
        ({"job": "other"}, "job_denied"),
        ({"job": []}, "job_denied"),
        ({"path": "unknown"}, "invalid_fields"),
        *[
            ({"timeout": t}, "bad_deadline")
            for t in (0, -1, True, None, 181, float("inf"), float("nan"), "1")
        ],
    ]:
        with pytest.raises(Problem, match=code):
            await s.handle({**valid, **changes})
    for task in ("status", "cancel_job"):
        with pytest.raises(Problem, match="unknown_job"):
            await s.handle({"type": task, "job_id": "old"})
    assert not s.jobs.jobs and s.events.empty()
    action.assert_not_called()


async def test_cancel_before_first_poll_and_terminal_replays(local_session):
    worker = AsyncMock(return_value="must not run")
    s = local_session({"models": worker, "project": worker})
    op = {"type": "submit", "job_id": "x", "job": "project"}
    await s.handle(op)
    job = s.jobs.get("x")
    await s.handle({"type": "cancel_job", "job_id": "x"})
    await asyncio.gather(job.task, return_exceptions=True)
    worker.assert_not_called()
    assert job.state == "cancelled"
    revision = job.version
    drain(s)
    for repeat in (op, {"type": "cancel_job", "job_id": "x"}, {"type": "status", "job_id": "x"}):
        await s.handle(repeat)
    replies = drain(s)
    assert len(replies) == 3 and all(
        e["revision"] == revision and e["status"] == "cancelled" for e in replies
    )
    assert all(e["session_id"] == s.ident and e["source_turn"] == 0 for e in replies)
    assert len({e["sequence"] for e in replies}) == 3
    with pytest.raises(Problem, match="duplicate_job"):
        await s.handle({**op, "job": "models"})
    worker.assert_not_called()


async def test_two_queries_have_independent_failure_and_capacity(local_session):
    blocker = asyncio.Event()

    async def slow(report):
        report(35)
        await blocker.wait()
        return "done"

    async def offline(report):
        report(55)
        raise ConnectionError("private error text")

    s = local_session({"models": slow, "project": offline})
    pending = s.jobs.submit("a", "models")
    failed = s.jobs.submit("b", "project")
    with pytest.raises(Problem, match="job_running") as caught:
        s.jobs.submit("c", "models")
    assert caught.value.status == 429
    await failed.task
    assert pending.state == "running" and failed.state == "failed"
    assert "private error" not in repr(drain(s))
    blocker.set()
    await pending.task
    assert pending.state == "completed" and pending.detail == "done"
    # Only a new distinct ID consumes a slot. Replays still work at capacity.
    for index in range(62):
        await s.jobs.submit(f"q{index}", "models").task
    assert len(s.jobs.jobs) == 64 and s.jobs.submit("a", "models") is pending
    with pytest.raises(Problem, match="session_task_limit"):
        s.jobs.submit("overflow", "project")
    assert not s.peer.end.is_set()


async def test_duplicate_progress_cannot_overflow_event_queue(local_session):
    async def repeats(report):
        for _ in range(s.events.maxsize + 5):
            report(20)
        report(10)
        return "complete"

    s = local_session({"models": repeats})
    await s.jobs.submit("one", "models").task
    assert not s.peer.end.is_set()
    events = drain(s)
    assert [e["percent"] for e in events] == [0, 20, 100]
    assert [e["revision"] for e in events] == [1, 2, 3]
    assert events[-1]["status"] == "completed"


async def test_backpressure_closes_the_affected_peer_only(local_session):
    a, b = local_session({}), local_session({})
    limit = a.events.maxsize
    assert 0 < limit < 10000
    for i in range(limit + 2):
        a.emit("delta", text=str(i))
    assert a.peer.end.is_set() and a.events.qsize() <= limit
    await b.handle({"type": "ping"})
    assert not b.peer.end.is_set() and drain(b)[0]["type"] == "pong"


async def test_timeout_is_published_while_worker_ignores_cancellation(local_session):
    cancelled = asyncio.Event()
    release = asyncio.Event()

    async def stalled(report):
        report(10)
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            report(92)
            await release.wait()
        return "stale result"

    s = local_session({"models": stalled})
    job = s.jobs.submit("timeout", "models", timeout=0.05)
    try:
        await asyncio.wait_for(cancelled.wait(), 1)
        # The callback is still waiting. The timer must be independent of its exit.
        await asyncio.wait({job.task}, timeout=0.20)
        assert job.state == "timeout" and job.progress == 10
        events = drain(s)
        assert events[-1]["status"] == "timeout"
        assert not any(e["percent"] > 10 or "stale result" in e["result"] for e in events)
    finally:
        release.set()
        await asyncio.gather(job.task, return_exceptions=True)
        await asyncio.sleep(0)
    assert s.events.empty() and job.state == "timeout"


async def test_timed_out_adapter_can_fail_after_retry_without_modifying_it(local_session):
    release = asyncio.Event()
    abandoned = asyncio.Event()
    exited = asyncio.Event()
    attempts = 0

    async def worker(report):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            return "new result"
        try:
            await release.wait()
        except asyncio.CancelledError:
            abandoned.set()
            await release.wait()
            report(98)
            exited.set()
            raise ConnectionError("not for display") from None

    s = local_session({"project": worker})
    slow = s.jobs.submit("previous", "project", timeout=0.05)
    try:
        await asyncio.wait_for(abandoned.wait(), 1)
        assert slow.state == "timeout"
        drain(s)
        again = s.jobs.submit("retry", "project")
        await asyncio.wait_for(again.task, 1)
        assert again.state == "completed" and again.detail == "new result"
    finally:
        release.set()
        await asyncio.wait_for(exited.wait(), 1)
        await asyncio.sleep(0)
    assert not s.jobs.executing
    assert {e["job_id"] for e in drain(s)} == {"retry"}
    assert slow.state == "timeout" and again.state == "completed"


async def test_user_stop_does_not_cancel_background_or_expose_late_result(local_session, monkeypatch):
    working = asyncio.Event()
    finish = asyncio.Event()
    talking = asyncio.Event()

    async def worker(report):
        working.set()
        await finish.wait()
        report(89)
        return "previous turn result"

    async def stream(broker, owner, ticket, audio, generation, tokens, clock, delta, mark):
        await delta("current turn")
        talking.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(dialogue, "speak_answer", stream)
    s = local_session({"models": worker})
    await s.handle({"type": "prompt", "text": "检查本机模型。"})
    await asyncio.wait_for(working.wait(), 1)
    (background,) = s.jobs.jobs.values()
    assert background.turn == 1
    await s.handle({"type": "prompt", "text": "你好。"})
    await asyncio.wait_for(talking.wait(), 1)
    await s.handle({"type": "stop"})
    await asyncio.gather(s.reply, return_exceptions=True)
    assert background.state == "running"
    assert s.front.llm.busy == 0
    await s.handle({"type": "clear"})
    assert s.turn > background.turn
    drain(s)
    finish.set()
    await background.task
    arrived = drain(s)
    assert arrived and all(e["type"] == "job" and e["history_only"] for e in arrived)
    assert all(
        e["source_turn"] == 1 and e["turn_id"] == s.turn and e["session_id"] == s.ident for e in arrived
    )
    assert arrived[-1]["result"] == "previous turn result" and not s.history
    assert s.peer.out.take() == MUTE


async def test_shutdown_detaches_stalled_worker_and_releases_resources(local_session):
    started = asyncio.Event()
    release = asyncio.Event()
    ended = asyncio.Event()

    async def stalled(report):
        started.set()
        try:
            # Ignore repeated cancellation from both the supervisor and close().
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue
            report(97)
        finally:
            ended.set()
        return "finished after shutdown"

    s = local_session({"project": stalled})
    job = s.jobs.submit("old", "project")
    await asyncio.wait_for(started.wait(), 1)
    drain(s)
    closes = [asyncio.create_task(s.close()) for _ in range(2)]
    try:
        _, waiting = await asyncio.wait(closes, timeout=1)
        assert not waiting and s.closed.is_set()
        assert job.state == "cancelled"
        assert s.jobs.closed and not s.ready
        s.listener.close.assert_awaited_once()
        s.peer.close.assert_awaited_once()
        s.ws.close.assert_awaited_once()
        with pytest.raises(Problem, match="closed"):
            s.jobs.submit("after", "project")
    finally:
        release.set()
        await asyncio.gather(*closes)
        await asyncio.wait_for(ended.wait(), 1)
    assert not drain(s)


async def test_same_id_on_successive_sessions_cannot_accept_old_callback(local_session):
    callbacks = []

    async def first(report):
        callbacks.append(report)
        return "old"

    async def second(report):
        callbacks.append(report)
        return "new"

    old = local_session({"project": first})
    previous = old.jobs.submit("same", "project")
    await previous.task
    await old.close()
    drain(old)
    fresh = local_session({"project": second})
    assert fresh.ident != old.ident
    with pytest.raises(Problem, match="unknown_job"):
        await fresh.handle({"type": "status", "job_id": "same"})
    current = fresh.jobs.submit("same", "project")
    fresh.jobs.update(replace(previous, state="running"), "failed", 100, "old")
    callbacks[0](90)
    await current.task
    events = drain(fresh)
    assert not drain(old)
    assert all(e["session_id"] == fresh.ident and "old" not in e["result"] for e in events)
    assert events[-1]["result"] == "new" and current.state == "completed"


async def test_writing_to_disconnected_socket_stops_receive_loop(local_session):
    s = local_session({})
    s.ws.send_json.side_effect = ConnectionResetError()
    loop = asyncio.create_task(s.run())
    try:
        _, waiting = await asyncio.wait({loop}, timeout=0.7)
        assert not waiting and s.ws.closed
    finally:
        s.ws.disconnected.set()
        await asyncio.gather(loop, return_exceptions=True)
    s.ws.send_json.assert_awaited_once()


@pytest.mark.parametrize("command", ["stop", "clear", "new_turn"])
async def test_delayed_generator_cannot_reopen_cancelled_turn(local_session, monkeypatch, command):
    started = asyncio.Event()
    release = asyncio.Event()

    async def late(broker, owner, ticket, audio, generation, tokens, clock, delta, mark):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            await delta("obsolete")
            await mark("synthesized")
            return "obsolete", 1

    monkeypatch.setattr(dialogue, "speak_answer", late)
    s = local_session({})
    await s.handle({"type": "prompt", "text": "你好"})
    await asyncio.wait_for(started.wait(), 1)
    reply = s.reply
    if command == "new_turn":
        await s.handle({"type": "prompt", "text": "停一下"})
    else:
        await s.handle({"type": command})
    drain(s)
    release.set()
    await asyncio.gather(reply, return_exceptions=True)
    events = drain(s)
    assert [(e["type"], e["turn_id"]) for e in events] == [("released", 1)]
    assert events[0]["release_ms"] >= 0
    assert s.front.llm.busy == 0 and not s.history


async def test_two_cancellations_keep_distinct_release_timestamps(local_session, monkeypatch):
    # Releasing the second turn first must not overwrite the first turn's clock.
    t = 100.0
    entered = asyncio.Queue()
    releases = {}

    async def stalled(broker, owner, ticket, audio, generation, tokens, clock, delta, mark):
        releases[ticket] = asyncio.Event()
        entered.put_nowait(ticket)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await releases[ticket].wait()
            raise

    monkeypatch.setattr(dialogue, "speak_answer", stalled)
    monkeypatch.setattr(dialogue, "now", lambda: t)
    s = local_session({})
    turns = []
    for end in (100.1, 100.8):
        await s.handle({"type": "prompt", "text": "你好"})
        ticket = await asyncio.wait_for(entered.get(), 1)
        turns.append((ticket, s.reply))
        t = end
        await s.handle({"type": "stop"})
    drain(s)
    for (ticket, task), timepoint in zip(reversed(turns), (100.9, 101.0), strict=True):
        t = timepoint
        releases[ticket].set()
        await asyncio.gather(task, return_exceptions=True)
    assert [(e["turn_id"], e["request_id"], e["release_ms"]) for e in drain(s)] == [
        (2, turns[1][0], 100),
        (1, turns[0][0], 900),
    ]
    assert not s.cancel_at and not s.outstanding and s.front.llm.busy == 0


async def test_old_generation_error_cannot_clear_new_audio(local_session, monkeypatch):
    entered = asyncio.Queue()
    retired = asyncio.Event()
    payload = b"\x11\x12" * 3200
    accepted = []

    async def generate(broker, owner, ticket, audio, generation, tokens, clock, delta, mark):
        accepted.append(audio.feed(generation, payload))
        entered.put_nowait(generation)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await retired.wait()
            accepted.append(audio.feed(generation, payload))
            raise ConnectionError("stale response")

    monkeypatch.setattr(dialogue, "speak_answer", generate)
    s = local_session({})
    await s.handle({"type": "prompt", "text": "第一句"})
    old = await asyncio.wait_for(entered.get(), 1)
    previous = s.reply
    await s.handle({"type": "prompt", "text": "第二句"})
    new = await asyncio.wait_for(entered.get(), 1)
    assert new > old
    tickets = {e["turn_id"]: e["request_id"] for e in drain(s) if e["type"] == "thinking"}
    assert set(tickets) == {1, 2} and tickets[1] != tickets[2]
    retired.set()
    await asyncio.gather(previous, return_exceptions=True)
    assert accepted == [True, True, False]
    assert s.in_reply and s.peer.out.generation == new and s.peer.out.pcm == payload
    # A transport failure during cancellation still owes one release for its
    # original request. It must not replace the active reply with an error.
    (released,) = drain(s)
    assert released["type"] == "released" and released["turn_id"] == 1
    assert released["request_id"] == tickets[1] and released["release_ms"] >= 0
    assert s.front.llm.busy == 1 and not s.history
    await s.handle({"type": "stop"})
    await asyncio.gather(s.reply, return_exceptions=True)
    assert not s.peer.out.pcm and s.front.llm.busy == 0
    events = drain(s)
    assert [e["type"] for e in events] == ["interrupted", "idle", "released"]
    assert events[-1]["turn_id"] == 2 and events[-1]["request_id"] == tickets[2]


async def test_job_budget_begins_on_first_worker_poll(local_session, monkeypatch):
    from aisounds import jobs

    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(perf_counter=lambda: clock.now))

    async def work(report):
        report(10)
        clock.now += 2
        report(90)
        return "late"

    session = local_session({"project": work})
    job = session.jobs.submit("delayed", "project", timeout=1)
    # Run between the supervisor starting and the worker being polled.
    asyncio.get_running_loop().call_soon(setattr, clock, "now", 5.0)
    await asyncio.wait_for(job.task, 1)
    assert job.state == "timeout" and job.progress == 10
