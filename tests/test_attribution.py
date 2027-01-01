"""Offline tests for playback attribution. Run python -m pytest tests/test_attribution.py."""

from pathlib import Path

import pytest

from tools import audit_latency as latency
from tools.audit_latency import attribute_response


def evidence():
    events = [
        {"type": "final", "text": "问", "metrics": {}},
        {"type": "thinking", "request_id": "r"},
        {"type": "delta", "text": "答"},
        {"type": "synthesized"},
        {
            "type": "gate",
            "closed": False,
            "command": "play",
            "frame": 48000,
            "sampleRate": 48000,
            "frameMs": 1000,
        },
        {"type": "render_start", "frame": 60000, "sampleRate": 48000, "frameMs": 1250, "rms": 0.025},
        {"type": "generated", "request_id": "r"},
        {"type": "done", "request_id": "r", "metrics": {"tts_first": 123}},
    ]
    for i, event in enumerate(events):
        event.update(observed=1000 + i * 20)
        if i not in (4, 5):
            event.update(session_id="s", turn_id=23, sequence=50 + i)
    row = {
        "key": "Q01",
        "expected": "问？",
        "recognized": "问",
        "assistant": "答",
        "first_render_ms": 750,
        "final_metrics": {},
        "generated": {"tts_first": 123},
        "injection": {"key": "Q01", "rate": 48000, "start": 20, "end": 500, "at": 40, "until": 520},
    }
    source = {"key": "Q01", "text": "问？", "duration_s": 0.7, "leading_ms": 20, "trailing_ms": 200}
    return events, row, source


def test_first_audible_frame_belongs_to_this_question():
    assert attribute_response(*evidence()) == []


@pytest.mark.parametrize(
    ("index", "field", "value", "reason"),
    [
        (0, "session_id", "old", "cross_session_or_turn"),
        (1, "turn_id", 22, "cross_session_or_turn"),
        (2, "sequence", 30, "sender_order"),
        (2, "text", "错", "transcript_or_metric"),
        (3, "observed", 700, "observer_order"),
        (4, "command", "resume", "missing_or_multiple_openings"),
        (4, "closed", True, "missing_or_multiple_openings"),
        (5, "frame", 100, "audio_clock"),
        (5, "frameMs", 1111, "audio_clock"),
        (5, "rms", 0.0002, "render_metric"),
        (6, "request_id", "previous", "request_mismatch"),
        (7, "type", "interrupted", "unexpected_transition"),
    ],
)
def test_reject_wrong_frame_and_session(index, field, value, reason):
    events, row, source = evidence()
    events[index][field] = value
    assert reason in attribute_response(events, row, source)


def test_no_late_tail_accepted_as_first_answer():
    events, row, source = evidence()
    events.insert(0, dict(events[5], observed=970))
    assert "stage_order" in attribute_response(events, row, source)


def test_do_not_replace_injection_clock_or_clip():
    events, row, source = evidence()
    row["injection"]["end"] += 20
    assert "stimulus" in attribute_response(events, row, source)
    row["injection"]["end"] -= 20
    source["key"] = "Q02"
    assert "stimulus" in attribute_response(events, row, source)


def test_gate_close_before_playout_blocks_attribution():
    events, row, source = evidence()
    events.insert(5, dict(events[4], closed=True, command="hold"))
    assert "blocked_before_first_render" in attribute_response(events, row, source)


def test_setup_controls_audited_latency_without_rewriting_original_result(monkeypatch):
    """All 30 clocks look good even when the speaker branch or input gain was wrong."""
    mode, name = "speaker", "latency-20270101-000000"
    browser = {
        "pc": "connected",
        "ctx": "running",
        "realMic": False,
        "taps": 2,
        "syntheticCalls": 1,
        "live": 1,
        "enabled": 1,
        "rate": 48000,
    }
    server = {"session_id": "s", "rtc": {"local_only": True}, "echo": {"enabled": True}}
    session = {
        "mode": mode,
        "server": server,
        "before": browser,
        "after": browser.copy(),
        "disconnected": {"live": 0},
    }
    rows, bank = [], {}
    plan = {
        "tag": name,
        "plan": latency.DIGEST,
        "suite": "latency",
        "modes": [mode],
        "bank": "fixture",
        "physical": False,
        "synthetic": True,
        "muted": True,
        "cases": [["latency", i] for i in range(30)],
    }
    data = {
        **plan,
        "sessions": [session],
        "local": True,
        "errors": [],
        "rows": rows,
        "summary": {mode: {"latency_passed": True, "failed": []}},
    }
    files = {"result.json": data, "plan.json": plan}
    for i in range(30):
        key = f"Q{i + 1:02}"
        events, row, source = evidence()
        for event in events:
            event["at"] = event["observed"]
            if "request_id" in event:
                event["request_id"] = f"r{i}"
            if "sequence" in event:
                event["turn_id"] = i + 1
                event["sequence"] += 10 * i
        events[-1]["metrics"].update(first_clause=45, accepted=10)
        events.append({"type": "echo_processing", "blocks": 5 + i, "at": 1250, "observed": 1250})
        source.update(key=key, text=latency.PLAN["latency"][i], file="mock.wav")
        row.update(
            key=key,
            case="latency",
            mode=mode,
            expected=source["text"],
            generated=events[-2]["metrics"],
            complete=True,
            interrupt=False,
            no_jobs=True,
            phone_error=0,
            echo={
                "primary": 0.16,
                "reflection": 0.035,
                "delay": latency.PLAN["echo"]["delay_ms"][i % 10],
                "later": 31,
            },
        )
        row["injection"].update(key=key, level=0.82)
        rows.append(row)
        bank[key] = source
        files[f"{mode}-{key}.json"] = {"events": events, "summary": row}

    monkeypatch.setattr(latency, "CHECKS", Path.cwd())
    monkeypatch.setattr(latency, "load_json", lambda path: files[path.name])
    monkeypatch.setattr(latency, "folder_for", lambda _: Path.cwd())
    monkeypatch.setattr(latency, "load_bank", lambda _: bank)
    monkeypatch.setattr(Path, "read_bytes", lambda _: b"mock")
    monkeypatch.setattr(latency, "pcm_from_wav", lambda _: b"")
    monkeypatch.setattr(latency, "Silero", lambda: None)
    monkeypatch.setattr(
        latency,
        "speech_endpoint",
        lambda *_: {"energy_end_ms": 500, "end_ms": 500, "association": "energy"},
    )

    def summary():
        return latency.report(name)["modes"][mode]["summary"]

    initial = summary()
    assert initial["setup_verified"] and initial["passed"] and initial["attributed"] == 30
    for item, field, wrong in (
        (server["echo"], "enabled", False),
        (server["echo"], "enabled", 1),
        (session["after"], "rate", 44100),
        (rows[19]["injection"], "level", 0),
        (rows[29]["echo"], "primary", 0.003),
        (rows[10]["echo"], "delay", 81),
        (rows[1]["echo"], "later", 30),
        (rows[2]["echo"], "reflection", 0),
    ):
        with monkeypatch.context() as edit:
            edit.setitem(item, field, wrong)
            result = summary()
            assert not result["setup_verified"] and not result["passed"]
            assert result["original_passed"] and result["latency"] == initial["latency"]
    del rows[0]["injection"]["level"]
    assert not summary()["setup_verified"]
