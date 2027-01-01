"""Recalculate an endurance trial without audio capture or playback.

Run python -m tools.audit_endurance endurance-YYYYMMDD-HHMMSS. Anonymized
metrics are printed to stdout. Read both rtc_15min and strict in each mode,
then inspect the private numbered trials for any flagged rows.
"""

from __future__ import annotations

import argparse
import json
from itertools import pairwise

from tools.audit_delivery import read
from tools.audit_latency import attribute_response
from tools.audit_scenes import session_setup_verified, trial_setup_verified
from tools.endurance import media_window, totals
from tools.mic_bank import DIGEST, PLAN, load_bank


def need(ok):
    if not ok:
        raise ValueError("incomplete or inconsistent endurance evidence")


def ordered(events, session, previous, requests):
    """Check all observed control messages, even ones interleaved with a job."""
    for event in events:
        if "sequence" in event:
            need(event["sequence"] > previous and event["session_id"] == session)
            previous = event["sequence"]
        if event["type"] == "thinking":
            request = event["request_id"]
            need(request and request not in requests)
            requests.add(request)
    return previous


def manual(events, row, with_job):
    def only(kind):
        items = [e for e in events if e["type"] == kind]
        need(len(items) == 1)
        return items[0]

    interrupted, release, turn = only("interrupted"), only("released"), only("thinking")
    gates = [e for e in events if e["type"] == "gate" and e["closed"] and e["command"] == "mute"]
    heard = [e for e in events if e["type"] == "render_start"]
    need(
        gates
        and heard
        and turn["turn_id"] == interrupted["turn_id"] == release["turn_id"]
        and turn["observed"] <= heard[0]["observed"] < interrupted["observed"] <= release["observed"]
        and interrupted["reason"] == "manual"
        and release["release_ms"] == row["release_ms"]
        and not any(
            e["type"] in {"render_start", "delta", "synthesized", "generated", "thinking", "final"}
            and e["observed"] > gates[0]["observed"]
            for e in events
        )
    )
    jobs = [e for e in events if e["type"] == "job"]
    if not with_job:
        need(not jobs and row["job"] is None)
        return
    running = [e for e in jobs if e["status"] == "running"]
    done = [e for e in jobs if e["status"] == "completed"]
    need(len({e["job_id"] for e in jobs}) == 1 and running and len(done) == 1)
    need(
        running[0]["observed"] <= turn["observed"] < interrupted["observed"] <= done[0]["observed"]
        and done[0]["history_only"] is True
        and done[0]["percent"] == 100
        and "SHA-256" in done[0]["result"]
        and row["job"]
        == {
            "completed": True,
            "history": True,
            "verified": True,
            "ms": round(done[0]["at"] - running[0]["at"], 1),
        }
    )


def media_evidence(run):
    """Verify the actual server mode and flag a one-second media gap for review."""
    rtc = run["stats"]["rtc"]
    expected = run["mode"] == "speaker"
    observations = run["observations"]
    setup = (
        run["mode"] in ("headset", "speaker")
        and all(
            run.get(point, {}).get("echo", {}).get("enabled") is expected
            for point in ("initial_stats", "stats")
        )
        and bool(observations)
        and all(obs.get("echo_enabled") is expected for obs in observations)
    )
    gaps = [
        segment.get("rtc", {}).get(field)
        for segment in (run.get("initial_stats", {}), run["stats"])
        for field in ("max_rx_gap_ms", "max_tx_gap_ms")
    ] + [obs.get(field) for obs in observations for field in ("max_gap_ms", "max_tx_gap_ms")]
    measured = all(type(x) in (int, float) and 0 <= x < float("inf") for x in gaps)
    return {
        "setup_verified": setup,
        "gap_coverage": measured,
        "no_second_gap": measured and max(gaps) < 1000,
        "max_tx_gap_ms": rtc.get("max_tx_gap_ms"),
        "sender_stalls": rtc.get("sender_stalls"),
    }


def continuity(run, duration):
    snapshots = run["observations"]
    before, after, final = run["initial_browser"], run["after"], run["browser"]
    need(
        before["realMic"] is False
        and final["realMic"] is False
        and not after["live"]
        and after["ctx"] == "closed"
        and duration <= run["seconds"]
        and snapshots
        and len(snapshots) == len(run["rows"])
        and abs(snapshots[-1]["seconds"] - run["seconds"]) < 5
        and all(s["queue"] == 0 and s["connected"] and s["instances"] == run["initial"] for s in snapshots)
    )
    for a, b in pairwise(snapshots):
        need(a["seconds"] < b["seconds"] and a["rx"] < b["rx"] and a["tx"] < b["tx"])
    rtc = run["stats"]["rtc"]
    need(
        snapshots[-1]["tx"] <= rtc["send_frames"]
        and snapshots[-1]["rx"] <= rtc["received_frames"]
        and 0 <= rtc["speech_with_fresh_input"] <= rtc["speech_frames"] <= rtc["send_frames"]
    )
    window = media_window(run)
    if "initial_stats" in run:
        initial = run["initial_stats"]
        need(initial["session_id"] == run["stats"]["session_id"])
        need(initial["rtc"]["speech_frames"] == initial["rtc"]["speech_with_fresh_input"] == 0)
        need(0 <= initial["rtc"]["send_frames"] <= snapshots[0]["tx"])
        need(0 <= initial["rtc"]["received_frames"] <= snapshots[0]["rx"])
    summary = totals(run)
    need(summary == run["summary"])
    setup = media_evidence(run)
    setup["setup_verified"] &= session_setup_verified(
        {"mode": run["mode"], "before": before, "after": final, "server": run["stats"]}, run["mode"]
    )
    return {
        **summary,
        "warmup_excluded": "initial_stats" in run,
        **setup,
        "rx": window["rx"],
        "tx": window["tx"],
        "speech": window["speech"],
        "speech_with_fresh_input": window["fresh"],
        "lost": rtc["lost"],
        "browser_lost": final.get("lost"),
        "concealed": final.get("concealed"),
        "underruns": rtc["underruns"],
        "max_rx_gap_ms": rtc["max_rx_gap_ms"],
        "max_dom_rows": max(s["dom_rows"] for s in snapshots),
    }


def audit(name):
    def record(file):
        return read(name, "endurance", file)

    data, plan = record("result.json"), record("plan.json")
    need(
        data["tag"] == name
        and data["plan"] == DIGEST
        and data["physical"] is False
        and data["synthetic"] is True
        and data["muted"] is True
        and data["closed"] is True
        and data["local"] is True
        and data["errors"] == []
        and plan["runs"] == []
        and all(data[k] == v for k, v in plan.items() if k != "runs")
        and data["modes"] in (["headset"], ["speaker"], ["headset", "speaker"])
        and [r["mode"] for r in data["runs"]] == data["modes"]
        and ("idle" in data) == data["idle_check"]
    )
    banks = [(b, load_bank(b)) for b in data["inputs"]]
    need(banks)
    modes, sessions, requests = {}, set(), set()
    for run in data["runs"]:
        mode, session = run["mode"], run["stats"]["session_id"]
        need(session and session not in sessions)
        sessions.add(session)
        summary = continuity(run, data["seconds_per_mode"])
        q = stops = seq = 0
        problems = []
        for i, row in enumerate(run["rows"], 1):
            need(row["index"] == i)
            base = f"{mode}/{i:04}/"
            if i % 8 == 0:
                packet = record(base + "manual.json")
                need(row["kind"] == "manual" and {**packet["summary"], "index": i} == row)
                if row["ok"]:
                    manual(packet["events"], row, with_job=stops % 3 == 0 and stops < 120)
                else:
                    problems.append(i)
                stops += 1
            else:
                key = f"Q{q % 30 + 1:02}"
                bank, sources = banks[(q + q // 30) % len(banks)]
                packet = record(base + f"{mode}-{key}.json")
                raw = packet["summary"]
                need(
                    row["kind"] == "spoken"
                    and row["bank"] == bank
                    and raw["mode"] == mode
                    and raw["case"] == "latency"
                    and raw["key"] == row["key"] == key
                    and row["latency_ms"] == raw["first_render_ms"]
                    and row["interrupted"] == raw["interrupt"]
                    and all(row[f] == raw[f] for f in ("ok", "phone_error", "complete"))
                )
                summary["setup_verified"] &= trial_setup_verified(
                    raw, packet["events"], PLAN, mode, run["browser"].get("rate")
                )
                if not row["ok"] or attribute_response(packet["events"], raw, sources[key]):
                    problems.append(i)
                q += 1
            seq = ordered(packet["events"], session, seq, requests)
        modes[mode] = {
            **summary,
            "flagged_rows": problems,
            "chain_ok": not problems,
            "audited": summary["strict"]
            and not problems
            and summary["setup_verified"]
            and summary["no_second_gap"],
        }
    idle = None
    if data["idle_check"]:
        check = data["idle"]
        packet = record("wake/" + data["modes"][0] + "-Q01.json")
        raw = packet["summary"]
        need(check["bank"] == banks[0][0] and check["warm_question_ms"] == raw["first_render_ms"])
        need(check["before"] == data["runs"][-1]["initial"] and check["completed"] == raw["complete"])
        if check["ok"]:
            need(
                check["old_pids_gone"]
                and 175 <= check["idle_elapsed_s"] <= 195
                and raw["ok"]
                and not attribute_response(packet["events"], raw, banks[0][1]["Q01"])
                and set(check["before"].values()).isdisjoint(check["after"].values())
            )
        idle = {
            k: check[k] for k in ("ok", "idle_elapsed_s", "rss_unloaded_mib", "wake_s", "warm_question_ms")
        }
        session = check.get("session", {})
        sid = session.get("server", {}).get("session_id")
        mode = data["modes"][0]
        idle["setup_verified"] = bool(
            sid
            and sid not in sessions
            and raw["key"] == "Q01"
            and session_setup_verified(session, mode)
            and trial_setup_verified(raw, packet["events"], PLAN, mode, session["after"]["rate"])
            and ordered(packet["events"], sid, 0, requests) > 0
        )
    need(data["strict"] == (all(m["strict"] for m in modes.values()) and (idle is None or idle["ok"])))
    return {
        "physical": False,
        "modes": modes,
        "idle": idle,
        "passed": data["strict"]
        and all(m["audited"] for m in modes.values())
        and (idle is None or idle["setup_verified"]),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    try:
        analysis = audit(ap.parse_args().name)
    except (OSError, LookupError, TypeError, ValueError, ArithmeticError):
        ap.error("invalid endurance evidence")
    print(json.dumps(analysis, indent=2, allow_nan=False))
    raise SystemExit(0 if analysis["passed"] else 1)
