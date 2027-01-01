"""Continuous silent WebRTC soak through the local UI, with actual inference.

python -m tools.endurance --bank bank-YYYYMMDD-HHMMSS --mode both --seconds 910 --idle-check
Use a second --bank to alternate speakers. Results and incremental checkpoints
go to private checks/endurance-*. Inspect result.json after the run. A STOP file
in that folder aborts the exercise and closes only this test's own processes.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
from pathlib import Path
from time import perf_counter

import psutil

from aisounds.paths import CHECKS, save_json
from tools.duplex_check import percentiles, provenance, question
from tools.duplex_lab import choose, studio
from tools.harness import Harness
from tools.mic_bank import DIGEST, PLAN, folder_for, load_bank
from tools.monitor import Watch


def memory(pid):
    return round(psutil.Process(pid).memory_info().rss / 2**20, 1)


def instance(app):
    result = {}
    for kind, name in (("tts", "breeze-server.exe"), ("llm", "llama-server.exe")):
        pids = app.children(name)
        if len(pids) != 1:
            raise RuntimeError(f"{kind} count {len(pids)}")
        result[kind] = pids[0]
    return result


def media_window(report):
    """Remove packets from WebRTC negotiation and model warmup, if recorded."""
    final = report["stats"]["rtc"]
    initial = report.get("initial_stats", {}).get("rtc", {})
    browser = report["browser"]
    before = report["initial_browser"] if initial else {}
    return {
        "rx": final["received_frames"] - initial.get("received_frames", 0),
        "tx": final["send_frames"] - initial.get("send_frames", 0),
        "speech": final["speech_frames"] - initial.get("speech_frames", 0),
        "fresh": final["speech_with_fresh_input"] - initial.get("speech_with_fresh_input", 0),
        "browser_rx": browser.get("received", 0) - before.get("received", 0),
        "browser_tx": browser.get("sent", 0) - before.get("sent", 0),
    }


def totals(report):
    rows = report["rows"]
    turns = [r for r in rows if r["kind"] == "spoken"]
    probes = [r for r in rows if r["kind"] == "manual"]
    elapsed = report["seconds"]
    server = report["stats"]["rtc"]
    browser = report["browser"]
    burst = report["observations"]
    count = media_window(report)
    received, sent = count["rx"], count["tx"]
    measure = max(elapsed, 1)
    concurrent = count["fresh"] / max(1, count["speech"])
    rtc_ok = bool(
        elapsed >= 900
        and received >= 49 * measure
        and sent >= 49 * measure
        and server["local_only"]
        and not server["error"]
        and server["lost"] == 0
        and browser.get("lost") == 0
        and server["underruns"] == 0
        and 0.95 <= concurrent <= 1
        and browser["pc"] == "connected"
        and browser["live"] == browser["enabled"] == 1
        and browser["ctx"] == "running"
        and browser["realMic"] is False
        and count["browser_rx"] >= 0.98 * sent
        and count["browser_tx"] >= 0.98 * received
        and len(turns) >= 30
        and len(burst) == len(rows)
        and 500 <= count["speech"] <= sent
        and all(s["instances"] == report["initial"] and s["connected"] for s in burst)
    )
    return {
        "seconds": elapsed,
        "turns": len(turns),
        "answers_completed": sum(t["complete"] for t in turns),
        "answers_ok": sum(t["ok"] for t in turns),
        "failed": [t["index"] for t in turns if not t["ok"]],
        "automatic_interruptions": sum(t["interrupted"] for t in turns),
        "latency_all_ms": percentiles([t["latency_ms"] for t in turns]),
        "manual_stops": len(probes),
        "real_jobs": sum(t["job"] is not None for t in probes),
        "manual_release_ms": percentiles([t["release_ms"] for t in probes]),
        "manual_ok": bool(probes and all(t["ok"] for t in probes)),
        "rx_fps": round(received / measure, 3),
        "tx_fps": round(sent / measure, 3),
        "simultaneous_ratio": round(concurrent, 5),
        "rss_min_mib": min((s["rss_mib"] for s in burst), default=None),
        "rss_max_mib": max((s["rss_mib"] for s in burst), default=None),
        "rtc_15min": rtc_ok,
        "strict": rtc_ok and all(t["ok"] for t in rows) and any(t["job"] is not None for t in probes),
    }


async def manual(lab, i, job):
    start = await lab.index()
    job_id = None
    if job:
        await lab.page.click("#checkJob")
        j = await lab.wait("job", start, status="running")
        job_id = j["job_id"]
    thinking = await lab.typed(PLAN["intros"][i % len(PLAN["intros"])])
    turn = thinking["turn_id"]
    heard = await lab.wait("render_start", start, seconds=12)
    await asyncio.sleep(0.32 + (i % 5) * 0.08)
    await lab.interrupt()
    stop = await lab.wait("interrupted", start, turn_id=turn, seconds=4)
    release = await lab.wait("released", start, turn_id=turn, seconds=5)
    job_result = None
    if job:
        done = await lab.wait("job", start, job_id=job_id, status="completed", seconds=45)
        job_result = {
            "completed": done["percent"] == 100,
            "history": done["history_only"],
            "verified": "SHA-256" in done["result"],
            "ms": round(done["at"] - j["at"], 1),
        }
    await lab.quiet(510)
    events = await lab.events(start)
    gate = choose(events, "gate", closed=True, command="mute")
    valid = bool(
        heard["observed"] < stop["observed"] <= release["observed"]
        and stop["reason"] == "manual"
        and gate
        and not any(
            e["type"] in ("render_start", "delta", "synthesized", "generated", "thinking", "final")
            and e["observed"] > gate["observed"]
            for e in events
        )
        and (not job or job_result["completed"] and job_result["verified"] and job_result["history"])
    )
    return {"kind": "manual", "ok": valid, "release_ms": release["release_ms"], "job": job_result}, events


async def sample(lab, start):
    browser = await lab.state()
    stats = await lab.stats()
    activity = await lab.app.health()
    return {
        "seconds": round(perf_counter() - start, 2),
        "rss_mib": memory(lab.app.server_pid),
        "instances": instance(lab.app),
        "connected": browser["pc"] == "connected"
        and browser["live"] == 1
        and browser["enabled"] == 1
        and browser["ctx"] == "running"
        and not stats["rtc"]["error"],
        "rx": stats["rtc"]["received_frames"],
        "tx": stats["rtc"]["send_frames"],
        "underruns": stats["rtc"]["underruns"],
        "max_gap_ms": stats["rtc"]["max_rx_gap_ms"],
        "max_tx_gap_ms": stats["rtc"]["max_tx_gap_ms"],
        "echo_enabled": stats["echo"]["enabled"],
        "browser_lost": browser.get("lost"),
        "browser_concealed": browser.get("concealed"),
        "queue": activity["waiting"],
        "starts": activity["instance_starts"],
        "dom_rows": await lab.page.locator("#log .line").count(),
    }


async def exercise(lab, mode, seconds, banks, result, folder, watch):
    await lab.start(mode)
    initial_stats = await lab.stats()
    initial_browser = await lab.state()
    start = perf_counter()
    report = {
        "mode": mode,
        "ready_s": lab.ready_s,
        "initial": instance(lab.app),
        "initial_stats": initial_stats,
        "initial_browser": initial_browser,
        "initial_rss_mib": memory(lab.app.server_pid),
        "observations": [],
        "rows": [],
        "seconds": 0,
    }
    result["runs"].append(report)
    path = folder / mode
    path.mkdir()
    q = stops = 0
    while perf_counter() - start < seconds:
        n = len(report["rows"]) + 1
        dest = path / f"{n:04}"
        dest.mkdir()
        if n % 8 == 0:
            row, events = await manual(lab, stops, job=stops % 3 == 0 and stops < 120)
            save_json(dest / "manual.json", {"summary": row, "events": events})
            stops += 1
        else:
            # Use both voices and rotate the index each cycle to avoid binding
            # e.g. all even-numbered questions to one bank for the entire run.
            name, bank, base = banks[(q + q // 30) % len(banks)]
            lab.loaded.clear()
            raw = await question(lab, "latency", q % 30, bank, base, dest)
            row = {
                "kind": "spoken",
                "ok": raw["ok"],
                "bank": name,
                "key": raw["key"],
                "complete": raw["complete"],
                "latency_ms": raw["first_render_ms"],
                "phone_error": raw["phone_error"],
                "interrupted": raw["interrupt"],
            }
            q += 1
        row["index"] = n
        report["rows"].append(row)
        snap = await sample(lab, start)
        report["observations"].append(snap)
        report["seconds"] = snap["seconds"]
        if snap["instances"] != report["initial"] or not snap["connected"]:
            raise RuntimeError("engine restarted or media stream disconnected")
        if not lab.local() or lab.js_errors or snap["queue"]:
            raise RuntimeError("unexpected network request, script error or stalled queue")
        # Only discard copies retained by the test instrument, never application history.
        await lab.page.evaluate("() => {lab.events.splice(0)}")
        if n % 5 == 0 or n == 1 or not row["ok"]:
            result["resources"] = watch.summary()
            save_json(folder / "progress.json", result)
            print(mode, n, snap["seconds"], snap["rx"], snap["tx"], snap["rss_mib"], row["ok"], flush=True)
    report["browser"] = await lab.state()
    report["stats"] = await lab.stats()
    report["seconds"] = round(perf_counter() - start, 3)
    report["summary"] = totals(report)
    await lab.stop()
    report["after"] = await lab.state()
    if report["after"]["live"] or report["after"]["ctx"] != "closed":
        raise RuntimeError("input track or audio context survived hangup")
    await lab.app.wait(active=0, waiting=0)
    save_json(folder / "progress.json", result)
    print(mode, report["summary"], flush=True)


async def idle_check(lab, bank, folder, mode):
    app = lab.app
    health = await app.health()
    first = instance(app)
    if health["idle_seconds"] != 180 or not health["loaded"]:
        raise RuntimeError("expected the launcher's default idle interval")
    t = perf_counter()
    while perf_counter() - t < 198:
        info = await app.health()
        if not info["loaded"] and not app.children() and not app.children("llama-server.exe"):
            break
        await asyncio.sleep(1)
    else:
        raise TimeoutError("engines still resident")
    elapsed = round(perf_counter() - t, 2)
    rss = memory(app.server_pid)
    old_gone = all(not psutil.pid_exists(p) for p in first.values())
    await lab.start(mode)
    second = instance(app)
    session = {"mode": mode, "before": await lab.state()}
    name, inputs, base = bank
    dest = folder / "wake"
    dest.mkdir()
    raw = await question(lab, "latency", 0, inputs, base, dest)
    session.update(after=await lab.state(), server=await lab.stats())
    after = await app.health()
    await lab.stop()
    return {
        "bank": name,
        "before": first,
        "after": second,
        "session": session,
        "idle_elapsed_s": elapsed,
        "rss_unloaded_mib": rss,
        "old_pids_gone": old_gone,
        "wake_s": lab.ready_s,
        "warm_question_ms": raw["first_render_ms"],
        "completed": raw["complete"],
        "ok": bool(
            old_gone
            and 175 <= elapsed <= 195
            and raw["ok"]
            and after["instance_starts"] == health["instance_starts"] + 1
            and not (await lab.state())["live"]
        ),
    }


async def guard(task, folder: Path):
    while not task.done():
        if (folder / "STOP").exists():
            task.cancel("STOP")
            return
        await asyncio.sleep(0.25)


async def run(args):
    if not 40 <= args.seconds <= 10800:
        raise ValueError("duration out of range")
    banks = [(name, load_bank(name), folder_for(name)) for name in args.bank]
    for _, bank, _ in banks:
        if not all(f"Q{i + 1:02}" in bank for i in range(30)):
            raise ValueError("missing stimuli")
    modes = ["headset", "speaker"] if args.mode == "both" else [args.mode]
    tag = datetime.now().strftime("endurance-%Y%m%d-%H%M%S")
    folder = CHECKS / tag
    folder.mkdir()
    print(tag, flush=True)
    result = {
        "tag": tag,
        "physical": False,
        "synthetic": True,
        "muted": True,
        "plan": DIGEST,
        "seconds_per_mode": args.seconds,
        "idle_check": args.idle_check,
        "modes": modes,
        "inputs": args.bank,
        "started": datetime.now().astimezone().isoformat(),
        "provenance": provenance(),
        "runs": [],
    }
    save_json(folder / "plan.json", result)
    stop = asyncio.create_task(guard(asyncio.current_task(), folder))
    try:
        async with Harness(tag, phase=2, idle=180, probe=True) as app:
            with Watch(tag, app.pid) as watch:
                async with studio(app) as lab:
                    try:
                        async with asyncio.timeout(len(modes) * (args.seconds + 240) + 365):
                            for mode in modes:
                                await exercise(lab, mode, args.seconds, banks, result, folder, watch)
                            if args.idle_check:
                                result["idle"] = await idle_check(lab, banks[0], folder, modes[0])
                        result.update(local=lab.local(), errors=lab.js_errors, resources=watch.summary())
                        assert result["local"] and not lab.js_errors
                    except Exception:
                        save_json(
                            folder / "diagnostic.json",
                            {
                                "state": await lab.state(),
                                "events": (await lab.events(0))[-80:],
                                "errors": lab.js_errors,
                            },
                        )
                        raise
        result["finished"] = datetime.now().astimezone().isoformat()
        result["closed"] = True
        result["strict"] = bool(
            all(r["summary"]["strict"] for r in result["runs"])
            and (not args.idle_check or result["idle"]["ok"])
        )
        save_json(folder / "result.json", result)
        print("closed", result["strict"], result.get("idle"), flush=True)
    except BaseException as exc:
        save_json(folder / "aborted.json", {**result, "reason": type(exc).__name__})
        raise
    finally:
        stop.cancel()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=["headset", "speaker", "both"], default="headset")
    ap.add_argument("--seconds", type=int, default=910)
    ap.add_argument("--bank", action="append", required=True)
    ap.add_argument("--idle-check", action="store_true")
    asyncio.run(run(ap.parse_args()))
