"""Recheck pinned local evidence and emit aggregate, non-identifying counters.

Run python -m tools.release_report --check to compare docs/validation/summary.json.
After reviewing runs.json, use --save to replace that one local report. No
media, transcripts, device IDs, task contents, sessions or raw logs are copied.
A successful command never grants hardware or human acceptance.
"""

from __future__ import annotations

import argparse
import json
import re
from hashlib import sha256
from math import isfinite

from aisounds.paths import CHECKS, REPO, save_json
from tools import audit_delivery, audit_endurance, audit_frontend, audit_latency, audit_phase1, audit_scenes
from tools.duplex_check import provenance

DOCS = REPO / "docs" / "validation"
MANIFEST = DOCS / "runs.json"
SUMMARY = DOCS / "summary.json"
PINNED = {k: v for k, v in audit_phase1.RUNS.items() if k != "dual"}
VARIABLE = (
    "gateway",
    "dual",
    "stt",
    "stream",
    "jobs",
    "devices",
    "ui",
    "launch",
    "latency",
    "scenes",
    "endurance",
    "recovery",
    "queued-cancel",
)
MODES = ("headset", "speaker")
PHYSICAL = ("E02", "F02", "F03", "F04")
P1 = tuple(f"{g}{i:02d}" for g, n in zip("ABCD", [2, 5, 4, 4], strict=True) for i in range(1, n + 1))
P2 = tuple(f"{g}{i:02d}" for g in "EFG" for i in range(1, 5))


def need(condition):
    if not condition:
        raise ValueError("missing or invalid release evidence")


def unique(pairs):
    obj = dict(pairs)
    need(len(obj) == len(pairs))
    return obj


def validate(tags):
    need(type(tags) is dict and tags.keys() == PINNED.keys() | set(VARIABLE))
    for k, tag in PINNED.items():
        need(tags[k] == tag)
    for k in VARIABLE:
        suffix = r"-[a-f0-9]{6}" if k == "queued-cancel" else ""
        need(type(tags[k]) is str and re.fullmatch(k + r"-[0-9]{8}-[0-9]{6}" + suffix, tags[k]))
    return tags


def counters(row, keys):
    """Project only explicitly named scalar values from an evidence record."""
    result = {}
    for k in keys.split():
        value = row[k]
        need(type(value) in (int, float, bool) and isfinite(value))
        result[k] = value
    return result


def source_map(hashes):
    files = {k: v for k, v in hashes.items() if k.startswith(("aisounds/", "web/"))}
    need(files and all(re.fullmatch(r"[0-9a-f]{64}", d) for d in files.values()))
    return files


def source_status(tags, sources):
    checked = {}
    for kind in ("latency", "scenes", "endurance", "recovery"):
        raw = audit_delivery.read(tags[kind], kind)
        need(raw["tag"] == tags[kind] and raw["physical"] is False and raw["muted"] is True)
        recorded = source_map(raw["provenance"])
        checked[kind] = {
            "matched": recorded == sources,
            "different_count": sum(
                recorded.get(f) != sources.get(f) for f in sources.keys() | recorded.keys()
            ),
        }
    return {
        "python_and_web_files": len(sources),
        "sha256": sha256(json.dumps(sources, sort_keys=True).encode("utf8")).hexdigest(),
        "run_comparisons": checked,
        "all_compared_runs_current": all(x["matched"] for x in checked.values()),
    }


def tasks(phase1, frontend, delivery):
    evidence = {**phase1, **frontend, **delivery}
    need(len(evidence) == len(phase1) + len(frontend) + len(delivery))
    need(evidence.keys() == set(P1 + P2) - set(PHYSICAL))
    states = {}
    for k in P1 + P2:
        if k in PHYSICAL:
            states[k] = "awaiting_physical_test"
        else:
            need(type(evidence[k]["passed"]) is bool)
            states[k] = "engineering_verified" if evidence[k]["passed"] else "review_required"
    verified = [k for k, v in states.items() if v == "engineering_verified"]
    return {
        "phase1_engineering": sum(k in verified for k in P1),
        "phase2_engineering": sum(k in verified for k in P2),
        "total": len(states),
        "engineering_verified": len(verified),
        "physical_pending": len(PHYSICAL),
        "review_required": sum(v == "review_required" for v in states.values()),
        "states": states,
    }


def summary_phase1(data):
    checks = data["checks"]
    if not data["passed"]:
        return {}
    voice, dual = checks["B05"], checks["D04"]
    return {
        "warm": counters(voice["warm_cfg"]["1"], "count valid rtf_median first_p50_ms first_p95_ms gaps"),
        "assistant_review": counters(voice["review"], "n usable"),
        "gateway": counters(checks["C04"], "cycles after_ack_packets restart_same_digest"),
        "two_clients": counters(dual, "elapsed_s verified byte_exact cancellations engine_instances oom"),
        "per_client": counters(dual["verified_by_client"], "codex dsh"),
    }


def summary_frontend(front, jobs):
    if not all(t["passed"] for t in (*front.values(), *jobs.values())):
        return {}
    return {
        "recognition": counters(
            front["E03"], "partials finals partial_updates stream_phone_error_mean final_phone_error_mean"
        ),
        "turns": counters(front["E04"]["selected"], "threshold pauses premature slow_ends median_end_ms"),
        "streaming": counters(front["F01"], "unpaced unpaced_early_text unpaced_early_audio"),
        "tasks": counters(jobs["G01"], "timeouts cancelled unchanged_terminal_replays unknown_job_denials"),
        "overlap": counters(
            jobs["G02"], "job_ms audio_ms interrupted_ms release_ms late_result_history_only"
        ),
        "recovery": counters(
            jobs["G03"],
            "sessions offline_observed physical_network_changed old_operations_rejected fresh_voice_turn",
        ),
        "ui": counters(jobs["G04"], "reader_and_device_views switch_and_exit reader_wav history_verified"),
    }


def modes(report):
    need(report["physical"] is False and set(report["modes"]) == set(MODES))
    return report["modes"]


def latency(name):
    raw = audit_delivery.read(name, "latency")
    result = audit_latency.report(name, windowed=True)
    checked = modes(result)
    output = {"reference_frozen_before_run": result["predeclared"]}
    for mode in MODES:
        row = checked[mode]["summary"]
        original = raw["summary"][mode]
        output[mode] = {
            "raw_ms": counters(original["delay"], "n p50 p95 maximum"),
            "audited_ms": counters(row["latency"], "n p50 p95 maximum"),
            "adjusted_count": len(row["adjusted"]),
            **counters(row, "setup_verified original_passed passed attributed exact_text mean_phone_error"),
        }
    need(type(output["reference_frozen_before_run"]) is bool)
    return output


def scenes(name):
    groups = modes(audit_scenes.audit(name))
    output = {}
    for mode in MODES:
        row = groups[mode]["summary"]
        strict = row["strict"]
        output[mode] = {
            "counts": counters(row["counts"], "interrupt feedback pause echo"),
            **counters(
                row,
                "setup_verified evidence_ok numeric_met scenes_passed misses false_stops premature echo_triggers "
                "genuine_overlap held_feedback resumed late_blocks stop_commands ws_cancel_acks released",
            ),
            "silence_ms": counters(row["silence"], "n p50 p95 maximum"),
            "overlap_at_onset": {
                k: counters(row["overlap"][k], "at_onset")["at_onset"] for k in ("interrupt", "feedback")
            },
            "unwanted_follow_up": len(row["unwanted_follow_up"]),
            "replay": counters(row["feedback_recovery"], "saved replayed incomplete overflows"),
            "additional_checks": counters(strict, "met observed_stops"),
            "echo_tap": counters(strict["echo_probe"], "observed nonzero_verified full_window"),
        }
    return output


def endurance(name):
    tested = audit_endurance.audit(name)
    result = {}
    for mode, row in modes(tested).items():
        result[mode] = counters(
            row,
            "seconds turns answers_completed answers_ok manual_stops real_jobs manual_ok strict warmup_excluded "
            "rtc_15min chain_ok rx tx lost browser_lost underruns simultaneous_ratio max_rx_gap_ms "
            "rss_min_mib rss_max_mib setup_verified gap_coverage no_second_gap max_tx_gap_ms sender_stalls",
        )
    result["idle"] = counters(tested["idle"], "ok setup_verified idle_elapsed_s wake_s warm_question_ms")
    return result


def queued_cancel(tag):
    need(re.fullmatch(r"queued-cancel-[0-9]{8}-[0-9]{6}-[a-f0-9]{6}", tag))
    path = CHECKS / tag / "result.json"
    need(path.resolve() == path)
    data = json.loads(path.read_text("utf-8-sig"), object_pairs_hook=unique)
    t = data["timeline_ms"]
    still = data["snapshots"]["holder_still_active"]
    need(
        data["passed"] is True
        and data["end_sent"] is True
        and all(data["assertions"].values())
        and data["fragments_sent"] == data["flushes_sent"] == 500
        and data["queued_pcm_bytes"] == 0
        and 0
        < t["burst_start"]
        < t["waiter_cancel_sent"]
        <= t["waiter_ack_received"]
        < t["holder_cancel_sent"]
        < t["holder_released"]
        < t["reuse_started"]
        and abs(t["waiter_ack_received"] - t["waiter_cancel_sent"] - data["cancel_ack_ms"]) < 0.01
        and still["active"] == 1
        and still["waiting"] == 0
        and still["instance_starts"] == 1
        and data["reuse"]["signal"]["nearly_identical"] is True
        and all(
            data["cleanup"][k] is True
            for k in ("launcher_stopped", "gateway_stopped", "engine_stopped", "state_removed")
        )
    )
    return {
        **counters(data, "fragments_sent flushes_sent queued_pcm_bytes cancel_ack_ms"),
        "reuse": counters(data["reuse"], "bytes same_bytes"),
    }


def simulation_checks(data):
    """Keep simulated thresholds and stricter diagnostic findings distinct."""
    result = {}
    for key in MODES:
        live = data["endurance"][key]
        times = data["latency"][key]
        tests = data["scenes"][key]
        counts = tests["counts"]
        results = {
            "E02": (
                live["setup_verified"]
                and live["warmup_excluded"]
                and live["rtc_15min"]
                and live["seconds"] >= 900
                and live["gap_coverage"]
                and live["no_second_gap"]
            ),
            "F02_F03": (
                tests["setup_verified"]
                and tests["evidence_ok"]
                and tests["overlap_at_onset"] == {"interrupt": 20, "feedback": 20}
                and tests["echo_tap"] == {"observed": 10, "nonzero_verified": 10, "full_window": 10}
                and tests["numeric_met"]
                and tests["scenes_passed"]
                and counts == {"interrupt": 20, "feedback": 20, "pause": 10, "echo": 10}
            ),
            "F04": (
                data["latency"]["reference_frozen_before_run"]
                and times["setup_verified"]
                and times["raw_ms"]["n"] == times["audited_ms"]["n"] == times["attributed"] == 30
                and times["original_passed"]
                and times["passed"]
            ),
        }
        extra = {
            "all_long_session_events": live["strict"] and live["chain_ok"],
            "all_scene_diagnostics": tests["additional_checks"]["met"],
        }
        need(all(type(flag) is bool for flag in (*results.values(), *extra.values())))
        result[key] = {"thresholds": results, "additional": extra}
    baseline = all(all(m["thresholds"].values()) for m in result.values())
    diagnostic = all(all(m["additional"].values()) for m in result.values())
    return {
        "modes": result,
        "simulated_thresholds_met": baseline,
        "additional_checks_met": diagnostic,
        "idle_ok": data["endurance"]["idle"]["ok"] and data["endurance"]["idle"]["setup_verified"],
        "recovery_ok": data["recovery"]["passed"],
    }


def release(tags):
    validate(tags)
    need(__debug__)
    phase1 = audit_phase1.audit(tags["gateway"], dual_run=tags["dual"])
    need(all(tags[k] == v for k, v in phase1["runs"].items()))
    front = audit_frontend.audit(tags["stt"], tags["stream"])
    jobs = audit_delivery.audit(*(tags[k] for k in ("jobs", "devices", "ui", "launch")))
    need(jobs["G04"]["history_verified"] is True)
    recovery = audit_delivery.read(tags["recovery"], "recovery")
    need(recovery["local"] is True and recovery["closed_contexts"] >= 3)
    output = {
        "schema": 2,
        "runs_sha256": sha256(json.dumps(tags, sort_keys=True).encode("utf8")).hexdigest(),
        "scope": {
            "simulated_audio": True,
            "human_listening_verified": False,
            "hardware_verified": False,
            "both_phases_fully_accepted": False,
            "optional_started": False,
        },
        "progress": tasks(phase1["checks"], front, jobs),
        "source": source_status(tags, source_map(provenance())),
        "phase1": summary_phase1(phase1),
        "queued_cancel": queued_cancel(tags["queued-cancel"]),
        "frontend": summary_frontend(front, jobs),
        "simulations": {
            "latency": latency(tags["latency"]),
            "scenes": scenes(tags["scenes"]),
            "endurance": endurance(tags["endurance"]),
            "recovery": counters(
                recovery, "passed permission_late rejected_prompt queued_messages failed_answer next_answer"
            ),
        },
    }
    output["simulated_checks"] = simulation_checks(output["simulations"])
    return output


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--save", action="store_true")
    group.add_argument("--check", action="store_true")
    args = ap.parse_args()
    try:
        need(MANIFEST.resolve() == MANIFEST and SUMMARY.resolve() == SUMMARY)
        result = release(json.loads(MANIFEST.read_text("utf-8-sig"), object_pairs_hook=unique))
        if args.save:
            save_json(SUMMARY, result)
        if args.check:
            saved = json.loads(SUMMARY.read_text("utf-8-sig"), object_pairs_hook=unique)
            need(json.dumps(saved, sort_keys=True) == json.dumps(result, sort_keys=True))
        print(json.dumps(result, indent=2, allow_nan=False))
    except Exception:  # noqa: BLE001 - never print raw values or private file locations on export
        ap.error("invalid or changed evidence; run individual audits locally")
    return int(
        result["progress"]["review_required"] > 0
        or not result["source"]["all_compared_runs_current"]
        or not result["simulated_checks"]["recovery_ok"]
        or not result["simulated_checks"]["idle_ok"]
        or not result["simulated_checks"]["simulated_thresholds_met"]
    )


if __name__ == "__main__":
    raise SystemExit(main())
