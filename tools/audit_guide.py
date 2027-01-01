"""Independently cross-check one private, silent browser-guide rehearsal.

    python -B -m tools.audit_guide guide-YYYYMMDD-HHMMSS

Only redacted JSON goes to stdout. Exit 0 means the evidence agrees, even
when a score failed. Check full_schedule, submissions, measurement_gaps and
numeric_thresholds_met separately. Re-run missing trials in a new rehearsal.
One local session covers recorded events and stats only. This package has
no process monitor or independent capture of the browser's input clock.
Real equipment and human listening still require a separate manual review.
"""

from __future__ import annotations

import io
import json
import re
import struct
import sys
import wave
from datetime import datetime
from hashlib import sha256
from itertools import pairwise

from aisounds.paths import CHECKS, PRIVATE, REPO
from tools import audit_device_export as device

FLAGS = {
    **device.DISCLAIMER,
    "synthetic": True,
    "physical": False,
    "muted": True,
    "human": False,
    "hardware": False,
    "human_review": False,
    "export_complete": False,
}
COUNTERS = tuple(k for k in device.COUNTERS if k not in {"seconds", "lost"}) + (
    "speech_with_fresh_input",
    "sender_stalls",
)
GAPS = ("max_rx_gap_ms", "max_tx_gap_ms")
RTC = (*COUNTERS, *GAPS, "lost")
LOCAL_EVENTS = {"gate", "render_start", "render_end", "replayed", "replay_overflow", "echo_processing"}
TEMPLATE = REPO / "templates" / "duplex-cases.json"
GUIDE_SOURCES = (
    "tools/guide_session.py",
    "tools/device_check.py",
    "tools/duplex_lab.py",
    "tools/virtual_mic.js",
    "tools/audit_device_export.py",
)
APP_SOURCES = tuple(
    path.relative_to(REPO).as_posix()
    for name in ("aisounds", "web")
    for path in sorted((REPO / name).glob("*"))
    if path.suffix in {".py", ".js", ".css", ".html"} and path.is_file()
)
CORE_SOURCES = GUIDE_SOURCES + APP_SOURCES


class Inconsistent(ValueError):
    """Only fixed reason codes are exposed."""


def need(value, code):
    if not value:
        raise Inconsistent(code)


def same(a, b):
    # Avoid Python's True == 1 when checking a stored JSON tree.
    return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)


def _read(path):
    need(not str(CHECKS).startswith(("//", "\\")) and CHECKS == PRIVATE / "checks", "unsafe_root")
    node = CHECKS
    need(not node.is_symlink() and not node.is_junction(), "unsafe_root")
    for part in path.relative_to(CHECKS).parts:
        node /= part
        need(not node.is_symlink() and not node.is_junction(), "unsafe_file")
    need(path.resolve() == path and path.is_file() and 0 < path.stat().st_size <= 4 * 1024**2, "bad_file")
    return path.read_bytes()


def _decode(raw):
    return json.loads(
        raw.decode("utf-8-sig"),
        object_pairs_hook=device._object,
        parse_constant=device._finite,
        parse_float=device._finite,
    )


def _json(path):
    return _decode(_read(path))


def _schedule(quick):
    return {
        mode: [k for k in device.KEYS if k in device.REQUIRED[mode] and (not quick or k.endswith("01"))]
        for mode in device.MODES
    }


def _inputs(meta, order):
    source = TEMPLATE.read_bytes()
    spec = _decode(source)
    need(meta["source_plan"] == sha256(source).hexdigest(), "changed_plan")
    name = meta["bank"]
    need(isinstance(name, str) and re.fullmatch(r"bank-[0-9]{8}-[0-9]{6}", name), "invalid_bank")
    folder = CHECKS / name
    bank = _json(folder / "result.json")
    keys = {k for _, k in order if not k.startswith("E")}
    need(
        bank["synthetic"] is True
        and bank.get("physical", False) is False
        and bank.get("rate", 24000) == 24000
        and bank["plan"] == meta["source_plan"]
        and set(meta["stimuli"]) == keys,
        "wrong_stimuli",
    )
    durations = {}
    for key in keys:
        row = bank["rows"][key]
        expected = spec[device.KEYS[key]][int(key[1:]) - 1]
        if key.startswith("P"):
            need(row["gap_ms"] == expected["ms"], "pause_mismatch")
            expected = expected["prefix"] + expected["suffix"]
        need(
            row.get("key", key) == key
            and row["text"] == expected
            and row["signal_ok"] is True
            and re.fullmatch(key + r"(?:-r[0-9]+-c[0-9]+)?\.wav", row["file"]),
            "wrong_stimulus",
        )
        data = _read(folder / row["file"])
        need(sha256(data).hexdigest() == row["sha256"] == meta["stimuli"][key], "stimulus_hash")
        with wave.open(io.BytesIO(data)) as wav:
            n = wav.getnframes()
            need(
                (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (24000, 1, 2)
                and all(
                    device._number(row[x]) and row[x] >= 0
                    for x in ("duration_s", "leading_ms", "trailing_ms")
                )
                and len(wav.readframes(n)) == n * 2
                and abs(n / 24 - row["duration_s"] * 1000) < 0.1,
                "stimulus_format",
            )
        durations[key] = n / 24 - row["leading_ms"] - row["trailing_ms"]
        need(durations[key] > 0, "empty_stimulus")
    return durations


def _current_sources(meta):
    # An older run can be internally consistent even after the implementation changes.
    sources = meta["provenance"]
    need(
        isinstance(sources, dict)
        and set(GUIDE_SOURCES) <= sources.keys()
        and {"web/app.js", "aisounds/dialogue.py"} <= sources.keys()
        and all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in sources.values()),
        "invalid_provenance",
    )
    # Hash only locally enumerated paths. Never follow a path from the saved plan.
    recorded = {p for p in sources if p.startswith(("aisounds/", "web/"))}
    return recorded == set(APP_SOURCES) and all(
        sha256((REPO / p).read_bytes()).hexdigest() == sources[p] for p in CORE_SOURCES
    )


def _export(folder, label):
    name = label + "-synthetic-export.json"
    raw = _json(folder / "raw" / name)
    marked = _json(folder / name)
    need(
        set(raw)
        == {
            "schema",
            "source",
            "independent_verification",
            "time",
            "limits",
            "summary",
            "sessions",
            "records",
        }
        and raw["schema"] == 2
        and raw["independent_verification"] is False
        and same(marked, {**raw, **FLAGS}),
        "marked_export_mismatch",
    )
    review = device.audit(marked, synthetic_hint=True)
    need(
        review["header_matches"]
        and review["limits_match"]
        and review["summary_matches"]
        and review["in_call_order"]
        and not review["invalid_record_count"]
        and not review["invalid_session_count"]
        and not review["identical_record_copies"]
        and review["synthetic_hint"]
        and not review["export_complete"]
        and same(_json(folder / (label + "-synthetic-audit.json")), {**review, **FLAGS}),
        "export_audit_mismatch",
    )
    return raw, review


def _session(folder, mode, call, claimed, link, minimum, seen):
    """Bind automatic counters to the actual downloaded session, never sum calls."""
    trace = _json(folder / (mode + "-stats.json"))
    ready, samples, cutoff = trace["ready"], trace["samples"], trace["cutoff"]
    sid = ready["session_id"]
    need(
        ready["type"] == "ready"
        and ready["local"] is True
        and ready["mode"] == link["mode"] == mode
        and device._count(ready["sequence"])
        and device._number(ready["observed"])
        and type(sid) is str
        and sid
        and sid not in seen
        and claimed["closed"] is True
        and type(claimed["call_number"]) is int
        and claimed["call_number"] == call == link["call_number"]
        and link["local_only"] is True
        and link["input_error"] is False
        and samples
        and device._count(claimed["automatic_stats"])
        and claimed["automatic_stats"] == len(samples),
        "session_binding",
    )
    seen.add(sid)
    updates = {}
    for a, b in pairwise([ready, *samples]):
        rtc = b["rtc"]
        need(
            b["type"] == "stats"
            and b["session_id"] == sid
            and device._count(b["sequence"])
            and device._number(b["observed"])
            and a["sequence"] < b["sequence"]
            and a["observed"] <= b["observed"]
            and rtc["local_only"] is True
            and not rtc["error"]
            and b["echo"]["enabled"] is (mode == "speaker"),
            "session_or_mode_changed",
        )
        need(
            all(device._count(rtc[k]) and a.get("rtc", {}).get(k, 0) <= rtc[k] for k in COUNTERS)
            and all(device._number(rtc[k]) and rtc[k] >= 0 for k in GAPS)
            and rtc["speech_with_fresh_input"] <= rtc["speech_frames"] <= rtc["send_frames"]
            and rtc["rx_while_tx"] <= rtc["received_frames"],
            "counter_discontinuity",
        )
        updates[b["sequence"]] = b
    need(type(cutoff) is int and cutoff in updates, "missing_cutoff")
    age = (updates[cutoff]["observed"] - ready["observed"]) / 1000
    need(
        age >= minimum
        and device._number(claimed["automatic_s"])
        and round(age, 3) == claimed["automatic_s"]
        and device._count(claimed["exported_s"])
        and claimed["exported_s"] == link["seconds"] >= minimum
        and claimed["observed_15min"] is link["observed_15min"],
        "session_duration",
    )
    for b in reversed(samples):
        elapsed = (b["observed"] - ready["observed"]) / 1000
        if (
            b["sequence"] >= cutoff
            and abs(elapsed - link["seconds"]) < 1.1
            and device._count(b["rtc"]["lost"])
            and all(link[k] == b["rtc"][k] for k in RTC)
        ):
            need(claimed["last_matching_s"] == round(elapsed, 3), "stale_export")
            return ready, updates, cutoff
    raise Inconsistent("stale_export")


def _trials(folder, mode, rows, records, durations, trace):
    ready, updates, cutoff = trace
    last_seq, last_time = ready["sequence"], ready["observed"]
    timeline = {seq: sample["observed"] for seq, sample in updates.items()}
    submitted = iter(records)
    guard_seen = False
    for row in rows:
        k, status = row["key"], row["status"]
        data = _read(folder / f"{mode}-{k}.json")
        need(sha256(data).hexdigest() == row["sha256"], "trial_hash")
        trial = _decode(data)
        need(
            all(trial[flag] is value for flag, value in FLAGS.items())
            and same(trial["row"], {field: v for field, v in row.items() if field != "sha256"})
            and device._number(row["seconds"])
            and row["seconds"] >= 0,
            "trial_metadata",
        )
        item = trial["guide"]
        observed = trial["observation"].get("events") or (item or {}).get("events", [])
        need(type(row["raw_events"]) is int and row["raw_events"] == len(observed), "trial_event_count")
        prior_seq, prior_time = last_seq, last_time
        for e in observed:
            need(
                e["type"] not in {"ready", "hello", "disconnected"}
                and device._number(e["observed"])
                and last_time <= e["observed"],
                "call_restarted",
            )
            last_time = e["observed"]
            if e["type"] in LOCAL_EVENTS:
                guard_seen |= e["type"] == "echo_processing"
                continue
            seq = e["sequence"]
            need(
                e["session_id"] == ready["session_id"]
                and type(seq) is int
                and last_seq < seq < cutoff
                and ((e["type"] == "stats") == (seq in updates))
                and (seq not in updates or same(e, updates[seq])),
                "trial_session_mismatch",
            )
            last_seq = seq
            timeline[seq] = last_time
        if status != "clicked":
            need(
                status in ("timeout", "ui_error") and item is None and row["enabled"] is None, "bad_attempt"
            )
            continue
        record = next(submitted, None)
        need(
            record is not None
            and item["mode"] == record["mode"] == mode
            and item["id"] == record["key"] == k
            and record["kind"] == device.KEYS[k]
            and type(row["enabled"]) is bool
            and item["enabled"] is row["enabled"] is record["passed"],
            "button_or_order",
        )
        # The pre-click event slice may start after a ticker event and ends
        # before the post-click idle and stats messages in the longer capture.
        short = item["events"]
        need(
            last_seq > prior_seq
            and short
            and any(
                e == short[0] and same(observed[i : i + len(short)], short) for i, e in enumerate(observed)
            ),
            "trial_events",
        )
        inject = item["injection"]
        if k.startswith("E"):
            need(inject is None, "unexpected_injection")
        else:
            need(
                inject["key"] == k
                and inject["level"] == 0.82
                and type(inject["rate"]) is int
                and inject["rate"] > 0
                and all(
                    device._number(inject[x]) and inject[x] >= 0 for x in ("start", "end", "at", "until")
                )
                and prior_time <= inject["at"] <= last_time
                and all(
                    abs(inject[b] - inject[a] - durations[k]) < 0.55
                    for a, b in (("start", "end"), ("at", "until"))
                )
                and all(e["sampleRate"] == inject["rate"] for e in short if "sampleRate" in e),
                "wrong_injection",
            )
    need(next(submitted, None) is None, "extra_submission")
    need(last_time <= updates[cutoff]["observed"] and guard_seen is (mode == "speaker"), "guard_or_cutoff")
    need(all(timeline[a] <= timeline[b] for a, b in pairwise(sorted(timeline))), "stats_event_order")


def _mode(mode, keys, rows, review, quick):
    view = review["modes"][mode]
    stats = view["sessions"][0]
    first = view["first"]
    clicked = [r["key"] for r in rows if r["status"] == "clicked"]
    failed = [r["key"] for r in rows if r["enabled"] is False]
    return {
        "planned": len(keys),
        "attempted": len(rows),
        "not_attempted": [],
        "button_disabled": failed,
        "timeouts": [r["key"] for r in rows if r["status"] == "timeout"],
        "ui_errors": [r["key"] for r in rows if r["status"] == "ui_error"],
        "missing_raw_events": [r["key"] for r in rows if not r["raw_events"]],
        "aborted": [],
        "snapshot_available": True,
        "submitted": len(clicked),
        "failed": failed,
        "missing": [k for k in keys if k not in clicked],
        "duplicates": [],
        "measurement_gaps": first["measurement_gaps"],
        "order_and_scores_match": clicked == keys,
        "linked_15min": stats["linked_15min"],
        "thresholds": None
        if quick
        else {
            k: first["browser"][k]
            for k in ("latency", "silence", "questions_met", "scenes_met", "scenes_strict_met")
        },
    }


def _trial_names(folder):
    names = {p.name for p in folder.glob("*.json")}
    need(not names.intersection({"aborted.json", "partial-synthetic-export.json"}), "interrupted_run")
    return {name for name in names if re.fullmatch(r".+-[a-zA-Z][0-9]+\.json", name)}


def _audit(name):
    need(isinstance(name, str) and re.fullmatch(r"guide-[0-9]{8}-[0-9]{6}", name), "invalid_run")
    folder = CHECKS / name
    meta, result = _json(folder / "plan.json"), _json(folder / "result.json")
    quick = meta["quick"]
    plan = _schedule(quick)
    order = [(mode, k) for mode in device.MODES for k in plan[mode]]
    need(
        meta["tag"] == name
        and type(quick) is bool
        and meta["plan"] == plan
        and all(meta[k] is v for k, v in FLAGS.items())
        and meta["target_s"] == (0 if quick else 905)
        and meta["timeout_s"] == (900 if quick else 3000)
        and meta["trial_timeout_s"] == 90
        and same(meta, {k: result[k] for k in meta})
        and result["stage"] == "result"
        and result["closed"] is True
        and set(result["sessions"]) == set(device.MODES)
        and [(r["mode"], r["key"]) for r in result["rows"]] == order
        and _trial_names(folder) == {f"{m}-{k}.json" for m, k in order},
        "plan_or_attempt_order",
    )
    core_match = _current_sources(meta)
    durations = _inputs(meta, order)
    first, _ = _export(folder, "headset")
    final, review = _export(folder, "guide")
    need(
        datetime.fromisoformat(meta["started"])
        <= datetime.fromisoformat(first["time"])
        <= datetime.fromisoformat(final["time"])
        <= datetime.fromisoformat(result["updated"]),
        "export_outside_run",
    )
    need(
        [r["mode"] for r in final["sessions"]] == list(device.MODES)
        and same(first["sessions"], final["sessions"][:1])
        and same(first["records"], [r for r in final["records"] if r["mode"] == "headset"])
        and device._count(result["submitted"])
        and result["submitted"] == len(final["records"]),
        "prior_export_changed",
    )
    sessions, modes = set(), {}
    for call, mode in enumerate(device.MODES, 1):
        rows = [r for r in result["rows"] if r["mode"] == mode]
        records = [r for r in final["records"] if r["mode"] == mode]
        claimed = result["sessions"][mode]
        minimum = meta["target_s"] if mode == "headset" else 0
        trace = _session(folder, mode, call, claimed, final["sessions"][call - 1], minimum, sessions)
        _trials(folder, mode, rows, records, durations, trace)
        s = _mode(mode, plan[mode], rows, review, quick)
        need(same(result["summary"][mode], s), "summary_mismatch")
        stamps = [trace[0]["observed"], *(b["observed"] for b in trace[1].values())]
        modes[mode] = {
            **s,
            "full_denominator": len(device.REQUIRED[mode]),
            "positive_scores": s["submitted"] - len(s["failed"]),
            "one_local_session": True,
            "echo_mode_verified": True,
            "trial_files_verified": len(rows),
            "automatic_stats": len(trace[1]),
            "largest_stats_gap_s": round(max(b - a for a, b in pairwise(stamps)) / 1000, 3),
            "exported_seconds": claimed["exported_s"],
        }
    need(
        device._number(result["elapsed_s"])
        and result["elapsed_s"] >= sum(s["automatic_s"] for s in result["sessions"].values()),
        "overlapping_sessions",
    )
    head = modes["headset"]
    numeric = (
        None
        if quick
        else (
            head["thresholds"]["questions_met"]
            and all(s["thresholds"]["scenes_met"] for s in modes.values())
        )
    )
    machine = all(
        s["order_and_scores_match"]
        and not s["failed"]
        and not s["measurement_gaps"]
        and not s["missing_raw_events"]
        for s in modes.values()
    ) and (
        quick
        or (
            head["linked_15min"]
            and head["thresholds"]["questions_met"]
            and all(s["thresholds"]["scenes_strict_met"] for s in modes.values())
        )
    )
    need(result["machine_checks_ok"] is machine, "machine_verdict_mismatch")
    return {
        **FLAGS,
        "evidence_consistent": True,
        "quick": quick,
        "full_schedule": not quick,
        "planned": len(order),
        "full_denominator": 150,
        "submissions": len(final["records"]),
        "all_150_submitted": len(final["records"]) == 150,
        "failed": sum(len(s["failed"]) for s in modes.values()),
        "measurement_gaps": sum(len(s["measurement_gaps"]) for s in modes.values()),
        "stimuli_verified": len(durations),
        "current_core_sources_match": core_match,
        "process_restart_observable": False,
        "numeric_thresholds_met": numeric,
        "machine_checks_ok": machine,
        "modes": modes,
    }


def audit(name):
    """No caller-supplied path, identifier, event text or exception is printed."""
    try:
        return _audit(name)
    except Inconsistent as exc:
        reason = exc.args[0]
    except (
        OSError,
        EOFError,
        wave.Error,
        struct.error,
        ValueError,
        TypeError,
        LookupError,
        ArithmeticError,
        AttributeError,
        RuntimeError,
    ):
        reason = "missing_or_malformed_evidence"
    return {**device.DISCLAIMER, "evidence_consistent": False, "issue": reason}


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args in (["--help"], ["-h"]):
        print(__doc__)
        return 0
    result = audit(args[0] if len(args) == 1 else None)
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))
    return int(not result["evidence_consistent"])


if __name__ == "__main__":
    raise SystemExit(main())
