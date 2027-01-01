"""In-memory UI, clock and export fixtures. No browser, model, server or private data.
Run python -m pytest -q tests/test_guide_session.py before a silent rehearsal.
"""

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.test_device_export import export as full_export
from tools import guide_session as guide


class MemoryPath:
    def __init__(self, data, name="guide"):
        self.data = data
        self.name = name

    def __truediv__(self, name):
        return MemoryPath(self.data, self.name + "/" + name)

    def exists(self):
        return self.name in self.data

    def read_bytes(self):
        return self.data[self.name]


@pytest.fixture
def rehearsal(monkeypatch):
    def save(path, obj):
        path.data[path.name] = json.dumps(obj, allow_nan=False).encode()

    monkeypatch.setattr(guide, "save_json", save)
    monkeypatch.setattr(guide, "folder_for", lambda _: None)
    monkeypatch.setattr(guide, "provenance", dict)
    bank = {k: {"sha256": k} for k in guide.auditor.KEYS if not k.startswith("E")}
    return guide.Guide(MemoryPath({}), "fixture", bank, False)


def test_protocol():
    full = guide.schedule(False)
    first = ["Q01", "I01", "B01", "P01", "E01"]
    assert guide.schedule(True) == {"headset": first, "speaker": first[1:]}
    for mode, groups in (("headset", "QIBPE"), ("speaker", "IBPE")):
        assert full[mode] == [
            f"{prefix}{i:02}"
            for prefix in groups
            for i in range(1, {"Q": 30, "I": 20, "B": 20, "P": 10, "E": 10}[prefix] + 1)
        ]


def test_perfect_browser_fixture_still_requires_human_listening():
    raw = full_export()
    original = deepcopy(raw)
    report, audit = guide.marked(raw)
    assert raw == original
    for view in (report, audit):
        assert view["synthetic"] and view["manual_review_required"]
        for key in (
            "physical",
            "human",
            "hardware",
            "hardware_verified",
            "human_review",
            "independent_verification",
            "export_complete",
        ):
            assert view[key] is False
    assert not guide.auditor.audit_bytes(json.dumps(report).encode())["export_complete"]


def test_missing_and_failed_attempts_stay_separate():
    raw = full_export()
    raw["records"][0].update(passed=False)
    raw["records"][1].update(complete=False)
    raw["records"].pop(2)
    rows = [
        {"mode": "headset", "key": k, "enabled": enabled, "status": status, "raw_events": 1}
        for k, enabled, status in [
            ("Q01", False, "clicked"),
            ("Q02", True, "clicked"),
            ("Q03", None, "timeout"),
            ("Q04", None, "aborted"),
        ]
    ]
    stats = guide.summarize(guide.schedule(False), rows, guide.marked(raw))
    h = stats["headset"]
    assert h["failed"] == ["Q01"]
    assert h["measurement_gaps"] == ["Q02"]
    assert h["missing"] == h["timeouts"] == ["Q03"]
    assert h["aborted"] == ["Q04"] and not h["order_and_scores_match"]
    assert h["not_attempted"][0] == "Q05"
    unavailable = guide.summarize(guide.schedule(False), rows)["speaker"]
    assert unavailable["missing"] is None and unavailable["submitted"] is None


def sample(seconds, seq=3):
    link = full_export()["sessions"][0]
    link.update(seconds=seconds, received_frames=50 * seconds, send_frames=50 * seconds, max_tx_gap_ms=44)
    return {"sequence": seq, "observed": 250 + seconds * 1000, "session_id": "local", "rtc": link}


READY = {"sequence": 1, "observed": 250, "session_id": "local"}


@pytest.mark.parametrize(
    "error", ["too_short", "another_call", "stale", "old_counter", "clock", "frame_loss"]
)
def test_bad_or_stale_stats(error):
    event = sample(904 if error == "too_short" else 906)
    snap = event["rtc"].copy()
    if error == "another_call":
        event["session_id"] = "other"
    if error == "stale":
        event["sequence"] = 2
    if error == "old_counter":
        snap["send_frames"] -= 1
    if error == "clock":
        snap["seconds"] += 5
    if error == "frame_loss":
        event["rtc"]["error"] = "stalled"
    with pytest.raises(ValueError):
        guide.verify_stats(READY, [event], 3, snap, 905)


async def test_wait_until_905_on_one_call(rehearsal):
    rehearsal.sessions["headset"] = {}
    lab = SimpleNamespace(
        index=AsyncMock(return_value=10),
        wait=AsyncMock(side_effect=[sample(899, 2), sample(904, 3), sample(905, 4)]),
    )
    cutoff, minimum = await rehearsal.refresh(lab, READY, "headset")
    assert cutoff == 4 and minimum == 905 and lab.wait.await_count == 3
    assert all(call.args == ("stats", 10) for call in lab.wait.await_args_list)


async def test_whole_schedule_one_attempt_per_key(monkeypatch, rehearsal):
    raw = full_export()
    samples = [sample(907), sample(301)]
    for index, event in enumerate(samples):
        event["rtc"].update(
            mode=raw["sessions"][index]["mode"], call_number=index + 1, observed_15min=index == 0
        )
        raw["sessions"][index] = event["rtc"]
    lab = SimpleNamespace(
        js_errors=[],
        local=lambda: True,
        ready_s=1,
        mode=None,
        page=SimpleNamespace(click=AsyncMock(), wait_for_selector=AsyncMock()),
        stop=AsyncMock(),
        index=AsyncMock(return_value=0),
        snapshot=AsyncMock(return_value=([{"type": "example"}], {})),
    )
    calls = []
    attempts = []

    async def start(mode):
        lab.mode = mode
        calls.append(mode)
        return {**READY, "mode": mode, "local": True}

    async def play(actor, kind, i, *_):
        prefix = guide.auditor.GROUPS[kind][0]
        key = f"{prefix}{i + 1:02}"
        attempts.append((actor.mode, key))
        return {"id": key, "mode": actor.mode, "enabled": True}

    async def download(_, dest, label):
        assert label in {"headset", "guide"}
        data = deepcopy(raw)
        if label == "headset":
            data["sessions"] = data["sessions"][:1]
            data["records"] = data["records"][:90]
            del data["summary"]["speaker"]
        return data

    lab.start = start
    lab.state = AsyncMock(side_effect=[{"live": 1, "realMic": False, "syntheticCalls": n} for n in (1, 2)])
    lab.wait = AsyncMock(side_effect=samples)
    lab.page.evaluate = AsyncMock(side_effect=[[samples[0]], [samples[1]]])
    monkeypatch.setattr(guide.device_check, "play_case", play)
    monkeypatch.setattr(guide.device_check, "export", download)
    await rehearsal.exercise(lab)
    assert calls == ["headset", "speaker"] and lab.stop.await_count == 2
    assert attempts == [(row["mode"], row["key"]) for row in raw["records"]]
    assert len(attempts) == len(set(attempts)) == 150
    stats = guide.summarize(rehearsal.plan, rehearsal.rows, rehearsal.snapshot)
    assert guide.machine_checks(stats, rehearsal.snapshot[1], False)
    assert all((rehearsal.dest / f"{m}-{k}.json").exists() for m, k in attempts)
    assert not json.loads((rehearsal.dest / "guide-synthetic-audit.json").read_bytes())["export_complete"]
    assert json.loads((rehearsal.dest / "guide-synthetic-export.json").read_bytes())["synthetic"]
    with pytest.raises(ValueError, match="duplicate"):
        await rehearsal.attempt(lab, "speaker", "E10")


async def test_timeout_retains_raw_evidence_and_never_retries(monkeypatch, rehearsal):
    lab = SimpleNamespace(
        index=AsyncMock(return_value=0),
        quiet=AsyncMock(),
        page=SimpleNamespace(click=AsyncMock(), is_visible=AsyncMock(return_value=True)),
        snapshot=AsyncMock(return_value=([{"type": "partial"}], {})),
    )
    play = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(guide.device_check, "play_case", play)
    await rehearsal.attempt(lab, "headset", "Q01")
    assert play.await_count == 1 and rehearsal.rows[0]["status"] == "timeout"
    assert json.loads((rehearsal.dest / "headset-Q01.json").read_bytes())["observation"]["events"]
    assert lab.page.click.await_args.args == ("#testReset",)


async def test_stop_prevents_new_connection(rehearsal):
    rehearsal.dest.data["guide/STOP"] = b""
    lab = SimpleNamespace(start=AsyncMock())
    with pytest.raises(InterruptedError):
        await rehearsal.supervise(lab)
    lab.start.assert_not_awaited()


@pytest.mark.parametrize("fault", [TimeoutError, ConnectionError])
async def test_watchdog_stops_instead_of_reconnecting(fault, rehearsal):
    stopped = asyncio.Event()

    async def pending(lab):
        rehearsal.active = "headset"
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    rehearsal.exercise = pending
    rehearsal.limit = 0.02 if fault is TimeoutError else 5
    lab = SimpleNamespace(page=SimpleNamespace(evaluate=AsyncMock(return_value=False)))
    with pytest.raises(fault):
        await rehearsal.supervise(lab)
    assert stopped.is_set()
