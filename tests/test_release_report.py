"""Report boundary checks. Run python -m pytest tests/test_release_report.py."""

import json
from unittest.mock import patch

import pytest

from tools import release_report as report


def manifest():
    tags = {**report.PINNED, **{k: f"{k}-20270101-012345" for k in report.VARIABLE}}
    tags["queued-cancel"] += "-aecb01"
    return tags


def evidence_for(ids):
    return {k: {"passed": True, "private_note": "secret phrase"} for k in ids}


def test_scoped_acceptance_and_failure():
    one = evidence_for(report.P1)
    front = evidence_for(["E01", "E03", "E04", "F01"])
    delivery = evidence_for(["G01", "G02", "G03", "G04"])
    data = report.tasks(one, front, delivery)
    assert data["total"] == 27 and data["engineering_verified"] == 23
    assert data["phase1_engineering"] == 15 and data["phase2_engineering"] == 8
    assert data["physical_pending"] == 4 and data["review_required"] == 0
    assert all(data["states"][k] == "awaiting_physical_test" for k in report.PHYSICAL)
    assert "secret phrase" not in json.dumps(data)
    delivery["G02"]["passed"] = False
    data = report.tasks(one, front, delivery)
    assert data["engineering_verified"] == 22 and data["review_required"] == 1
    with pytest.raises(ValueError):
        report.tasks(one, front, dict(delivery, F04={"passed": True}))
    with pytest.raises(ValueError):
        report.tasks(one, front, {})


def test_reject_wrong_schema_and_duplicates():
    data = manifest()
    assert report.validate(data) == data
    for invalid in (
        dict(data, dual="gateway-20270101-000000"),
        dict(data, gateway="../gateway-20270101-000000"),
        dict(data, gateway="gateway-２０２７０１０１-123456"),
        dict(data, notes="secret phrase"),
        dict(data, smoke="different"),
        {"dual": None},
    ):
        with pytest.raises(ValueError):
            report.validate(invalid)
    with pytest.raises(ValueError):
        json.loads('{"dual":0,"dual":1}', object_pairs_hook=report.unique)


def test_public_numerical_projection():
    assert report.counters({"n": 30, "ok": False, "audio": "/secret.wav"}, "ok n") == {"n": 30, "ok": False}
    for x in (float("nan"), -float("inf"), "secret phrase", [2, 1], {"n": 3}, None):
        with pytest.raises(ValueError):
            report.counters({"n": x}, "n")


def test_provenance_records_code_drift_without_copying_filenames():
    source = {"aisounds/model.py": "a" * 64, "web/ui.js": "b" * 64}
    tags = manifest()

    def load(tag, kind):
        recorded = dict(source, **{"tools/exercise.py": "c" * 64})
        if kind == "latency":
            recorded["web/ui.js"] = "d" * 64
        return {"tag": tag, "physical": False, "muted": True, "provenance": recorded}

    with patch.object(report.audit_delivery, "read", side_effect=load):
        data = report.source_status(tags, source)
    assert not data["all_compared_runs_current"] and "model.py" not in json.dumps(data)
    assert data["run_comparisons"]["latency"]["different_count"] == 1
    assert data["run_comparisons"]["endurance"]["matched"]
    with pytest.raises(ValueError):
        report.source_map({"aisounds/model.py": "/private"})


def test_reject_real_or_incomplete_mode_set():
    data = {"physical": False, "modes": {"headset": {}, "speaker": {}}}
    assert report.modes(data) == data["modes"]
    with pytest.raises(ValueError):
        report.modes(dict(data, physical=True))
    with pytest.raises(ValueError):
        report.modes(dict(data, modes={"headset": {}}))


def simulation():
    return {
        "endurance": {
            "idle": {"ok": True, "setup_verified": True},
            **{
                mode: {
                    "setup_verified": True,
                    "gap_coverage": True,
                    "no_second_gap": True,
                    "warmup_excluded": True,
                    "rtc_15min": True,
                    "seconds": 905,
                    "strict": True,
                    "chain_ok": True,
                }
                for mode in report.MODES
            },
        },
        "latency": {
            "reference_frozen_before_run": True,
            **{
                mode: {
                    "setup_verified": True,
                    "raw_ms": {"n": 30},
                    "audited_ms": {"n": 30},
                    "attributed": 30,
                    "original_passed": True,
                    "passed": True,
                }
                for mode in report.MODES
            },
        },
        "scenes": {
            mode: {
                "setup_verified": True,
                "overlap_at_onset": {"interrupt": 20, "feedback": 20},
                "echo_tap": {"observed": 10, "nonzero_verified": 10, "full_window": 10},
                "evidence_ok": True,
                "numeric_met": True,
                "scenes_passed": True,
                "counts": {"interrupt": 20, "feedback": 20, "pause": 10, "echo": 10},
                "additional_checks": {"met": True},
            }
            for mode in report.MODES
        },
        "recovery": {"passed": True},
    }


def test_simulated_thresholds_and_supplemental_results_are_independent():
    data = simulation()
    outcome = report.simulation_checks(data)
    assert outcome["simulated_thresholds_met"] and outcome["additional_checks_met"]
    data["scenes"]["speaker"]["additional_checks"]["met"] = False
    data["recovery"]["passed"] = False
    outcome = report.simulation_checks(data)
    assert outcome["simulated_thresholds_met"] and not outcome["additional_checks_met"]
    assert not outcome["recovery_ok"] and outcome["idle_ok"]
    data["scenes"]["speaker"]["counts"]["feedback"] -= 1
    assert not report.simulation_checks(data)["simulated_thresholds_met"]


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("scenes", "setup_verified", False),
        ("scenes", "overlap_at_onset", {"interrupt": 20, "feedback": 19}),
        ("scenes", "echo_tap", {"observed": 10, "nonzero_verified": 10, "full_window": 9}),
        ("scenes", "evidence_ok", False),
        ("latency", "setup_verified", False),
        ("endurance", "no_second_gap", False),
        ("endurance", "gap_coverage", False),
        ("endurance", "setup_verified", False),
        ("latency", "attributed", 29),
        ("latency", "original_passed", False),
        ("latency", "passed", False),
        ("endurance", "warmup_excluded", False),
        ("endurance", "seconds", 899.99),
    ],
)
def test_underqualified_simulation_is_never_promoted(section, key, value):
    data = simulation()
    data[section]["headset"][key] = value
    outcome = report.simulation_checks(data)
    assert not outcome["simulated_thresholds_met"]
    assert all(outcome["modes"]["speaker"]["thresholds"].values())
    assert not all(outcome["modes"]["headset"]["thresholds"].values())
