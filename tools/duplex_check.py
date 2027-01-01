"""Silent, full-chain trials through the product UI.
python -m tools.duplex_check smoke|latency|scenes --bank bank-YYYYMMDD-HHMMSS
The output is private. STOP file in the run directory stops after the current case.
Only synthetic audio is injected. The browser renders the real return transport.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from collections import Counter
from datetime import datetime
from hashlib import sha256
from statistics import median
from time import perf_counter

from aisounds.paths import CHECKS, REPO, save_json
from tools.benchmark import percentile
from tools.duplex_lab import choose, studio, text_of
from tools.duplex_lab import milliseconds as ms
from tools.harness import Harness
from tools.mic_bank import DIGEST, PLAN, folder_for, key, load_bank
from tools.monitor import Watch
from tools.stt_check import rate


def percentiles(items):
    x = [a for a in items if a is not None]
    if not x:
        return {"n": 0}
    return {"n": len(x), "p50": ms(median(x)), "p95": ms(percentile(x, 95)), "maximum": ms(max(x))}


def provenance():
    filenames = [
        f
        for group in ("aisounds", "tools", "web")
        for f in sorted((REPO / group).glob("*"))
        if f.suffix in {".py", ".js", ".css", ".html"}
    ]
    return {f.relative_to(REPO).as_posix(): sha256(f.read_bytes()).hexdigest() for f in filenames}


def first_render(events, after=0):
    return next((e for e in events if e["type"] == "render_start" and e["at"] >= after), None)


def recovery(events):
    expected = [
        e.get("savedSamples", 0)
        for e in events
        if e["type"] == "gate" and e.get("command") == "resume" and e.get("savedSamples")
    ]
    replayed = [e["samples"] for e in events if e["type"] == "replayed"]
    overflows = sum(e["type"] == "replay_overflow" for e in events)
    return {
        "buffered_samples": sum(expected),
        "replayed_samples": sum(replayed),
        "overflows": overflows,
        "complete": not overflows and expected == replayed,
    }


def exact_set(rows, prefix, n):
    return sorted(row["key"] for row in rows) == [f"{prefix}{i + 1:02}" for i in range(n)]


async def question(lab, case, i, bank, folder, dest):
    k = key(case, i)
    stim = bank[k]
    await lab.load(k, (folder / stim["file"]).read_bytes())
    params = await lab.set_echo(i)
    index = await lab.index()
    inject = await lab.play(k, stim)
    duration = stim["duration_s"]
    final = await lab.wait("final", index, seconds=duration + 4, required=False)
    first = None
    done = None
    if final:
        first = await lab.wait("render_start", index, seconds=7, required=False)
        if first:
            if case == "latency":
                done = await lab.wait(
                    ["done", "interrupted"], index, seconds=55, required=False, turn_id=final["turn_id"]
                )
            else:
                await lab.quiet(650)
    events, observation = await lab.snapshot(index)
    finals = [v for v in events if v["type"] == "final"]
    heard = "".join(f["text"] for f in finals)
    marks = (
        done.get("metrics", {})
        if done
        else (choose(events, "generated") or choose(events, "synthesized") or {}).get("metrics", {})
    )
    answer = text_of(events, final["turn_id"]) if final else ""
    latency = (first["frameMs"] - inject["end"]) if first else None
    wall = (first["at"] - inject["until"]) if first else None
    interrupted = choose(events, "interrupted")
    premature = bool(len(finals) > 1 or (final and final["at"] < inject["until"] - 100))
    complete = bool(done and done["type"] == "done") if case == "latency" else True
    ok = bool(
        len(finals) == 1
        and heard
        and first
        and latency > 0
        and complete
        and not premature
        and answer
        and not interrupted
        and not choose(events, "error")
        and not choose(events, "job")
    )
    entry = {
        "mode": lab.mode,
        "case": case,
        "key": k,
        "expected": stim["text"],
        "recognized": heard,
        "partials": sum(1 for e in events if e["type"] == "partial"),
        "phone_error": rate(stim["text"], heard) if heard else 1,
        "assistant": answer,
        "injection": inject,
        "echo": params,
        "final_metrics": final["metrics"] if final else {},
        "client_endpoint_ms": ms(final["at"] - inject["until"]) if final else None,
        "generated": marks,
        "first_render_ms": ms(latency),
        "wall_first_ms": ms(wall),
        "premature": premature,
        "complete": complete,
        "interrupt": bool(interrupted),
        "streamed_before_final": bool(marks.get("tts_text", 1e8) < marks.get("llm_end", 0)),
        "speech_before_final": bool(marks.get("tts_first", 1e8) < marks.get("llm_end", 0)),
        "no_jobs": not choose(events, "job"),
        "ok": ok,
        **observation,
    }
    if case == "pause":
        entry.update(pause_ms=stim["gap_ms"], recognized_once=len(finals) == 1)
    save_json(dest / (lab.mode + "-" + k + ".json"), {"summary": entry, "events": events})
    if i == 0 and case == "latency":
        await lab.page.screenshot(path=dest / (lab.mode + "-answer.png"), full_page=True)
    if not complete or not ok or case == "pause":
        await lab.quiet(180)
        await lab.interrupt()
    await lab.quiet(500 if lab.mode == "speaker" else 220)
    return entry


def overlap_delay_ms(i, stim, align, *, early=False):
    # Lab.overlap schedules the entire WAV 12 ms in the future. Compensate
    # for that and its measured quiet lead, without modifying any samples.
    # The second schedule probes early double talk. Preserve the original
    # wait for echo-only trials. Never reschedule by the outcome of a trial.
    phase = 260 + 20 * (i % 7) if early and stim else 280 + 75 * (i % 7)
    if (align or early) and stim:
        return max(0, phase - stim["leading_ms"] - 12)
    return phase


async def overlap(lab, case, i, bank, folder, dest, *, align=False, early=False):
    k = key(case, i) if case != "echo" else f"E{i + 1:02}"
    stim = bank[k] if case != "echo" else None
    if stim:
        await lab.load(k, (folder / stim["file"]).read_bytes())
    params = await lab.set_echo(i)
    index = await lab.index()
    intro = PLAN["intros"][i % len(PLAN["intros"])]
    thinking = await lab.typed(intro)
    turn = thinking["turn_id"]
    first = await lab.wait("render_start", index, seconds=10)
    # Vary interruption phase independently of recognizer timing.
    delay_ms = overlap_delay_ms(i, stim, align, early=early)
    await asyncio.sleep(delay_ms / 1000)
    inject = None
    if stim:
        inject = await lab.overlap(k, stim, level=[0.75, 0.92, 0.62, 0.83][i % 4])
        await lab.quiet(1750 if case == "interrupt" else 1320)
    if case in ("feedback", "echo"):
        await lab.wait(["done", "interrupted"], index, seconds=50, required=False, turn_id=turn)
        await lab.quiet(620)
    events, observation = await lab.snapshot(index)
    interrupted = choose(events, "interrupted", turn_id=turn)
    done = choose(events, "done", turn_id=turn)
    holds = [e for e in events if e["type"] == "hold" and e["turn_id"] == turn]
    resumes = [e for e in events if e["type"] == "resume" and e["turn_id"] == turn]
    release = choose(events, "released", turn_id=turn)
    gate = next((e for e in events if e["type"] == "gate" and e["closed"] and e["at"] >= first["at"]), None)
    reopens = [
        e for e in events if e["type"] == "gate" and not e["closed"] and gate and e["at"] > gate["at"]
    ]
    finals = [e for e in events if e["type"] == "final" and e["turn_id"] != turn]
    heard = "".join(f["text"] for f in finals) or "".join(e.get("text", "") for e in resumes)
    response = text_of(events, turn)
    release_marks = (release or {}).get("metrics", {})
    cancellation = next((x for x in ("cancel_cancelled", "cancel_done") if x in release_marks), None)
    starts = [e["frameMs"] for e in events if e["type"] == "render_start"]
    stop_at = gate["frameMs"] if gate else None
    last = max(
        (
            e["frameMs"]
            for e in events
            if e["type"] == "render_end" and (stop_at is None or e["frameMs"] <= stop_at + 1)
        ),
        default=None,
    )
    next_at = reopens[0]["frameMs"] if reopens else float("inf")
    late = sum(1 for a in starts if stop_at and stop_at + 1 < a < next_at - 1)
    evidence = {
        "mode": lab.mode,
        "case": case,
        "key": k,
        "echo": params,
        "intro": intro,
        "requested_delay_ms": delay_ms,
        "assistant": response,
        "expected": stim["text"] if stim else "",
        "recognized": heard,
        "injection": inject,
        "rendered": True,
        "done": bool(done),
        "holds": len(holds),
        "resumes": len(resumes),
        "old_turn": turn,
        "max_hold_ms": max((e.get("held_ms", 0) for e in resumes), default=0),
        "holds_for": [e.get("reason") for e in resumes],
        "hard_stop": bool(interrupted),
        "reason": (interrupted or {}).get("reason"),
        "websocket_result": cancellation,
        "release_marks": release_marks,
        "late_blocks": late,
        "new_turns": len(finals),
        "played_again": bool(first_render(events, resumes[-1]["at"])) if resumes else False,
        "recovery": recovery(events),
        "expected_quiet": case == "interrupt" and (i < 10 or i in (13, 18, 19)),
        "quiet_after_stop": bool(
            any(e["type"] == "done" and e.get("reason") == "stop_command" for e in events)
            and not any(e["type"] == "thinking" and e["turn_id"] > turn for e in events)
        ),
    }
    if inject:
        start = inject["start"]
        silent = ms(stop_at - start) if stop_at is not None else None

        # Last non-quiet sample and the effective hard gate are distinct measurements.
        # Browser control events use monotonic performance.now; the render data uses AudioContext frames.
        def offset(e):
            return ms(e["observed"] - inject["at"]) if e else None

        evidence.update(
            start_frame_ms=ms(start),
            detected_ms=offset(holds[0]) if holds else None,
            confirm_ms=offset(interrupted),
            silence_ms=silent,
            render_tail_ms=ms(last - start) if last is not None else None,
            release_ms=offset(release),
            release_lag_ms=(release or {}).get("release_ms"),
            genuine_overlap=bool(last is not None and last >= start - 50 and first["frameMs"] <= start),
        )
    if case == "interrupt":
        evidence["missed"] = not bool(
            interrupted and release and gate and silent >= 0 and not late and not reopens
        )
        # A new answer can legitimately reopen the output. It must belong to a later turn.
        if reopens and finals and interrupted and release and gate and silent >= 0 and not late:
            evidence["missed"] = not any(
                e["type"] == "synthesized" and e["turn_id"] > turn and e["at"] < reopens[0]["observed"] + 8
                for e in events
            )
        evidence["ok"] = not evidence["missed"]
    elif case == "feedback":
        evidence["false_stop"] = bool(
            interrupted
            or not done
            or finals
            or (holds and (len(resumes) != len(holds) or not evidence["played_again"]))
        )
        evidence["ok"] = not evidence["false_stop"]
    else:
        evidence["echo_trigger"] = bool(interrupted or finals or not done or holds)
        evidence["ok"] = not evidence["echo_trigger"]
    evidence.update(observation)
    save_json(dest / (lab.mode + "-" + k + ".json"), {"summary": evidence, "events": events})
    if not done or finals:
        await lab.interrupt()
    await lab.quiet(640 if lab.mode == "speaker" else 340)
    return evidence


def summarize(rows):
    out = {}
    lim = PLAN["limits"]
    for mode in sorted({r["mode"] for r in rows}):
        cases = [r for r in rows if r["mode"] == mode]
        questions = [r for r in cases if r["case"] == "latency"]
        interruptions = [r for r in cases if r["case"] == "interrupt"]
        feedback = [r for r in cases if r["case"] == "feedback"]
        pauses = [r for r in cases if r["case"] == "pause"]
        echoes = [r for r in cases if r["case"] == "echo"]
        delay = percentiles([r["first_render_ms"] for r in questions])
        silent = percentiles([r["silence_ms"] for r in interruptions])
        missed = sum(r["missed"] for r in interruptions)
        false = sum(r["false_stop"] for r in feedback)
        early = sum(r["premature"] for r in pauses)
        triggered = sum(r["echo_trigger"] for r in echoes)
        quiet = [r for r in interruptions if r.get("expected_quiet")]
        wrong = [r["key"] for r in quiet if not r.get("quiet_after_stop")]
        rescues = [r["recovery"] for r in feedback if "recovery" in r]
        failed = [r["key"] for r in cases if not r["ok"]]
        out[mode] = {
            "counts": dict(Counter(r["case"] for r in cases)),
            "failed": failed,
            "delay": delay,
            "components": {
                k: percentiles([r["generated"].get(k) for r in questions])
                for k in (
                    "accepted",
                    "llm_first",
                    "llm_end",
                    "tts_text",
                    "first_clause",
                    "tts_first",
                    "rtp_first",
                    "playout_end",
                )
            },
            "early_text": sum(r["streamed_before_final"] for r in questions),
            "early_audio": sum(r["speech_before_final"] for r in questions),
            "mean_phone_error": round(sum(r["phone_error"] for r in questions) / max(1, len(questions)), 4),
            "misses": missed,
            "stop_commands": len(quiet),
            "unwanted_follow_up": wrong,
            "feedback_recovery": {
                "tracked": len(rescues),
                "incomplete": sum(not x["complete"] for x in rescues),
                "saved": sum(x["buffered_samples"] for x in rescues),
                "replayed": sum(x["replayed_samples"] for x in rescues),
                "overflows": sum(x["overflows"] for x in rescues),
            },
            "silence": silent,
            "confirm": percentiles([r["confirm_ms"] for r in interruptions]),
            "release": percentiles([r["release_ms"] for r in interruptions]),
            "release_lag": percentiles([r["release_lag_ms"] for r in interruptions]),
            "released": sum(r["release_ms"] is not None for r in interruptions),
            "ws_cancel_acks": sum(r["websocket_result"] == "cancel_cancelled" for r in interruptions),
            "genuine_overlap": sum(r["genuine_overlap"] for r in interruptions),
            "late_blocks": sum(r["late_blocks"] for r in interruptions),
            "false_stops": false,
            "held_feedback": sum(r["holds"] > 0 for r in feedback),
            "max_feedback_hold_ms": max((r["max_hold_ms"] for r in feedback), default=0),
            "resumed": sum(r["played_again"] for r in feedback),
            "premature": early,
            "echo_triggers": triggered,
            "latency_passed": bool(
                exact_set(questions, "Q", 30)
                and delay["n"] == 30
                and all(r["ok"] for r in questions)
                and delay["p50"] <= lim["latency_p50_ms"]
                and delay["p95"] <= lim["latency_p95_ms"]
            ),
            "scenes_passed": bool(
                exact_set(interruptions, "I", 20)
                and exact_set(feedback, "B", 20)
                and exact_set(pauses, "P", 10)
                and exact_set(echoes, "E", 10)
                and silent["n"] >= 19
                and silent["p95"] <= lim["interrupt_p95_ms"]
                and missed <= lim["misses"]
                and sum(r["genuine_overlap"] for r in interruptions) >= 10
                and false <= lim["false_stops"]
                and early <= lim["premature"]
                and triggered <= lim["echo"]
                and all(r["ok"] or r["premature"] for r in pauses)
                and not any(r["late_blocks"] for r in interruptions)
            ),
        }
    return out


def case_list(args):
    if args.suite == "smoke":
        return [("latency", 0), ("interrupt", 0), ("feedback", 3), ("pause", 0), ("echo", 0)]
    if args.suite == "latency":
        return [("latency", i) for i in range(30)]
    if args.suite == "subset":
        out = []
        for k in args.cases.split(","):
            if not re.fullmatch(r"[QIBPE][0-9]{2}", k):
                raise ValueError("bad case")
            typ = {"Q": "latency", "I": "interrupt", "B": "feedback", "P": "pause", "E": "echo"}[k[0]]
            i = int(k[1:]) - 1
            if not 0 <= i < (10 if typ == "echo" else len(PLAN[typ])):
                raise ValueError("unknown case")
            out.append((typ, i))
        return out
    return [
        (k, i)
        for i in range(20)
        for k in ("interrupt", "feedback", "pause", "echo")
        if i < 10 or k in ("interrupt", "feedback")
    ]


async def run(args):
    bank = load_bank(args.bank)
    folder = folder_for(args.bank)
    tag = datetime.now().strftime(args.suite + "-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    dest = CHECKS / tag
    dest.mkdir()
    modes = ["headset", "speaker"] if args.mode == "both" else [args.mode]
    cases = case_list(args)
    meta = {
        "physical": False,
        "synthetic": True,
        "muted": True,
        "tag": tag,
        "suite": args.suite,
        "bank": args.bank,
        "plan": DIGEST,
        "modes": modes,
        "cases": cases,
        "align_onset": args.align_onset or args.early_overlap,
        "early_overlap": args.early_overlap,
        "provenance": provenance(),
        "started": datetime.now().astimezone().isoformat(),
    }
    save_json(dest / "plan.json", meta)
    results = []
    sessions = []
    started = perf_counter()
    async with Harness(tag, phase=2, probe=True) as h:
        with Watch(tag, h.pid) as resources:
            async with studio(h) as lab:
                try:
                    for mode in modes:
                        await lab.start(mode)
                        print(mode, "ready", lab.ready_s, flush=True)
                        session = {"mode": mode, "ready_s": lab.ready_s, "before": await lab.state()}
                        sessions.append(session)
                        for case, i in cases:
                            if (dest / "STOP").exists():
                                raise InterruptedError("user stop")
                            pos = await lab.index()
                            try:
                                if case in ("latency", "pause"):
                                    row = await question(lab, case, i, bank, folder, dest)
                                else:
                                    row = await overlap(
                                        lab,
                                        case,
                                        i,
                                        bank,
                                        folder,
                                        dest,
                                        align=meta["align_onset"],
                                        early=meta["early_overlap"],
                                    )
                            except Exception:
                                save_json(
                                    dest / "error.json",
                                    {
                                        "case": case,
                                        "index": i,
                                        "events": await lab.events(pos),
                                        "state": await lab.state(),
                                        "errors": lab.js_errors,
                                    },
                                )
                                raise
                            results.append(row)
                            elapsed = round(perf_counter() - started, 2)
                            progress = {
                                "elapsed": elapsed,
                                "summary": summarize(results),
                                "rows": results,
                                "sessions": sessions,
                                "resources": resources.summary(),
                            }
                            save_json(dest / "progress.json", progress)
                            print(
                                len(results),
                                mode,
                                row["key"],
                                row["ok"],
                                row.get("first_render_ms"),
                                row.get("silence_ms"),
                                row.get("recognized"),
                                elapsed,
                                flush=True,
                            )
                        await lab.quiet(480)
                        session.update(after=await lab.state(), server=await lab.stats())
                        await lab.stop()
                        session["disconnected"] = await lab.state()
                except Exception:
                    await lab.page.screenshot(path=dest / "failure.png", full_page=True)
                    save_json(
                        dest / "diagnostic.json",
                        {
                            "errors": lab.js_errors,
                            "local": lab.local(),
                            "state": await lab.state(),
                            "recent": (await lab.events(0))[-60:],
                        },
                    )
                    raise
                meta.update(
                    local=lab.local(),
                    errors=lab.js_errors,
                    resources=resources.summary(),
                    sessions=sessions,
                    rows=results,
                    elapsed=round(perf_counter() - started, 2),
                    summary=summarize(results),
                )
                assert meta["local"] and not lab.js_errors
    meta.update(finished=datetime.now().astimezone().isoformat())
    save_json(dest / "result.json", meta)
    print(meta["summary"], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("suite", choices=["smoke", "latency", "scenes", "subset"])
    ap.add_argument("--mode", choices=["headset", "speaker", "both"], default="headset")
    ap.add_argument("--bank", required=True)
    ap.add_argument("--cases", default="")
    ap.add_argument(
        "--align-onset", action="store_true", help="offset only the injection wait by WAV lead time"
    )
    ap.add_argument(
        "--early-overlap",
        action="store_true",
        help="target 260–380 ms from first audio, implies --align-onset",
    )
    asyncio.run(run(ap.parse_args()))
