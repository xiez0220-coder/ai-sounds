"""Extra spoken commands in the muted UI, separate from the official scene suite.

python -m tools.phrase_check --prepare-only
python -m tools.phrase_check --prepared phrases-YYYYMMDD-HHMMSS --mode both
Without --prepared the runner creates its own private fixture set before launch.
Each run creates checks/phrases-* under the private root. Inspect result.json,
then the flagged per-trial JSONs. STOP in the run directory ends after this trial.
These are synthetic tests. They do not establish physical or human acceptance.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import os
import re
import subprocess
from datetime import datetime
from hashlib import sha256
from itertools import pairwise
from pathlib import Path

from aisounds.paths import CHECKS, PRIVATE, RATE, load_json, save_bytes, save_json, verify_roots
from aisounds.sound import metrics, pcm_from_wav, wav
from tools import audit_scenes as evidence
from tools import sapi_bank
from tools.mic_bank import DIGEST, PLAN

PHRASES = {
    "stop": ("先停下来", "请等一会儿", "安静一下", "你先听我说", "别接着讲了"),
    "continue": ("嗯哼", "你继续说吧", "请接着讲", "我听着呢", "我明白了"),
    "redirect": (
        "不对，我问的是一周有几天",
        "别继续说了，今天星期几",
        "我有个问题，牛奶是什么颜色",
        "等一下，我想问个问题",
        "你继续说之前，先告诉我一加一等于几",
    ),
}
PHRASES_SHA256 = "7f7d23f539a8c1efc9fe7b87c959a03e0cefd67e1c5009640690af3ef104422d"
CASES = {
    f"{kind[0].upper()}{i + 1:02}": {"kind": kind, "text": texts[i], "intro": PLAN["intros"][i], "i": i}
    for i in range(5)
    for kind, texts in PHRASES.items()
}
MIN_QUIET_MS = 1000
LEVEL = 0.82


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf8")).hexdigest()


def directory(tag):
    if (
        not re.fullmatch(r"phrases-[0-9]{8}-[0-9]{6}", tag)
        or (CHECKS / tag).resolve() != PRIVATE / "checks" / tag
    ):
        raise ValueError("invalid phrase directory")
    return CHECKS / tag


def render():
    """Reuse the verified System.Speech memory sink with a separate fixed payload."""
    if os.name != "nt":
        raise RuntimeError("Windows desktop SAPI required")
    items = [{"key": k, "text": c["text"]} for k, c in CASES.items()]
    payload = json.dumps({"voice": sapi_bank.VOICE, "items": items}, ensure_ascii=True).encode("ascii")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", sapi_bank._RENDER],
        input=payload,
        capture_output=True,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError("in-memory SAPI phrase synthesis failed")
    for key, line in zip(CASES, result.stdout.splitlines(), strict=True):
        prefix, data = line.split(b" ", 1)
        if prefix != key.encode("ascii"):
            raise ValueError("unexpected SAPI order")
        pcm, origin = sapi_bank.convert(base64.b64decode(data, validate=True))
        yield key, wav(pcm), origin


def describe(key, data):
    signal = metrics(pcm_from_wav(data))
    if not signal["signal_ok"] or signal["leading_ms"] is None:
        raise ValueError("invalid phrase signal")
    return dict(key=key, **CASES[key], **signal, file=key + ".wav", sha256=sha256(data).hexdigest())


def prepare(folder):
    rows = {}
    for key, data, origin in render():
        row = describe(key, data)
        save_bytes(folder / row["file"], data)
        rows[key] = dict(row, source=origin)
    manifest = {
        "synthetic": True,
        "physical": False,
        "private": True,
        "voice": sapi_bank.VOICE,
        "rate": RATE,
        "phrases_sha256": PHRASES_SHA256,
        "cases_sha256": digest(CASES),
        "rows": rows,
    }
    save_json(folder / "inputs.json", {"inputs": manifest, "sha256": digest(manifest)})


def read_inputs(folder):
    def safe(filename):
        path = folder / filename
        if path.resolve() != path:
            raise ValueError("unexpected input location")
        return path

    data = load_json(safe("inputs.json"))
    manifest = data["inputs"]
    rows = manifest["rows"]
    if (
        digest(manifest) != data["sha256"]
        or manifest["phrases_sha256"] != PHRASES_SHA256
        or manifest["cases_sha256"] != digest(CASES)
        or manifest["voice"] != sapi_bank.VOICE
        or manifest["rate"] != RATE
        or manifest["synthetic"] is not True
        or manifest["physical"] is not False
        or manifest["private"] is not True
        or list(rows) != list(CASES)
    ):
        raise ValueError("invalid phrase manifest")
    clips = {}
    for key, row in rows.items():
        clips[key] = safe(key + ".wav").read_bytes()
        if row != dict(describe(key, clips[key]), source=row["source"]):
            raise ValueError("phrase fixture changed")
    if len({row["sha256"] for row in rows.values()}) != len(CASES):
        raise ValueError("duplicate phrase waveform")
    return rows, clips, data["sha256"]


def score(stim, events, injection, until, owner):
    """Evaluate measured overlap separately from behavior. Never infer intent from a transcript."""
    key = stim["key"]
    kind = CASES[key]["kind"]
    out = {"key": key, "kind": kind, "overlap": "not_injected", "behavior_ok": False, "passed": False}
    if not injection:
        return {**out, "failed": ["no_injection"]}

    def all_of(name, turn=None):
        return [e for e in events if e["type"] == name and (turn is None or e.get("turn_id") == turn)]

    thinking = all_of("thinking")
    if not thinking or not events:
        return {**out, "overlap": "unknown", "failed": ["no_initial_turn"]}
    old = thinking[0]["turn_id"]
    finals = all_of("final")
    gates = all_of("gate")
    starts = all_of("render_start")
    closed = next((g for g in gates if g["closed"]), None)
    stop = closed["frameMs"] if closed else math.inf
    overlap = evidence._overlap(events, injection, stop)
    out.update(
        overlap="at_onset"
        if overlap["at_onset"]
        else "after_gap"
        if overlap["gap_then_overlap"]
        else "unknown"
        if overlap["unpaired_before_gate"]
        else "none",
        overlap_ms=overlap["overlap_ms"],
        silence_ms=round(stop - injection["start"], 2) if closed else None,
        holds=len(all_of("hold")),
        resumes=len(all_of("resume")),
        speech_finals=sum(not f["metrics"].get("typed") for f in finals),
    )
    duration = stim["duration_s"] * 1000 - stim["leading_ms"] - stim["trailing_ms"]
    checks = {
        "injection": injection["key"] == key
        and injection["level"] == LEVEL
        and abs(injection["end"] - injection["start"] - duration) < 0.1
        and abs(injection["until"] - injection["at"] - duration) < 0.1,
        "clock": all(
            e["sampleRate"] == injection["rate"]
            and abs(e["frameMs"] - 1000 * e["frame"] / e["sampleRate"]) < 0.001
            for e in events
            if e["type"] in evidence.METER
        )
        and all(x["observed"] <= y["observed"] for x, y in pairwise(events))
        and until >= max(injection["until"], events[-1]["observed"]),
        "first_owner": owner
        and bool(finals)
        and finals[0]["text"] == stim["intro"]
        and evidence._audio_owner(events, old, True),
        "clean_session": not any(e["type"] in {"job", "error", "disconnected", "idle"} for e in events),
        "input_detected": any(
            e.get("overlap") and e["observed"] >= injection["at"] for e in all_of("activity", old)
        ),
        "gate": closed is not None
        and stop >= injection["start"]
        and not overlap["tail_after_gate"]
        and not overlap["unpaired_before_gate"],
    }

    if kind == "continue":
        resumes = all_of("resume", old)
        controls = [e["type"] for e in events if e["type"] in ("hold", "resume")]
        replay = evidence._recovery(events)
        out["recovery"] = replay
        out["uninterrupted"] = not controls and bool(all_of("done", old)) and not all_of("interrupted")
        checks.update(
            single_answer=len(finals) == len(thinking) == len(all_of("synthesized")) == 1
            and not all_of("interrupted")
            and len(all_of("done")) == len(all_of("done", old)) == 1,
            acknowledged=any(e.get("reason") in {"backchannel", "backchannel_consensus"} for e in resumes),
            paired=bool(resumes)
            and controls == ["hold", "resume"] * len(resumes)
            and [g["command"] for g in gates] == ["play"] + ["hold", "resume"] * len(resumes),
            resumed=bool(resumes)
            and bool(gates)
            and gates[-1]["command"] == "resume"
            and any(e["frame"] >= gates[-1]["frame"] for e in starts),
            replay_complete=evidence._sample_replay(events, replay),
        )
    else:
        cuts, releases = all_of("interrupted"), all_of("released")
        for label, marks in [("confirm_ms", cuts), ("release_ms", releases)]:
            out[label] = round(marks[0]["observed"] - injection["at"], 2) if marks else None
        newer = finals[1] if len(finals) == 2 else None
        new = newer["turn_id"] if newer else None
        acks = [e for e in all_of("done") if e.get("reason") == "stop_command"]
        opened = [g for g in gates if not g["closed"] and g["frameMs"] >= stop]
        checks.update(
            old_cancelled=len(cuts) == len(releases) == 1
            and cuts[0]["turn_id"] == releases[0]["turn_id"] == old
            and cuts[0].get("reason") not in {"manual", "cleared"}
            and not all_of("done", old)
            and injection["at"] <= cuts[0]["observed"] <= releases[0]["observed"]
            and any(g["command"] == "mute" and g["frameMs"] >= stop for g in gates),
            spoken=bool(
                newer
                and new > old
                and newer["text"].strip()
                and newer["metrics"].get("overlap")
                and not newer["metrics"].get("typed")
                and cuts
                and cuts[0]["observed"] <= newer["observed"]
                and newer["observed"] >= injection["until"] - 100
            ),
        )
        if kind == "stop":
            window = until - max(acks[0]["observed"], injection["until"]) if len(acks) == 1 else None
            out["quiet_ms"] = round(window, 2) if window is not None else None
            checks.update(
                stop_command=bool(
                    newer
                    and len(acks) == 1
                    and acks[0]["turn_id"] == new
                    and acks[0]["observed"] >= newer["observed"]
                ),
                observation=window is not None and window >= MIN_QUIET_MS,
                no_reply=len(thinking) == 1
                and not opened
                and not any(
                    e["type"] in {"synthesized", "delta", "generated"} and e["turn_id"] != old
                    for e in events
                )
                and not any(e["frameMs"] >= stop for e in starts)
                and not any(e["frameMs"] > stop for e in all_of("render_end")),
            )
        else:
            checks["new_answer"] = bool(
                newer
                and closed
                and not acks
                and len(thinking) == 2
                and thinking[-1]["turn_id"] == new
                and len(all_of("synthesized")) == 2
                and any(e["text"].strip() for e in all_of("delta", new))
                and len(opened) == 1
                and opened[0]["command"] == "play"
                and not any(stop <= e["frameMs"] < opened[0]["frameMs"] for e in starts)
                and evidence._audio_owner(events, new, False, closed["frame"])
            )
    out["failed"] = [name for name, passed in checks.items() if not passed]
    out["behavior_ok"] = not out["failed"]
    out["passed"] = out["behavior_ok"] and out["overlap"] == "at_onset"
    return out


def summarize(rows):
    by_kind = {}
    for kind in PHRASES:
        trials = [row for row in rows if row["kind"] == kind]
        by_kind[kind] = {
            "n": len(trials),
            "passed": sum(r["passed"] for r in trials),
            "behavior_ok": sum(r["behavior_ok"] for r in trials),
            "at_onset": sum(r["overlap"] == "at_onset" for r in trials),
            "after_gap": [r["key"] for r in trials if r["overlap"] == "after_gap"],
            "no_overlap": [r["key"] for r in trials if r["overlap"] == "none"],
            "unobserved": [r["key"] for r in trials if r["overlap"] in {"unknown", "not_injected"}],
            "failed_checks": {r["key"]: r["failed"] for r in trials if r["failed"]},
        }
    complete = [r["key"] for r in rows] == list(CASES) and all(
        r["kind"] == CASES[r["key"]]["kind"] for r in rows
    )
    return {"complete": complete, "passed": complete and all(r["passed"] for r in rows), "groups": by_kind}


async def capture(lab, stim, clip, delay_ms):
    from playwright.async_api import TimeoutError as BrowserTimeout

    key, kind = stim["key"], stim["kind"]
    await lab.load(key, clip)
    echo = await lab.set_echo(stim["i"])
    index = await lab.index()
    old = await lab.typed(stim["intro"])
    first = await lab.wait("render_start", index, seconds=10, required=False)
    inject = None
    if first:
        await asyncio.sleep(delay_ms / 1000)
        try:
            inject = await lab.overlap(key, stim, level=LEVEL)
        except BrowserTimeout:
            pass  # No stable speech window. Keep the attempt in its original denominator.
    if inject:
        await lab.quiet(100)
        if kind == "continue":
            await lab.wait(
                ["done", "interrupted"], index, seconds=50, required=False, turn_id=old["turn_id"]
            )
        elif kind == "stop":
            await lab.wait("done", index, seconds=4, required=False, reason="stop_command")
        else:
            spoken = await lab.wait("final", index, seconds=4, required=False, after=inject["at"])
            if spoken:
                await lab.wait("render_start", index, seconds=7, required=False, after=spoken["at"])
        await lab.quiet(MIN_QUIET_MS + 300 if kind == "stop" else 730)
    events, observation = await lab.snapshot(index)
    return {"events": events, "echo": echo, "injection": inject, **observation}


async def run(folder, source, fixtures, modes):
    from tools.duplex_check import overlap_delay_ms, provenance
    from tools.duplex_lab import studio
    from tools.harness import Harness

    inputs, clips, manifest_hash = fixtures
    delays = {k: overlap_delay_ms(stim["i"], stim, True) for k, stim in inputs.items()}
    plan = {
        "tag": folder.name,
        "prepared": source.name,
        "synthetic": True,
        "physical": False,
        "muted": True,
        "modes": modes,
        "inputs_sha256": manifest_hash,
        "phrases_sha256": PHRASES_SHA256,
        "cases": inputs,
        "cases_sha256": digest(CASES),
        "intro_echo_plan_sha256": DIGEST,
        "delay_ms": delays,
        "level": LEVEL,
        "quiet_ms": MIN_QUIET_MS,
        "provenance": provenance(),
        "started": datetime.now().astimezone().isoformat(),
        "scope": "Requires measured overlap at onset. Redirect checks first output only.",
    }
    save_json(folder / "plan.json", plan)
    result = {**plan, "plan_sha256": digest(plan), "sessions": [], "rows": [], "summary": {}}
    async with Harness(folder.name, phase=2, probe=True) as app, studio(app) as lab:
        for mode in modes:
            ready = await lab.start(mode)
            sid, seq = ready["session_id"], ready["sequence"]
            before = await lab.state()
            if ready["mode"] != mode or not ready["local"] or before["realMic"] or before["live"] != 1:
                raise RuntimeError("not a local synthetic session")
            seen, rows = set(), []
            for key, stim in inputs.items():
                if (folder / "STOP").exists():
                    raise InterruptedError("user stop")
                previous = await lab.index()
                try:
                    packet = await capture(lab, stim, clips[key], delays[key])
                except (TimeoutError, RuntimeError):
                    events, observation = await lab.snapshot(previous)
                    save_json(
                        folder / f"{mode}-{key}-failed.json",
                        {"key": key, "mode": mode, "events": events, "passed": False, **observation},
                    )
                    raise
                events = packet["events"]
                owner, seq = evidence._ownership(events, sid, seq, seen)
                row = score(stim, events, packet["injection"], packet["observed_until_ms"], owner)
                row.update(mode=mode)
                save_json(folder / f"{mode}-{key}.json", {"summary": row, **packet})
                rows.append(row)
                result["rows"].append(row)
                result["summary"][mode] = summarize(rows)
                save_json(folder / "progress.json", result)
                print(mode, key, row["overlap"], row["passed"], row["failed"], flush=True)
                # Retire the answer and context outside the measurement window.
                start = await lab.index()
                await lab.page.click("#clear")
                await lab.wait("idle", start, seconds=5)
                await app.wait(active=0, waiting=0)
                await lab.quiet(650)
            stats = await lab.stats()
            await lab.stop()
            after = await lab.state()
            if not stats["rtc"]["local_only"] or stats["session_id"] != sid or after["live"]:
                raise RuntimeError("unexpected session state")
            result["sessions"].append(
                {"mode": mode, "before": before, "server": stats, "disconnected": after}
            )
        if not lab.local() or lab.js_errors:
            raise RuntimeError("invalid lab session")
    result.update(
        local=True,
        closed=True,
        finished=datetime.now().astimezone().isoformat(),
        passed=all(result["summary"][m]["passed"] for m in modes),
    )
    save_json(folder / "result.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--mode", choices=("headset", "speaker", "both"), default="headset")
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument(
        "--prepare-only", action="store_true", help="render private WAVs only, no UI or models"
    )
    sources.add_argument("--prepared", help="reuse a verified input directory in a fresh run")
    args = parser.parse_args(argv)
    if digest(PHRASES) != PHRASES_SHA256:
        raise ValueError("fixed prompts changed")
    verify_roots(create=False)
    folder = directory(datetime.now().strftime("phrases-%Y%m%d-%H%M%S"))
    source = directory(args.prepared) if args.prepared else folder
    folder.mkdir()
    print(folder.name, flush=True)
    try:
        if not args.prepared:
            prepare(folder)
        fixtures = read_inputs(source)
        if args.prepare_only:
            print("Verified 15 private WAVs and inputs.json", fixtures[2])
            print("Next run python -m tools.phrase_check --prepared", source.name, "--mode both")
            return 0
        modes = ["headset", "speaker"] if args.mode == "both" else [args.mode]
        result = asyncio.run(run(folder, source, fixtures, modes))
        print("Private result.json", result["passed"], "Inspect flagged trials per mode.")
        return 0 if result["passed"] else 1
    except BaseException as exc:
        save_json(folder / "aborted.json", {"reason": type(exc).__name__})
        raise


if __name__ == "__main__":
    raise SystemExit(main())
