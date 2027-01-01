"""Read one manually supplied device-check JSON. Never open devices or write results.

    python -m tools.audit_device_export "AI-Sounds-device-review.json"

stdout is a redacted coverage report. Exit 0 means the export was inspected,
not that its hardware, provenance, timing or listening judgments were verified.
Exit 2 means the file was refused. A schema 1 export lacks per-call links.
The browser's modes/first and modes/latest are aggregate views. Only the
per-call counts can establish whether one call contains all required records.
"""

from __future__ import annotations

import json
import math
import os
import stat
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path, PureWindowsPath

MAX_BYTES = 2 * 1024 * 1024
MODES = ("headset", "speaker")
GROUPS = {
    "latency": ("Q", 30),
    "interrupt": ("I", 20),
    "feedback": ("B", 20),
    "pause": ("P", 10),
    "echo": ("E", 10),
}
KEYS = {f"{prefix}{i:02}": kind for kind, (prefix, n) in GROUPS.items() for i in range(1, n + 1)}
QUESTIONS = {k for k in KEYS if k.startswith("Q")}
SCENES = set(KEYS) - QUESTIONS
REQUIRED = {"headset": set(KEYS), "speaker": SCENES}
QUIET = {f"I{i:02}" for i in (*range(1, 11), 14, 19, 20)}
# Pin the acceptance criteria. Reading limits or summary from the supplied
# file must never alter the arithmetic or relax a threshold.
LIMITS = {
    "interrupt_p95_ms": 300,
    "misses": 1,
    "false_stops": 2,
    "premature": 1,
    "echo": 0,
    "latency_p50_ms": 1000,
    "latency_p95_ms": 2000,
}
COMMON_FLAGS = (
    "complete",
    "passed",
    "overlap",
    "playback_done",
    "paused_and_resumed",
    "muted_manually",
    "cancel_ack",
    "buffer_overflow",
    "error",
)
TIMES = (
    "start_ms",
    "end_ms",
    "render_ms",
    "confirm_ms",
    "gate_ms",
    "release_ms",
    "silence_ms",
    "latency_ms",
)
COUNTERS = (
    "seconds",
    "received_frames",
    "send_frames",
    "rx_while_tx",
    "speech_frames",
    "underruns",
    "lost",
)
DISCLAIMER = {
    "hardware_verified": False,
    "independent_verification": False,
    "manual_review_required": True,
}


def _number(x):
    return type(x) in (int, float) and abs(x) <= 2**53 - 1


def _count(x):
    return type(x) is int and 0 <= x <= 2**53 - 1


def _equal(actual, expected):
    """JSON booleans must not silently compare equal to 0 and 1."""
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict)
            and actual.keys() == expected.keys()
            and all(_equal(actual[k], v) for k, v in expected.items())
        )
    if _number(expected):
        return _number(actual) and actual == expected
    return type(actual) is type(expected) and actual == expected


def _distribution(values):
    xs = sorted(values)
    n = len(xs)
    if not n:
        return {"n": 0}
    # Math.round for nonnegative values, matching web/verify.js (not ties-to-even).
    middle = (xs[(n - 1) // 2] + xs[n // 2]) / 2
    return {
        "n": n,
        "p50": math.floor(middle * 10 + 0.5) / 10,
        "p95": xs[math.ceil(0.95 * n) - 1],
        "max": xs[-1],
    }


def _timed(row, key):
    x = row.get(key)
    return _number(x) and (x >= 0 if key == "silence_ms" else x > 0)


def _summary(rows, attempts):
    """Reproduce the UI totals for a chosen set with exactly one row per key."""
    by = defaultdict(list)
    for r in rows:
        by[r["kind"]].append(r)

    def failures(kind):
        time = {"latency": "latency_ms", "interrupt": "silence_ms"}.get(kind)
        return sum(
            r.get("passed") is not True
            or r.get("complete") is not True
            or (time is not None and not _timed(r, time))
            for r in by[kind]
        )

    latency = _distribution(r["latency_ms"] for r in by["latency"] if _timed(r, "latency_ms"))
    gate = _distribution(r["silence_ms"] for r in by["interrupt"] if _timed(r, "silence_ms"))
    stops = [r for r in by["interrupt"] if r["key"] in QUIET]
    quiet = sum(
        r.get("quiet_after_stop") is True
        and not r.get("unwanted_follow_up")
        and r.get("complete") is True
        and r.get("passed") is True
        for r in stops
    )
    incomplete = sum(r.get("replay_complete") is not True for r in by["feedback"])
    overflow = sum(bool(r.get("buffer_overflow")) for r in rows if r["kind"] != "latency")
    scenes = (
        SCENES <= {r["key"] for r in rows}
        and gate["n"] >= 19
        and gate["p95"] <= LIMITS["interrupt_p95_ms"]
        and failures("interrupt") <= LIMITS["misses"]
        and failures("feedback") <= LIMITS["false_stops"]
        and failures("pause") <= LIMITS["premature"]
        and failures("echo") <= LIMITS["echo"]
    )
    return {
        "completed": len(rows),
        "attempts": attempts,
        "latency": latency,
        "silence": gate,
        "misses": failures("interrupt"),
        "false_stops": failures("feedback"),
        "early_or_failed": failures("pause"),
        "echo_triggers": failures("echo"),
        "held_feedback": sum(bool(r.get("holds")) for r in by["feedback"]),
        "questions_met": (
            latency["n"] == 30
            and failures("latency") == 0
            and latency["p50"] <= LIMITS["latency_p50_ms"]
            and latency["p95"] <= LIMITS["latency_p95_ms"]
        ),
        "scenes_met": scenes,
        "stop_commands": len(stops),
        "quiet_confirmed": quiet,
        "unwanted_follow_up": sum(bool(r.get("unwanted_follow_up")) for r in stops),
        "feedback_recovery_incomplete": incomplete,
        "buffer_overflows": overflow,
        "scenes_strict_met": scenes and quiet == len(QUIET) and not incomplete and not overflow,
    }


def _measurement(r):
    """Check available fields only. Raw event order and audio are not exported."""
    if any(type(r.get(k)) is not bool for k in COMMON_FLAGS):
        return False
    if any(k not in r or (r[k] is not None and not _number(r[k])) for k in TIMES):
        return False
    if not _count(r.get("holds")) or not _count(r.get("spoken_turns")):
        return False
    if not r["complete"] or r["buffer_overflow"] or r["error"] or r["muted_manually"]:
        return False
    if not _number(r["render_ms"]):
        return False
    kind = r["kind"]
    if (kind != "interrupt" and r["silence_ms"] is not None) or (
        kind not in ("latency", "pause") and r["latency_ms"] is not None
    ):
        return False
    if kind != "interrupt" and not r["playback_done"]:
        return False
    if kind == "echo":
        return r["holds"] == 0 and r["spoken_turns"] == 0
    if not _number(r["start_ms"]):
        return False
    if kind in ("latency", "pause"):
        return (
            r["spoken_turns"] == 1
            and r["holds"] == 0
            and _timed(r, "latency_ms")
            and _number(r["end_ms"])
            and r["end_ms"] >= r["start_ms"]
        )
    if not r["overlap"]:
        return False
    if kind == "feedback":
        return (
            r.get("replay_complete") is True
            and _count(r.get("saved_samples"))
            and _count(r.get("replayed_samples"))
            and r["saved_samples"] == r["replayed_samples"]
            and r["spoken_turns"] == 0
            and bool(r["holds"]) == r["paused_and_resumed"]
            and (_number(r["gate_ms"]) if r["holds"] else r["saved_samples"] == 0)
        )
    # A hold can close the existing audio before the server confirms cancel.
    # Compare only marks on the same clock. silence_ms uses audio frame time.
    quiet = r["key"] in QUIET
    return (
        not r["playback_done"]
        and r["holds"] <= 1
        and _timed(r, "silence_ms")
        and all(_number(r[k]) for k in ("gate_ms", "confirm_ms", "release_ms"))
        and r["start_ms"] <= r["confirm_ms"] <= r["release_ms"]
        and r.get("expected_quiet") is quiet
        and type(r.get("quiet_after_stop")) is bool
        and r.get("unwanted_follow_up") is False
        and (not quiet or (r["quiet_after_stop"] and r["spoken_turns"] == 1))
    )


def _session(s, index, modern):
    """Validate one snapshot. Never add counters or seconds across connections."""
    fields = COUNTERS + (("sender_stalls", "speech_with_fresh_input") if modern else ())
    present = any(k in s for k in (*fields, "max_rx_gap_ms", "local_only", "input_error"))
    identity = modern and _count(s.get("call_number")) and s["call_number"] == index
    basic = all(type(s.get(k)) is bool for k in ("spoken", "rendered", "muted", "observed_15min"))
    counters = (
        all(_count(s.get(k)) for k in fields)
        and _number(s.get("max_rx_gap_ms"))
        and s["max_rx_gap_ms"] >= 0
        and type(s.get("local_only")) is bool
        and s["rx_while_tx"] <= s["received_frames"]
        and s["speech_frames"] <= s["send_frames"]
        and (
            not modern
            or (type(s.get("input_error")) is bool and s["speech_with_fresh_input"] <= s["speech_frames"])
        )
    )
    # The one-second review line is an extra continuity check. Counts of
    # scheduling delays above 80 ms are reported separately.
    tx_known = "max_tx_gap_ms" in s
    if tx_known:
        counters = counters and _number(s["max_tx_gap_ms"]) and s["max_tx_gap_ms"] >= 0
    long_gap = counters and (s["max_rx_gap_ms"] >= 1000 or (tx_known and s["max_tx_gap_ms"] >= 1000))
    observed = s.get("observed_15min") is True
    supported = (
        basic
        and counters
        and not long_gap
        and s["seconds"] >= 900
        and min(s["received_frames"], s["send_frames"]) >= 47 * s["seconds"]
        and s["rx_while_tx"] > 50
        and s["spoken"]
        and s["rendered"]
        and not s["muted"]
        and s["local_only"]
        and (
            not modern
            or (
                not s["input_error"]
                and s["speech_frames"] > 50
                and s["speech_with_fresh_input"] >= 0.95 * s["speech_frames"]
                and s["lost"] == s["underruns"] == 0
            )
        )
    )
    # Browser-only track state cannot be derived offline. A false or absent
    # observation must never be upgraded on the strength of counters alone.
    consistent = (
        basic and (not modern or identity) and (not present or counters) and (not observed or supported)
    )
    result = {
        "call_number": index if identity else None,
        "consistent": consistent,
        "has_stats": counters,
        "long_gap_review": long_gap,
        "tx_gap_recorded": tx_known and counters,
        "observed_15min": observed,
        "supports_15min": bool(supported),
        "linked_15min": identity and observed and supported,
    }
    if counters:
        result.update({k: s[k] for k in (*fields, "max_rx_gap_ms", "local_only")})
        if tx_known:
            result["max_tx_gap_ms"] = s["max_tx_gap_ms"]
        if modern:
            result["input_error"] = s["input_error"]
    if basic:
        result.update({k: s[k] for k in ("spoken", "rendered", "muted")})
    return result


def _select(rows):
    first, latest, counts = {}, {}, Counter()
    for r in rows:
        k = r["key"]
        first.setdefault(k, r)
        latest[k] = r
        counts[k] += 1
    return first, latest, counts


def _gaps(selected):
    return sorted(k for k, row in selected.items() if not _measurement(row))


def _call_view(mode, rows, session):
    """A latest-per-key mix is labelled and never counted as an intact rerun."""
    first, latest, counts = _select(rows)
    required = REQUIRED[mode]
    seen = required.intersection(first)
    session["attempts"] = len(rows)
    session["required_seen"] = len(seen)
    session["missing"] = sorted(required - seen)
    session["retested_required"] = sum(counts[k] > 1 for k in seen)
    session["questions_seen"] = len(QUESTIONS.intersection(first))
    session["scenes_seen"] = len(SCENES.intersection(first))
    session["all_required_repeated"] = bool(seen == required and min(counts[k] for k in seen) >= 2)
    for label, selected in (("first", first), ("latest", latest)):
        summary = _summary(selected.values(), len(rows))
        complete = selected.keys() - set(_gaps(selected))
        mixed = label == "latest" and len({counts[k] for k in seen}) > 1
        documented = (
            session["consistent"]
            and session["has_stats"]
            and required <= complete
            and (mode != "headset" or session["linked_15min"])
        )
        session[label] = {
            "mixed_attempt_numbers": mixed,
            "measurement_gaps": sorted(required.intersection(selected) - complete),
            "failed": sorted(k for k in seen if selected[k].get("passed") is not True),
            "latency": summary["latency"],
            "silence": summary["silence"],
            "misses": summary["misses"],
            "false_stops": summary["false_stops"],
            "early_or_failed": summary["early_or_failed"],
            "echo_triggers": summary["echo_triggers"],
            "questions_with_15min": QUESTIONS <= complete and session["linked_15min"],
            "scene_measurements_complete": SCENES <= complete,
            "all_required_measurements": documented,
            "questions_met": summary["questions_met"],
            "scenes_met": summary["scenes_met"],
            "scenes_strict_met": summary["scenes_strict_met"],
        }


def _mode(mode, rows, sessions, unlinked, modern):
    first, latest, counts = _select(rows)
    repeats = {k: r for k, r in latest.items() if counts[k] > 1}
    # Preserve intermediate failures, even if both endpoints were successful.
    history = {k: {"attempts": 0, "failed": [], "measurement_gaps": []} for k in repeats}
    for row in rows:
        if row["key"] not in history:
            continue
        trace = history[row["key"]]
        trace["attempts"] += 1
        if row.get("passed") is not True:
            trace["failed"].append(trace["attempts"])
        if not _measurement(row):
            trace["measurement_gaps"].append(trace["attempts"])
    required = REQUIRED[mode]
    expected_summary = {}
    output = {
        "required": len(required),
        "required_seen": len(required.intersection(first)),
        "attempts": len(rows),
        "unique": len(first),
        "missing": sorted(required - first.keys()),
        "unlinked_attempts": unlinked,
        "retest_attempts": len(rows) - len(first),
        "retested_keys": sorted(repeats),
        "repeated_key_history": history,
        "failed_attempts": sum(r.get("passed") is not True for r in rows),
        "attempts_with_measurement_gaps": sum(not _measurement(r) for r in rows),
        "sessions": sessions,
    }
    for label, selected in (("first", first), ("latest", latest), ("latest_retests_only", repeats)):
        if not selected and label == "latest_retests_only":
            continue
        summary = _summary(
            selected.values(), len(rows) if selected is not repeats else len(rows) - len(first)
        )
        if selected is not repeats and rows:
            expected_summary[label] = summary
        calls = (
            {r["call_number"] for k, r in selected.items() if k in required}
            if modern and not unlinked
            else None
        )
        output[label] = {
            "browser": summary,
            "failed": sorted(k for k, r in selected.items() if r.get("passed") is not True),
            "measurement_gaps": _gaps(selected),
            "mixed_calls": len(calls) > 1 if calls is not None else None,
            "mixed_attempt_numbers": label != "first"
            and len({counts[k] for k in selected if k in required}) > 1,
        }
    output["linked_15min_sessions"] = sum(s["linked_15min"] for s in sessions)
    # Completeness of the first measurement set or an unmixed latest set
    # within a call. A failed manual judgment is still a submitted judgment.
    output["single_call_set_documented"] = any(
        s[label]["all_required_measurements"] and not s[label]["mixed_attempt_numbers"]
        for s in sessions
        if "first" in s
        for label in ("first", "latest")
    )
    return output, expected_summary


def _timestamp(value):
    try:
        return (
            isinstance(value, str)
            and value.endswith("Z")
            and datetime.fromisoformat(value).tzinfo is not None
        )
    except ValueError:
        return False


def audit(data, *, synthetic_hint=False):
    """Inspect an already decoded export. No filesystem or network access."""
    if not isinstance(data, dict):
        raise TypeError("object_required")
    schema = data.get("schema")
    if type(schema) is not int or schema not in (1, 2):
        return {**DISCLAIMER, "supported_schema": False, "export_complete": False}
    modern = schema == 2
    sessions, records = data.get("sessions"), data.get("records")
    report = {
        **DISCLAIMER,
        "schema": schema,
        "supported_schema": True,
        "synthetic_hint": bool(
            synthetic_hint or data.get("synthetic") is True or data.get("physical") is False
        ),
        "header_matches": (
            data.get("source") == "browser_measurement_and_manual_review"
            and data.get("independent_verification") is False
            and _timestamp(data.get("time"))
        ),
        "pinned_limits": dict(LIMITS),
        "limits_match": _equal(data.get("limits"), LIMITS),
        "records_present": isinstance(records, list),
        "sessions_present": isinstance(sessions, list),
        "summary_present": isinstance(data.get("summary"), dict),
        "call_links_in_schema": modern,
        "modes": {},
    }
    sessions = sessions if report["sessions_present"] else []
    records = records if report["records_present"] else []
    if len(sessions) > 256 or len(records) > 4096:
        raise ValueError("too_many_entries")
    by_session, by_mode, per_call = {}, defaultdict(list), defaultdict(list)
    invalid_sessions = invalid_records = duplicate_copies = 0
    for index, s in enumerate(sessions, 1):
        if not isinstance(s, dict) or s.get("mode") not in MODES:
            invalid_sessions += 1
            continue
        entry = _session(s, index, modern)
        by_session[index] = (s["mode"], entry)
        invalid_sessions += not entry["consistent"]

    unlinked, signatures = Counter(), set()
    previous, ordered = 0, True
    for r in records:
        if (
            not isinstance(r, dict)
            or r.get("mode") not in MODES
            or not isinstance(r.get("key"), str)
            or r["key"] not in KEYS
            or KEYS[r["key"]] != r.get("kind")
        ):
            invalid_records += 1
            continue
        mode = r["mode"]
        by_mode[mode].append(r)
        # A retry keeps its own position. Byte-equivalent measurements are a
        # separate warning and must not be accepted as independent evidence.
        sig = json.dumps(r, sort_keys=True, separators=(",", ":"))
        duplicate_copies += sig in signatures
        signatures.add(sig)
        index = r.get("call_number")
        if (
            not modern
            or not _count(index)
            or index not in by_session
            or by_session[index][0] != mode
            or by_session[index][1]["call_number"] != index
        ):
            unlinked[mode] += 1
            continue
        ordered &= index >= previous
        previous = index
        per_call[index].append(r)

    expected = {}
    for mode in MODES:
        calls = []
        for index, (owner, session) in by_session.items():
            if owner != mode:
                continue
            if session["call_number"] is not None:
                _call_view(mode, per_call[index], session)
            calls.append(session)
        result, totals = _mode(mode, by_mode[mode], calls, unlinked[mode], modern)
        report["modes"][mode] = result
        if totals:
            expected[mode] = totals
    report.update(
        {
            "invalid_session_count": invalid_sessions,
            "invalid_record_count": invalid_records,
            "identical_record_copies": duplicate_copies,
            "in_call_order": ordered if modern and not unlinked else None,
            "summary_matches": _equal(data.get("summary"), expected),
        }
    )
    report["export_complete"] = (
        modern
        and not report["synthetic_hint"]
        and report["header_matches"]
        and report["limits_match"]
        and report["summary_matches"]
        and not invalid_sessions
        and not invalid_records
        and not duplicate_copies
        and ordered
        and not unlinked
        and all(report["modes"][m]["single_call_set_documented"] for m in MODES)
    )
    return report


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_json_key")
    return obj


def _finite(value):
    n = float(value)
    if not math.isfinite(n):
        raise ValueError("nonfinite")
    return n


def audit_bytes(blob, *, synthetic_hint=False):
    if not 0 < len(blob) <= MAX_BYTES:
        raise ValueError("size")
    data = json.loads(
        blob.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite
    )
    return audit(data, synthetic_hint=synthetic_hint)


def _local_path(name):
    """Reject URLs, UNC, mapped network drives, devices and links before opening."""
    raw = os.fspath(name)
    if not isinstance(raw, str) or not raw or "\x00" in raw or raw.startswith(("\\", "//")):
        raise ValueError("local_json_only")
    windows = PureWindowsPath(raw)
    if (
        windows.suffix.lower() != ".json"
        or ":" in raw[len(windows.drive) :]
        or (windows.drive and (len(windows.drive) != 2 or not windows.is_absolute() or os.name != "nt"))
        or any(PureWindowsPath(part).is_reserved() for part in windows.parts)
    ):
        raise ValueError("local_json_only")
    path = Path(os.path.abspath(raw))
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        if len(path.drive) != 2 or kernel.GetDriveTypeW(path.anchor) not in (2, 3, 6):
            raise ValueError("nonlocal_drive")
    for part in (*reversed(path.parents), path):
        if os.name == "nt":
            attrs = kernel.GetFileAttributesW(str(part))
            # Reparse points, offline files, and cloud recall placeholders.
            if attrs == -1 or attrs & (0x400 | 0x1000 | 0x40000 | 0x400000):
                raise ValueError("nonlocal_path")
        elif part.is_symlink():
            raise ValueError("symlink")
    return path


def audit_file(name):
    path = _local_path(name)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_BYTES:
        raise ValueError("file_type_or_size")
    with path.open("rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise ValueError("changed_file")
        blob = handle.read(MAX_BYTES + 1)
    if len(blob) != before.st_size:
        raise ValueError("changed_size")
    return audit_bytes(blob, synthetic_hint=path.name.lower().endswith("-synthetic-export.json"))


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args in (["--help"], ["-h"]):
        print(__doc__)
        return 0
    if len(args) != 1 or args[0].startswith("-"):
        print(json.dumps({**DISCLAIMER, "one_local_json_required": True}))
        return 2
    try:
        report = audit_file(args[0])
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        # Never interpolate a filename, malformed JSON key, content, or exception.
        print(json.dumps({**DISCLAIMER, "file_refused": True}))
        return 2
    print(json.dumps(report, allow_nan=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
