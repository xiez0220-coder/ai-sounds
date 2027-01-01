"""Offline scene-audit checks. Synthetic event fixtures use separate control and sample clocks."""

import json
from hashlib import sha256

import pytest

from tools import audit_scenes as audit


def event(kind, ms, turn=1, **args):
    e = {"type": kind, "at": ms + 8000, "observed": ms + 8000, **args}
    if kind in audit.METER:
        e.update(frameMs=ms, frame=ms * 48, sampleRate=48000)
        if kind == "render_start":
            e.setdefault("rms", 0.02)
    else:
        e.update(turn_id=turn, sequence=ms, session_id="private-session")
    return e


def fixture(key="I01"):
    kind = next(case for case, (prefix, _) in audit.GROUPS.items() if key.startswith(prefix))
    inject = {"start": 1000, "end": 1300, "at": 9000, "until": 9300}
    row = {"case": kind, "key": key, "injection": inject if kind != "echo" else None}
    t = 1400 if kind == "pause" else 100
    req = "private-request"
    events = [
        event("final", t, text="private-input", metrics={"typed": kind != "pause"}),
        event("thinking", t + 10, request_id=req),
        event("delta", t + 50, text="private-answer"),
        event("synthesized", t + 100),
        event("gate", t + 110, closed=False),
        event("render_start", t + 150),
    ]
    if kind in {"interrupt", "feedback"}:
        events.extend([event("hold", 1120), event("gate", 1130, closed=True), event("render_end", 1130)])
    if kind == "interrupt":
        events.extend(
            [
                event("interrupted", 1700),
                event("gate", 1705, closed=True),
                event(
                    "released",
                    1800,
                    request_id=req,
                    release_ms=100,
                    metrics={"cancel_sent": 1, "cancel_cancelled": 2},
                ),
                event("final", 1810, 2, text="private-near", metrics={}),
                event("done", 1820, 2, reason="stop_command"),
            ]
        )
    if kind == "feedback":
        events.extend(
            [
                event("resume", 1580, held_ms=460),
                event("gate", 1590, closed=False),
                event("render_start", 1680),
            ]
        )
    if kind != "interrupt":
        events.extend([event("render_end", 1900), event("done", 2000, request_id=req)])
    return row, events


def test_measurements_redaction_and_forged_summary():
    row, events = fixture()
    row.update(silence_ms=0, missed=True, ok=False, websocket_result="private-value")
    owner, _ = audit._ownership(events, "private-session", 0, set())
    assert owner
    result = audit._review(row, events, owner)
    assert "private-" not in json.dumps(result)
    assert {"silence_ms", "missed", "ok", "websocket_result"} <= set(result["mismatches"])
    assert result["ok"] and result["at_onset"] and result["quiet_after_stop"]
    assert [result[k] for k in ("detected_ms", "silence_ms", "confirm_ms", "release_ms")] == [
        120,
        130,
        700,
        800,
    ]
    assert result["release_lag_ms"] == 100 and result["websocket_result"] == "cancel_cancelled"
    assert result["recovery"] is None


@pytest.mark.parametrize("field", ["sequence", "turn_id", "session_id", "request_id"])
def test_owner_not_inferred_from_release_alone(field):
    row, events = fixture()
    next(e for e in events if e["type"] == "released")[field] = 0
    owner, _ = audit._ownership(events, "private-session", 0, set())
    assert not owner
    assert audit._review(row, events, owner)["missed"]


def test_gap_before_interruption_is_not_speech_at_onset():
    row, events = fixture()
    events[6:6] = [event("render_end", 750), event("render_start", 1080)]
    result = audit._review(row, events, True)
    assert result["genuine_overlap"] and result["gap_then_overlap"] and not result["at_onset"]
    assert result["overlap_ms"] == 50
    events[9]["frameMs"] = 1
    with pytest.raises(ValueError, match="clock"):
        audit._review(row, events, True)


def test_gate_tails_and_reopen_need_matching_new_answer():
    row, events = fixture()
    late = events + [event("render_start", 1900), event("render_end", 1950)]
    assert audit._review(row, late, True)["late_blocks"] == 1
    assert audit._review(row, late, True)["missed"]
    leaking = list(events)
    leaking[8] = event("render_end", 1150)
    assert audit._review(row, leaking, True)["missed"]
    events[-1:] = [
        event("thinking", 1820, 2, request_id="private-next"),
        event("synthesized", 1850, 2),
        event("gate", 1860, closed=False),
    ]
    result = audit._review(row, events, True)
    assert not result["missed"] and result["expected_quiet"] and not result["quiet_after_stop"]
    assert result["later_thinking"]
    events[-2]["turn_id"] = 3
    assert audit._review(row, events, True)["illegal_reopens"] == 1
    assert audit._review(row, events, True)["missed"]


def test_pause_feedback_echo_outcomes():
    row, events = fixture("P01")
    assert audit._review(row, events, True, 720)["ok"]
    events[0]["at"] = 9170
    assert audit._review(row, events, True, 720)["premature"]
    row, events = fixture("B01")
    result = audit._review(row, events, True)
    assert result["ok"] and result["holds"] == 1 and result["played_again"]
    assert audit._review(row, events[:-3], True)["false_stop"]
    row, events = fixture("E01")
    assert not audit._review(row, events, True)["echo_trigger"]
    events.insert(6, event("hold", 600))
    assert audit._review(row, events, True)["echo_trigger"]


def test_sample_counts_must_match_order_and_no_overflow():
    saved = event("gate", 100, closed=False, command="resume", savedSamples=384)
    played = event("replayed", 108, samples=384)
    assert audit._recovery([saved, played])["complete"]
    assert not audit._recovery([played, saved])["complete"]
    assert not audit._recovery([saved])["complete"]
    assert not audit._recovery([saved, played, event("replay_overflow", 109)])["complete"]
    recovery = audit._recovery([saved, {**played, "samples": 128}, {**saved, "savedSamples": 128}, played])
    assert recovery["buffered_samples"] == recovery["replayed_samples"] == 512
    assert not recovery["complete"]


def test_buffer_loss_separate_from_final_feedback_stop():
    row, events = fixture("B01")
    gates = (e for e in events if e["type"] == "gate")
    for gate, command, n in zip(gates, ("play", "hold", "resume"), (0, 0, 384), strict=True):
        gate.update(command=command, savedSamples=n)
    result = audit._review(row, events, True)
    assert not result["false_stop"] and not result["recovery"]["complete"]
    assert result["gate_pause_ms"] == [460]
    events.insert(-2, event("replayed", 1688, samples=384))
    assert audit._review(row, events, True)["recovery"]["complete"]


def test_repeated_hold_does_not_establish_sample_loss():
    events = [
        event("gate", 100, closed=False, command="resume", savedSamples=4352),
        event("gate", 121, closed=True, command="hold", savedSamples=3328),
        event("gate", 500, closed=False, command="resume", savedSamples=7808),
        event("replayed", 663, samples=7808),
    ]
    assert audit._carryover(events) == [3328]
    assert not audit._recovery(events)["complete"]


def test_missing_release_and_unacknowledged_stop_command():
    row, events = fixture()
    events = [e for e in events if e["type"] not in {"released", "done"}]
    result = audit._review(row, events, True)
    assert result["missed"] and result["release_ms"] is None
    assert not result["quiet_after_stop"] and not result["later_thinking"]


def test_strict_stop_checks_classification_silence_and_observation_separately():
    row, events = fixture()
    events[7]["frameMs"] += 1e-10
    events[8]["frameMs"] += 1e-10
    legacy = audit._review(row, events, True)
    checks = legacy["strict"]["checks"]
    assert checks["stop_command"] and checks["stay_quiet"] and checks["first_audio"]
    assert checks["observation_end"] is None
    assert audit._strict_summary([legacy])["status"] == "incomplete"
    row["observed_until_ms"] = 10900
    original = audit._review(row, events, True)
    assert original["strict"]["after_stop_ms"] == 1080
    assert audit._strict_summary([original])["met"]
    for bad in (event("thinking", 1900, 2), event("gate", 1900, closed=False), event("render_start", 1900)):
        result = audit._review(row, [*events, bad], True)["strict"]["checks"]
        assert result["stop_command"] and not result["stay_quiet"]
    events[-1]["turn_id"] = 3
    assert not audit._review(row, events, True)["strict"]["checks"]["stop_command"]


def test_strict_new_answer_requires_first_render_after_its_own_gate():
    row, events = fixture("I11")
    events[-1:] = [
        event("thinking", 1820, 2, request_id="private-next"),
        event("synthesized", 1850, 2),
        event("gate", 1860, closed=False),
    ]
    assert not audit._review(row, events, True)["strict"]["checks"]["new_answer"]
    events.append(event("render_start", 1900))
    checks = audit._review(row, events, True)["strict"]["checks"]
    assert checks["new_answer"] and "stop_command" not in checks
    events[-1]["rms"] = 0
    assert not audit._review(row, events, True)["strict"]["checks"]["new_answer"]


def test_strict_fifo_counts_open_frames_and_repeated_holds():
    events = [
        event("gate", 100, closed=False, command="resume", savedSamples=480, bufferedSamples=480),
        event("gate", 104, closed=True, command="hold", savedSamples=288, bufferedSamples=288),
        event("gate", 200, closed=False, command="resume", savedSamples=240, bufferedSamples=528),
        event("replayed", 206, samples=480),
        event("replayed", 211, samples=240),
    ]
    counts = audit._recovery(events)
    assert counts["complete"] and audit._sample_replay(events, counts)
    events[-1]["frame"] -= 1
    assert audit._recovery(events)["complete"] and not audit._sample_replay(events, counts)
    events[-1]["frame"] += 1
    events[2]["bufferedSamples"] += 128
    assert not audit._sample_replay(events, counts)
    assert audit._sample_replay([], None) is None


def test_echo_requires_nonzero_measurement_full_window_and_guard_progress():
    row, events = fixture("E01")
    row.update(mode="speaker", echo={"delay": 70, "later": 31}, observed_until_ms=10500)
    checks = audit._review(row, events, True)["strict"]["checks"]
    assert checks["echo_clean"] and checks["echo_guard"] is None and checks["echo_injected"] is None
    probe = {
        "samples": 115200,
        "nonzero": 9600,
        "peak": 0.04,
        "rms": 0.004,
        "start_ms": 0,
        "end_ms": 2400,
        "rate": 48000,
    }
    row["echo_probe"] = probe
    events[6:6] = [
        event("echo_processing", 500, blocks=30, covered=4, filtered=8),
        event("echo_processing", 1500, blocks=92, covered=29, filtered=9),
    ]
    measured = audit._review(row, events, True)
    strict = measured["strict"]
    assert strict["checks"]["echo_guard"] and strict["checks"]["echo_injected"]
    assert audit._strict_summary([measured])["echo_probe"]["min_nonzero_samples"] == 9600
    assert strict["guard_delta"] == {"blocks": 62, "covered": 25, "filtered": 1}
    events[7].update(covered=4, filtered=8)
    assert not audit._review(row, events, True)["strict"]["checks"]["echo_guard"]
    row["mode"] = "headset"
    for changes in ({"nonzero": 0}, {"rate": 24000}, {"samples": 96000, "end_ms": 2000}, {"samples": 1}):
        row["echo_probe"] = {**probe, **changes}
        checks = audit._review(row, events, True)["strict"]["checks"]
        assert not checks["echo_injected"] and "echo_guard" not in checks
    events.insert(6, event("activity", 460))
    reviewed = audit._review(row, events, True)
    assert not reviewed["echo_trigger"] and not reviewed["strict"]["checks"]["echo_clean"]


def test_thresholds_distinct_from_quality_and_summary_integrity():
    rows = []
    for prefix, count in audit.GROUPS.values():
        for i in range(count):
            row, events = fixture(f"{prefix}{i + 1:02}")
            result = audit._review(row, events, True, 720)
            result["mismatches"] = []
            rows.append(result)
    rows[0].update(silence_ms=301, quiet_after_stop=False, later_thinking=True)
    rows[1].update(silence_ms=300)
    stats = audit._summarize(rows, {"misses": 20})
    assert stats["numeric_met"] and stats["silence"]["p95"] == 300
    assert not stats["evidence_ok"] and "misses" in stats["summary_mismatches"]
    assert stats["answered_after_stop"] == ["I01"] and stats["held_feedback"] == 20
    assert stats["feedback_recovery"] is None
    assert stats["strict"]["buffered_trials"] is None and stats["strict"]["echo_probe"] is None
    assert audit._summarize(rows, stats)["evidence_ok"]
    assert stats["strict"]["checks"]["stop_command"]["n"] == 13
    assert stats["strict"]["checks"]["new_answer"]["n"] == 7
    assert not stats["strict"]["met"]
    rows[1]["silence_ms"] = 301
    assert not audit._summarize(rows, stats)["numeric_met"]


def test_duplicate_case_cannot_cover_missing_trial(monkeypatch):
    name = "scenes-20270101-010000"
    cases = [(k, i) for k, (_, n) in audit.GROUPS.items() for i in range(n)]
    meta = {
        "tag": name,
        "modes": ["headset"],
        "suite": "scenes",
        "cases": cases,
        "plan": sha256(audit.PLAN.read_bytes()).hexdigest(),
        "synthetic": True,
        "physical": False,
        "muted": True,
    }
    result = {
        **meta,
        "local": True,
        "errors": [],
        "finished": True,
        "summary": {"headset": {}},
        "sessions": [{"mode": "headset"}],
        "rows": [
            {"mode": "headset", "case": case, "key": f"{audit.GROUPS[case][0]}{i + 1:02}"}
            for case, i in cases
        ],
    }
    result["rows"][19] = result["rows"][0]
    monkeypatch.setattr(audit, "_folder", lambda *args: None)
    monkeypatch.setattr(audit, "_file", lambda folder, path: path)
    monkeypatch.setattr(audit, "load_json", lambda p: result if p == "result.json" else meta)
    with pytest.raises(ValueError, match="duplicated"):
        audit.audit(name)


@pytest.mark.parametrize("name", ["../x", "scenes-20270101-001122/../x", "smoke-20270101-001122", ""])
def test_refuse_non_scene_paths(name):
    with pytest.raises(ValueError, match="invalid run"):
        audit.audit(name)


@pytest.mark.parametrize("mode", ["headset", "speaker"])
def test_session_labels_require_both_server_and_live_browser_evidence(mode):
    state = {
        "realMic": False,
        "pc": "connected",
        "ctx": "running",
        "rate": 48000,
        "live": 1,
        "enabled": 1,
        "taps": 2,
        "syntheticCalls": 1,
    }
    session = {
        "mode": mode,
        "before": state,
        "after": state.copy(),
        "server": {"echo": {"enabled": mode == "speaker"}},
    }
    assert audit.session_setup_verified(session, mode)
    for wrong in (
        {},
        {"echo": None},
        {"echo": {}},
        {"echo": {"enabled": mode != "speaker"}},
        {"echo": {"enabled": int(mode == "speaker")}},
    ):
        assert not audit.session_setup_verified({**session, "server": wrong}, mode)
    for value in (
        {"realMic": True},
        {"pc": "closed"},
        {"ctx": "suspended"},
        {"rate": 44100},
        {"taps": 0},
        {"live": 0},
        {"enabled": True},
        {"syntheticCalls": 2},
    ):
        assert not audit.session_setup_verified({**session, "after": {**state, **value}}, mode)


@pytest.mark.parametrize(
    ("key", "level", "delay"),
    [
        ("I01", 0.75, 68),
        ("I12", 0.83, 81),
        ("B13", 0.75, 93),
        ("B18", 0.92, 102),
        ("P04", 0.82, 112),
        ("E10", None, 135),
    ],
)
def test_scene_config_binds_the_key_to_the_mode_gain_and_both_taps(key, level, delay):
    plan = json.loads(audit.PLAN.read_text("utf-8-sig"))
    row, events = fixture(key)
    row.update(mode="speaker", echo={"primary": 0.16, "reflection": 0.035, "delay": delay, "later": 31})
    if level is not None:
        row["injection"].update(key=key, level=level, rate=48000)
    guarded = [*events, {"type": "echo_processing", "blocks": 61}]

    def verified(item, trace=guarded, mode="speaker"):
        return audit.trial_setup_verified(item, trace, plan, mode, 48000)

    assert verified(row)
    assert not verified(row, events)
    assert not verified(row, [*guarded, {"type": "echo_processing", "blocks": 1}])
    assert not verified(row, [*guarded, guarded[-1]])
    for invalid in ("Q00", "Q31", "I00", "B21", "E11", None):
        assert not verified({**row, "key": invalid})
    for edit in ({"primary": 0}, {"delay": delay + 1}, {"later": 20}, {"reflection": 0.0008}):
        assert not verified({**row, "echo": {**row["echo"], **edit}})
    assert not verified({**row, "echo": None})
    if level is not None:
        assert not verified({**row, "injection": {**row["injection"], "level": 0}})
        assert not verified({**row, "injection": {**row["injection"], "level": None}})
    else:
        assert not verified({**row, "injection": {"level": 0.82}})
    headset = {**row, "mode": "headset", "echo": {**row["echo"], "primary": 0.003, "reflection": 0.0008}}
    assert verified(headset, events, "headset")
    assert not verified(headset, guarded, "headset")
