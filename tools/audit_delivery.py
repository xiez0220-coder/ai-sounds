"""Offline review of G01–G04 browser and launcher evidence.

python -m tools.audit_delivery --jobs jobs-YYYYMMDD-HHMMSS --devices devices-YYYYMMDD-HHMMSS --ui ui-YYYYMMDD-HHMMSS --launch launch-YYYYMMDD-HHMMSS
The console summary is redacted. Use tools.release_report to join it with the scene and transport reports.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from hashlib import sha256
from itertools import pairwise

from aisounds.paths import CHECKS, REPO, load_json
from aisounds.sound import metrics, pcm_from_wav


def read(tag, kind, filename="result.json"):
    if not isinstance(tag, str) or not re.fullmatch(re.escape(kind) + r"-[0-9]{8}-[0-9]{6}", tag):
        raise ValueError("bad batch")
    path = CHECKS / tag / filename
    if path.resolve() != path or not path.is_file():
        raise ValueError("missing evidence")
    return load_json(path)


def task_evidence(raw, info):
    """Reconstruct each job, with identifiers scoped to the individual call."""
    jobs = defaultdict(list)
    order = {}
    faults = {}
    for e in raw:
        sid = e.get("session_id")
        if "sequence" in e:
            if not sid or e["sequence"] <= order.get(sid, -1):
                raise ValueError("out-of-order event")
            order[sid] = e["sequence"]
        if e["type"] == "error":
            name = e["error"]
            faults[name] = faults.get(name, 0) + 1
        if e["type"] == "job":
            if not sid or not e["job_id"] or e["job"] not in ("models", "project"):
                raise ValueError("unexpected job")
            jobs[(sid, e["job_id"])].append(e)

    statuses = set()
    timed = cancelled = replayed = 0
    completed = []
    for (sid, _), events in jobs.items():
        head, last = events[0], events[-1]
        if head["status"] != "running" or head["percent"] != 0:
            raise ValueError("missing start")
        for a, b in pairwise(events):
            if not (
                a["job"] == b["job"]
                and a["source_turn"] == b["source_turn"]
                and a["revision"] <= b["revision"]
                and 0 <= a["percent"] <= b["percent"] <= 100
                and a["at"] <= b["at"]
            ):
                raise ValueError("invalid progression")
            if a["status"] != "running" or a["revision"] == b["revision"]:
                if any(a[k] != b[k] for k in ("revision", "status", "percent", "result")):
                    raise ValueError("terminal job mutated")
                replayed += 1
        state = last["status"]
        statuses.add(state)
        if state == "timeout":
            timed += 1
        if state == "cancelled":
            cancelled += 1
        if state == "completed" and head["job"] == "models":
            completed.append((sid, events))
    allowed = {"job_denied", "unknown_job"}
    contract = bool(
        statuses.issubset({"running", "timeout", "cancelled", "completed"})
        and timed
        and cancelled
        and replayed
        and info["other_session"] == 409
        and info["cli_cannot_join"] == 403
        and info["dedup"]
        and info["denied_unknown_job"]
        and info["cancel"]
        and faults.get("job_denied") == 1
        and set(faults) <= allowed
    )
    g1 = {
        "passed": contract,
        "timeouts": timed,
        "cancelled": cancelled,
        "unchanged_terminal_replays": replayed,
        "unknown_job_denials": faults.get("unknown_job", 0),
    }
    if len(completed) != 1:
        raise ValueError("missing unique hash run")
    sid, flow = completed[0]
    first, last = flow[0], flow[-1]
    trail = [e for e in raw if first["at"] <= e["at"] <= last["at"] and e.get("session_id", sid) == sid]

    def single(kind):
        found = [e for e in trail if e["type"] == kind]
        if len(found) != 1:
            raise ValueError("ambiguous foreground response")
        return found[0]

    speaking = single("thinking")
    interrupted = single("interrupted")
    released = single("released")
    audible = next(e for e in trail if e["type"] == "render_start")
    interleaved = info["interleaved"]
    observed = {
        "job_ms": round(last["at"] - first["at"], 2),
        "audio_ms": round(audible["at"] - first["at"], 2),
        "interrupted_ms": round(interrupted["at"] - first["at"], 2),
        "progress_events": len(flow),
        "release_ms": released["release_ms"],
    }
    g2 = {
        "passed": bool(
            first["at"] < speaking["at"] < audible["at"] < interrupted["at"] <= released["at"] < last["at"]
            and speaking["turn_id"] == interrupted["turn_id"] == released["turn_id"]
            and len(flow) > 3
            and "SHA-256" in last["result"]
            and last["percent"] == 100
            and last["history_only"]
            and last["source_turn"] < last["turn_id"]
            and not any(e["type"] == "delta" and "SHA-256" in e["text"] for e in raw)
            and all(interleaved[k] == v for k, v in observed.items())
        ),
        **observed,
        "late_result_history_only": last["history_only"],
    }
    o = info.get("browser_offline", {})
    offline_fields = (
        "in_flight_job_and_playout",
        "offline_observed",
        "gateway_remained_up",
        "media_released_while_offline",
        "new_session",
        "no_old_activity",
        "fresh_voice_turn",
        "passed",
    )
    old_ops = o.get("rejected_old_operations", 0)
    method = o.get("disconnect_method")
    # Initial call -> signaling cut -> recovery -> browser offline -> recovery.
    # A recovery is also the starting point for the next fault injection.
    lifecycle = [e for e in raw if e["type"] in ("hello", "ready", "disconnected")]
    calls = [e.get("session_id") for e in lifecycle if e["type"] == "ready"]
    linked = (
        [e["type"] for e in lifecycle] == ["hello", "ready", "disconnected"] * 3
        and calls == list(order)
        and [e.get("session_id") for e in lifecycle if e["type"] == "hello"] == calls
    )
    g3 = {
        "passed": bool(
            info["passed"]
            and info["physical"] is False
            and info["muted"] is True
            and info["requests_local"]
            and info["reconnect_isolated"]
            and info["mute_recovery"]
            and linked
            and old_ops == 2
            and faults.get("unknown_job", 0) >= old_ops + 1
            and o.get("scope") == "temporary_playwright_context"
            and o.get("physical_network_changed") is False
            and all(o.get(k) is True for k in offline_fields)
            and o.get("http_before") == o.get("http_restored") == 200
            and o.get("http_offline") in (200, "unreachable", "timeout")
            and o.get("stable_terminal_replies") == 3
            and o.get("visible_result_rows") == 1
            and method in ("automatic", "hangup_while_offline")
        ),
        "sessions": len(order),
        "offline_observed": o.get("offline_observed") is True,
        "physical_network_changed": o.get("physical_network_changed"),
        "loopback_http_interrupted": o.get("http_interrupted"),
        "loopback_ws_pong": o.get("loopback_pong"),
        "automatic_disconnect": method == "automatic",
        "old_operations_rejected": old_ops,
        "fresh_voice_turn": o.get("fresh_voice_turn") is True,
    }
    return {"G01": g1, "G02": g2, "G03": g3}


def retention_evidence(tag, data):
    """Compare each saved export with its actual predecessor on this page."""
    from tools.audit_device_export import GROUPS
    from tools.audit_device_export import audit as inspect

    history = data.get("history")
    if not history:
        return False
    sessions, previous = [], []
    reconnect = history["reconnect"]
    if (
        not history["passed"]
        or len(history["manual"]) != 2
        or history["disconnect"]["method"] != "dialogue_websocket_close"
        or not reconnect["same_page"]
        or reconnect["call_number"] != 3
        or not reconnect["prior_records_retained"]
        or reconnect["new_key"] != "Q02"
        or reconnect["mode"] != "speaker"
    ):
        return False
    calls = [*history["manual"], history["disconnect"]]
    snapshots = (
        ("headset", "headset-ended", 5),
        ("speaker", "speaker-ended", 10),
        ("speaker-reconnected", "speaker-disconnected", 11),
    )
    expected = [(r["mode"], r["id"], r["enabled"]) for r in data["rows"]]
    expected.append(("speaker", "Q02", reconnect["new_case_enabled"]))
    for n, (start, end, count) in enumerate(snapshots, 1):
        release = calls[n - 1]
        if not (
            release["mode"] == ("headset" if n == 1 else "speaker")
            and release["records_unchanged"] is True
            and release["records"] == count
            and release["synthetic_calls_before"]
            == release["synthetic_calls_after"]
            == n
            == release["sessions"]
            and release["live_before"] == release["live_after"] == 0
        ):
            return False
        active, ended = (read(tag, "devices", key + "-synthetic-export.json") for key in (start, end))
        rows = ended["records"]
        if not (
            active["records"] == rows
            and rows[: len(previous)] == previous
            and active["summary"] == ended["summary"]
            and len(ended["sessions"]) == len(active["sessions"]) == n
            and ended["sessions"][:-1] == sessions == active["sessions"][:-1]
            and all(r["call_number"] == n for r in rows[len(previous) :])
            and [(r["mode"], r["key"], r["passed"]) for r in rows] == expected[:count]
        ):
            return False
        for snapshot in (active, ended):
            report = inspect(snapshot, synthetic_hint=True)
            if not (
                report["in_call_order"]
                and report["summary_matches"]
                and report["limits_match"]
                and report["header_matches"]
                and not report["invalid_record_count"]
                and not report["invalid_session_count"]
                and not report["identical_record_copies"]
                and not report["export_complete"]
                and not report["hardware_verified"]
                and all("max_tx_gap_ms" in c and "max_rx_gap_ms" in c for c in snapshot["sessions"])
            ):
                return False
        sessions, previous = ended["sessions"], rows
    for stage in ("before", "after"):
        for kind, (prefix, total) in GROUPS.items():
            tested = ["Q02"] if stage == "after" and kind == "latency" else []
            item = reconnect[stage][kind]
            if item != {
                "selected": prefix + "01",
                "total": total,
                "recorded": len(tested),
                "tested": tested,
            }:
                return False
    return True


def review_ui(devices, ui, launch):
    dev = read(devices, "devices")
    views = read(ui, "ui")
    boot = read(launch, "launch")
    required = {(mode, k) for mode in ("headset", "speaker") for k in ("Q01", "I01", "B04", "P01", "E07")}
    scenario = bool(
        len(dev["rows"]) == len(required)
        and {(r["mode"], r["id"]) for r in dev["rows"] if r["enabled"]} == required
        and dev["physical"] is False
        and dev["human_review"] is False
        and dev["muted"]
        and dev["local"]
        and not dev["errors"]
        and dev["export_without_audio_or_text"]
        and dev["passed"]
        and len(dev["checks"]) == 6
        and {(r["mode"], r["width"]) for r in dev["checks"] if not r["clipped"]}
        == {(m, w) for m in ("headset", "speaker") for w in (320, 390, 1366)}
    )
    responsive = bool(
        views["passed"]
        and views["mic_refusal_recovered"]
        and views["invite_replay_rejected"]
        and not views["errors"]
        and views["phase1_only"]
        and len(views["checks"]) == 8
        and {
            (r["view"], r["width"])
            for r in views["checks"]
            if not r["clipped"] and r["pageWidth"] <= r["width"]
        }
        == {(m, w) for m in ("Talk", "Read") for w in (320, 390, 1024, 1366)}
    )
    phases = boot["phases"]
    pids = boot["pids"]
    fallback = bool(
        boot["passed"]
        and boot["simultaneous"]
        and boot["stopped"]
        and boot["muted"]
        and phases == [2, 2, 1, 2, 1]
        and len(pids) == 5
        and pids[0] == pids[1]
        and all(x != y for x, y in pairwise(pids[1:]))
    )
    docs = all(
        (REPO / f).is_file()
        for f in (
            "启动语音对话.cmd",
            "仅启动朗读.cmd",
            "停止语音服务.cmd",
            "docs/10-run.md",
            "docs/12-phase2.md",
        )
    )
    retained = retention_evidence(devices, dev)
    return {
        "passed": scenario and responsive and fallback and docs and ("history" not in dev or retained),
        "history_verified": retained,
        "device_dialog": scenario,
        "human_test": False,
        "offline_ui": responsive,
        "switch_and_exit": fallback,
        "reader_and_device_views": len(views["checks"]) + len(dev["checks"]),
        "instructions": docs,
    }


def audit(jobs, devices, ui, launch):
    info = read(jobs, "jobs")
    evidence = task_evidence(read(jobs, "jobs", "events.json"), info)
    wave = CHECKS / jobs / "reader.wav"
    if wave.resolve() != wave:
        raise ValueError("invalid reader location")
    wav = wave.read_bytes()
    fallback = info["reader_fallback"]
    ok = bool(
        fallback["playback"]
        and sha256(wav).hexdigest() == fallback["sha256"]
        and metrics(pcm_from_wav(wav))["signal_ok"]
    )
    final = review_ui(devices, ui, launch)
    final["reader_wav"] = ok
    final["passed"] &= ok
    evidence["G04"] = final
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("jobs", "devices", "ui", "launch"):
        parser.add_argument("--" + name, required=True)
    result = audit(**vars(parser.parse_args()))
    print(json.dumps(result, indent=2, allow_nan=False))
    raise SystemExit(0 if all(r["passed"] for r in result.values()) else 1)
