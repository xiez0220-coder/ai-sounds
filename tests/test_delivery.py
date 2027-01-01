"""Check G01–G04 report rejection cases offline. python -m pytest tests/test_delivery.py"""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tools import device_check
from tools.audit_delivery import read, task_evidence


def evidence():
    events = []

    def event(kind, at, sid="a", **values):
        events.append({"at": at, "type": kind, "session_id": sid, "sequence": len(events) + 1, **values})

    def job(i, status, percent, rev, t, turn=1):
        event(
            "job",
            t,
            job_id=i,
            job="models" if i != "p" else "project",
            status=status,
            percent=percent,
            source_turn=1,
            turn_id=turn,
            revision=rev,
            history_only=turn > 1,
            result="SHA-256" if percent == 100 else "",
        )

    for i, name in enumerate(["cancelled", "timeout", "completed"]):
        ident = "p" if name == "completed" else str(i)
        job(ident, "running", 0, 1, i * 3)
        job(ident, name, 100 if name == "completed" else 22, 2, i * 3 + 1)
    job("p", "completed", 100, 2, 8)
    event("error", 9, error="job_denied")
    job("m", "running", 0, 1, 10)
    event("thinking", 11, turn_id=2)
    job("m", "running", 22, 2, 12, 2)
    event("render_start", 13)
    event("interrupted", 14, turn_id=2)
    job("m", "running", 80, 3, 15, 3)
    event("released", 16, turn_id=2, release_ms=2)
    job("m", "completed", 100, 4, 17, 3)
    info = {
        "passed": True,
        "physical": False,
        "muted": True,
        "requests_local": True,
        "reconnect_isolated": True,
        "mute_recovery": True,
        "other_session": 409,
        "cli_cannot_join": 403,
        "dedup": True,
        "denied_unknown_job": True,
        "cancel": True,
        "interleaved": {
            "job_ms": 7,
            "audio_ms": 3,
            "interrupted_ms": 4,
            "release_ms": 2,
            "progress_events": 4,
        },
        "browser_offline": {
            "passed": True,
            "in_flight_job_and_playout": True,
            "offline_observed": True,
            "gateway_remained_up": True,
            "media_released_while_offline": True,
            "new_session": True,
            "no_old_activity": True,
            "fresh_voice_turn": True,
            "rejected_old_operations": 2,
            "disconnect_method": "hangup_while_offline",
            "scope": "temporary_playwright_context",
            "physical_network_changed": False,
            "http_before": 200,
            "http_restored": 200,
            "http_offline": 200,
            "stable_terminal_replies": 3,
            "visible_result_rows": 1,
            "http_interrupted": False,
            "loopback_pong": True,
        },
    }
    first = [
        {"type": k, "session_id": "a", "sequence": i, "at": i - 3}
        for i, k in enumerate(("hello", "ready"), start=1)
    ]
    for e in events:
        e["sequence"] += 2
    events = first + events + [{"type": "disconnected", "at": 18}]
    for i, sid in enumerate(("b", "c")):
        event("hello", 20 + i * 6, sid)
        event("ready", 21 + i * 6, sid)
        event("error", 22 + i * 6, sid, error="unknown_job")
        if i:
            event("error", 23 + i * 6, sid, error="unknown_job")
        events.append({"type": "disconnected", "at": 24 + i * 6})
    return events, info


def test_describe_browser_instead_of_claiming_physical_disconnection():
    result = task_evidence(*evidence())
    assert all(item["passed"] for item in result.values())
    assert result["G03"]["loopback_ws_pong"] and not result["G03"]["automatic_disconnect"]
    assert "job_id" not in str(result) and "session_id" not in str(result) and "SHA-256" not in str(result)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("stable_terminal_replies", 2),
        ("visible_result_rows", 2),
        ("fresh_voice_turn", False),
        ("media_released_while_offline", False),
        ("physical_network_changed", True),
        ("http_restored", 500),
        ("scope", "unidentified"),
        ("rejected_old_operations", 0),
    ],
)
def test_no_credit_for_incomplete_or_ambiguous_reconnection(key, value):
    raw, info = evidence()
    info["browser_offline"][key] = value
    assert not task_evidence(raw, info)["G03"]["passed"]


def test_changed_terminal_is_rejected():
    events, info = evidence()
    events[8]["result"] = "other"
    with pytest.raises(ValueError):
        task_evidence(events, info)


def test_both_recoveries_are_required():
    events, info = evidence()
    for code in ("hello", "ready", "disconnected"):
        broken = events.copy()
        broken.pop(next(i for i, event in enumerate(broken) if event["type"] == code))
        assert not task_evidence(broken, info)["G03"]["passed"]


def test_voice_during_job_and_late_result_checked_independently():
    events, info = evidence()
    events[14]["turn_id"] = 8
    assert not task_evidence(events, info)["G02"]["passed"]
    events, info = evidence()
    events[17]["history_only"] = False
    assert not task_evidence(events, info)["G02"]["passed"]
    events, info = evidence()
    info["interleaved"]["audio_ms"] = 200
    assert not task_evidence(events, info)["G02"]["passed"]


@pytest.mark.parametrize(
    "name",
    [
        "../x",
        "jobs-00000000-111111/../../x",
        "jobs-00000000-111111.txt",
        "devices-20270101-000000",
        None,
        123,
    ],
)
def test_private_batches_have_bounded_syntax(name):
    with pytest.raises(ValueError):
        read(name, "jobs")


@pytest.mark.parametrize("kind", ["latency", "interrupt", "feedback", "pause", "echo"])
def test_same_mode_reconnect_starts_with_unmarked_options(kind):
    prefix, total = device_check.GROUPS[kind]
    labels = [f"{prefix}{i:02}" for i in range(1, total + 1)]
    text = f"扬声器 · {prefix}01　本次已记录 0 / {total}"
    blank = device_check.check_progress(kind, text, labels, "0", [])
    assert blank["recorded"] == 0 and blank["selected"] == labels[0]
    labels[0] += " · 已测"
    with pytest.raises(AssertionError):
        device_check.check_progress(kind, text, labels, "0", [])


def test_only_the_new_q02_counts_and_q01_is_next():
    labels = [f"Q{i:02}" for i in range(1, 31)]
    labels[1] += " · 已测"
    text = "扬声器 · Q01　本次已记录 1 / 30"
    shown = device_check.check_progress("latency", text, labels, "0", ["Q02"])
    assert shown == {"recorded": 1, "total": 30, "tested": ["Q02"], "selected": "Q01"}
    for stale, selected in [(text.replace("1 /", "2 /"), "0"), (text, "2")]:
        with pytest.raises(AssertionError):
            device_check.check_progress("latency", stale, labels, selected, ["Q02"])


def review_history():
    call = {"mode": "speaker", "call_number": 1}
    entry = {**call, "kind": "latency", "key": "Q01"}
    return {
        "sessions": [call],
        "records": [{**entry, "passed": False}, {**entry, "passed": True}],
        "summary": {"attempts": 2},
    }


@pytest.mark.parametrize("fault", ["drop_failure", "order", "owner", "key", "score", "session"])
def test_same_mode_keeps_every_attempt_and_appends_one(fault):
    prior = review_history()
    current = deepcopy(prior)
    session = {"mode": "speaker", "call_number": 2}
    added = {"id": "Q02", "mode": "speaker", "enabled": False}
    current["sessions"].append(session)
    records = current["records"]
    records.append({**session, "kind": "latency", "key": "Q02", "passed": False})
    device_check.check_retained(prior, current, added)
    if fault == "drop_failure":
        records.pop(0)
    elif fault == "order":
        records[0], records[1] = records[1], records[0]
    elif fault == "owner":
        records[-1]["call_number"] = 1
    elif fault == "key":
        records[-1]["key"] = "Q01"
    elif fault == "score":
        records[-1]["passed"] = True
    else:
        session["mode"] = "headset"
    with pytest.raises(AssertionError):
        device_check.check_retained(prior, current, added)


@pytest.mark.parametrize("fault", [None, "new_input", "live_track", "lost_record", "extra_session"])
async def test_export_after_disconnect_stays_offline(monkeypatch, fault):
    active = review_history()
    ended = deepcopy(active)
    ended["sessions"][0]["seconds"] = 30
    before = {"syntheticCalls": 1, "live": 0}
    after = before.copy()
    if fault == "new_input":
        after["syntheticCalls"] += 1
    elif fault == "live_track":
        after["live"] = 1
    elif fault == "lost_record":
        ended["records"].pop(0)
    elif fault == "extra_session":
        ended["sessions"].append({"mode": "speaker", "call_number": 2})
    page = SimpleNamespace(
        wait_for_function=AsyncMock(),
        is_visible=AsyncMock(return_value=False),
        wait_for_selector=AsyncMock(),
        locator=lambda _: SimpleNamespace(count=AsyncMock(return_value=1)),
    )
    lab = SimpleNamespace(page=page, state=AsyncMock(side_effect=[before, after]))
    monkeypatch.setattr(device_check, "export", AsyncMock(return_value=ended))
    if fault:
        with pytest.raises(AssertionError):
            await device_check.export_ended(lab, None, "speaker-ended", active)
    else:
        _, summary = await device_check.export_ended(lab, None, "speaker-ended", active)
        assert summary["records_unchanged"] and summary["records"] == 2
        assert summary["live_before"] == summary["live_after"] == 0
        assert summary["synthetic_calls_before"] == summary["synthetic_calls_after"] == 1
