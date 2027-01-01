"""Replay only. Run python -m pytest tests/test_endurance_audit.py."""

import pytest

from tools.audit_endurance import audit, manual, ordered


def events():
    return [
        {"type": "job", "job_id": "job", "status": "running", "at": 0},
        {"type": "thinking", "turn_id": 1, "request_id": "r"},
        {"type": "render_start"},
        {"type": "gate", "closed": True, "command": "mute"},
        {"type": "interrupted", "reason": "manual", "turn_id": 1},
        {"type": "released", "turn_id": 1, "release_ms": 62},
        {
            "type": "job",
            "job_id": "job",
            "status": "completed",
            "percent": 100,
            "history_only": True,
            "result": "SHA-256",
            "at": 4072,
        },
    ]


def sample():
    rows = events()
    for i, row in enumerate(rows, 1):
        row.update(session_id="s", sequence=i, observed=i)
    return rows, {
        "release_ms": 62,
        "job": {"completed": True, "verified": True, "history": True, "ms": 4072},
    }


def test_replay_and_session_ownership():
    rows, row = sample()
    requests = set()
    assert ordered(rows, "s", 0, requests) == len(rows)
    manual(rows, row, True)
    assert requests == {"r"}
    with pytest.raises(ValueError):
        ordered(rows, "s", 0, requests)
    with pytest.raises(ValueError):
        ordered(rows, "other", 0, set())
    with pytest.raises(ValueError):
        ordered(rows, "s", 1, set())
    with pytest.raises(ValueError):
        manual(rows, row, False)


@pytest.mark.parametrize(
    "n,edit",
    [
        (0, {"job_id": "other"}),
        (3, {"closed": False}),
        (4, {"reason": "feedback"}),
        (4, {"turn_id": 2}),
        (5, {"release_ms": 63}),
        (6, {"history_only": False}),
        (6, {"percent": 98}),
        (6, {"result": "not checked"}),
        (6, {"observed": 2}),
    ],
)
def test_detect_false_manual_success(n, edit):
    rows, row = sample()
    rows[n].update(edit)
    with pytest.raises(ValueError):
        manual(rows, row, True)


def test_reject_late_audio():
    rows, row = sample()
    rows.append({"type": "render_start", "observed": 9})
    with pytest.raises(ValueError):
        manual(rows, row, True)


def test_reject_other_locations():
    with pytest.raises(ValueError):
        audit("../endurance-20270101-012345")


def test_require_independent_mode_and_continuity_evidence():
    from tools.audit_endurance import media_evidence

    def state(enabled):
        return {
            "echo": {"enabled": enabled},
            "rtc": {"max_tx_gap_ms": 25, "max_rx_gap_ms": 120, "sender_stalls": 2},
        }

    snap = {"echo_enabled": True, "max_gap_ms": 50, "max_tx_gap_ms": 60}
    run = {
        "mode": "speaker",
        "stats": state(True),
        "initial_stats": state(True),
        "observations": [snap],
    }
    view = media_evidence(run)
    assert view["setup_verified"] and view["gap_coverage"] and view["no_second_gap"]
    snap["echo_enabled"] = 1
    assert not media_evidence(run)["setup_verified"]
    snap["echo_enabled"] = True
    run["mode"] = "headset"
    assert not media_evidence(run)["setup_verified"]
    run["mode"] = "speaker"
    snap["max_gap_ms"] = 1000
    assert not media_evidence(run)["no_second_gap"]
    snap["max_gap_ms"] = 20
    run["stats"]["rtc"]["max_tx_gap_ms"] = 32000
    assert not media_evidence(run)["no_second_gap"]
    del run["stats"]["rtc"]["max_tx_gap_ms"]
    view = media_evidence(run)
    assert not view["gap_coverage"] and not view["no_second_gap"]
