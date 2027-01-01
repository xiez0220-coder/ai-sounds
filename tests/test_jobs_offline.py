"""No live browser, network or media required. python -m pytest -q tests/test_jobs_offline.py"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from tools.jobs_check import temporary_offline, verify_cutover


def fake_page():
    context = SimpleNamespace(set_offline=AsyncMock())
    page = SimpleNamespace(
        context=context, evaluate=AsyncMock(return_value=True), wait_for_function=AsyncMock()
    )
    context.pages = [page]
    return page


async def test_temporary_context_is_the_only_offline_target():
    page = fake_page()
    async with temporary_offline(page):
        page.context.set_offline.assert_awaited_once_with(True)
    assert page.context.set_offline.await_args_list == [call(True), call(False)]
    for extra_page in [True, False]:
        page = fake_page()
        if extra_page:
            page.context.pages.append(object())
        else:
            page.evaluate.return_value = False
        with pytest.raises(RuntimeError, match="disposable"):
            async with temporary_offline(page):
                pytest.fail("Unsafe page accepted")
        page.context.set_offline.assert_not_called()


@pytest.mark.parametrize("failure", ["switch", "observation", "check"])
async def test_even_partial_offline_switch_is_restored(failure):
    page = fake_page()
    if failure == "switch":
        page.context.set_offline.side_effect = [TimeoutError(), None]
    elif failure == "observation":
        page.wait_for_function.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        async with temporary_offline(page):
            assert failure == "check"
            raise TimeoutError
    assert page.context.set_offline.await_args_list == [call(True), call(False)]


async def test_cancellation_restores_scheduler_context():
    page = fake_page()
    started = asyncio.Event()

    async def run():
        async with temporary_offline(page):
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(run())
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert page.context.set_offline.await_args_list == [call(True), call(False)]


def recovery_events():
    def wire(seq, kind, **fields):
        return {"session_id": "current", "sequence": seq, "type": kind, "turn_id": int(seq > 8), **fields}

    def progress(seq, done):
        return wire(
            seq,
            "job",
            job="project",
            job_id="reused",
            source_turn=0,
            history_only=False,
            status="completed" if done else "running",
            revision=2 if done else 1,
            percent=100 if done else 0,
            result="project check" if done else "",
        )

    quiet = [
        wire(1, "hello"),
        wire(2, "ready"),
        wire(3, "error", error="unknown_job"),
        wire(4, "error", error="unknown_job"),
        progress(5, False),
        progress(6, True),
        progress(7, True),
        progress(8, True),
    ]
    answer = [
        wire(9, "final", metrics={}),
        wire(10, "thinking", request_id="new"),
        wire(11, "delta", text="三加五等于八。"),
        wire(12, "synthesized"),
        {"type": "render_start"},
        {"type": "render_end"},
        wire(13, "generated", request_id="new"),
        wire(14, "done", request_id="new"),
    ]
    return quiet, answer


def check(quiet, answer):
    return verify_cutover(quiet, answer, "current", "abandoned", "old", "reused")


def test_reconnect_accepts_only_one_session_and_one_fresh_reply():
    quiet, answer = recovery_events()
    result = check(quiet, answer)
    assert result["fresh_voice_turn"] and result["no_old_activity"]
    assert result["rejected_old_operations"] == 2 and result["stable_terminal_replies"] == 3
    with pytest.raises(AssertionError):
        check(quiet + [{"type": "render_start"}], answer)
    with pytest.raises(AssertionError):
        check(quiet, answer[:4] + answer[5:])
    with pytest.raises(AssertionError):
        check(quiet[:-1], answer)
    with pytest.raises(AssertionError):
        check(quiet, answer + [dict(answer[-1], sequence=15)])


@pytest.mark.parametrize(
    ("part", "index", "mutation"),
    [
        ("quiet", 2, {"error": "unknown_action"}),
        ("quiet", 4, {"job_id": "abandoned"}),
        ("quiet", 5, {"revision": 3}),
        ("quiet", 6, {"result": "changed payload"}),
        ("quiet", 7, {"history_only": True}),
        ("quiet", 7, {"sequence": 7}),
        ("quiet", 7, {"status": "running"}),
        ("quiet", 7, {"job": "models"}),
        ("answer", 0, {"metrics": {"typed": True}}),
        ("answer", 1, {"request_id": "old"}),
        ("answer", 2, {"text": "八 SHA-256"}),
        ("answer", 2, {"text": "八 project check"}),
        ("answer", 3, {"session_id": "stale"}),
        ("answer", 4, {"type": "disconnected"}),
        ("answer", 6, {"turn_id": 9}),
        ("answer", 7, {"request_id": "other"}),
    ],
)
def test_reconnect_fails_closed_for_stale_traffic_and_missing_isolation(part, index, mutation):
    quiet, answer = recovery_events()
    (quiet if part == "quiet" else answer)[index].update(mutation)
    with pytest.raises(AssertionError):
        check(quiet, answer)
