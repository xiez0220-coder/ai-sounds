"""Measure the fixed speech corpus. Each run creates a new private evidence folder.
python -m tools.benchmark smoke|tune|regression
Follow with python -m tools.inspect_audio RUN and the separate blind review.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import math
import random
import re
import secrets
from datetime import datetime
from statistics import median
from time import perf_counter as now

import aiohttp
import psutil

from aisounds import upstream as up
from aisounds.engines import Engine
from aisounds.paths import CHECKS, RATE, TTS_MODEL, VOICE, VOICES, save_bytes, save_json, verify_roots
from aisounds.sound import metrics, pcm_from_wav, wav
from aisounds.text import VERSION, spoken
from tools.corpus import FROZEN, corpus
from tools.monitor import Watch

SMOKE = ["N01", "R01", "M01"]
COMPARE = SMOKE + ["N05", "R02", "R09", "M03", "M04", "D01", "D02", "D03", "D04"]


def ms(seconds):
    return round(seconds * 1000, 2)


def percentile(values, q):
    return sorted(values)[max(0, math.ceil(len(values) * q / 100) - 1)]


def playback(chunks, buffer_ms):
    """Replay arrival times with a continuously draining sample queue, no time warping."""
    received = 0
    play = until = None
    gaps = []
    for t, size in chunks:
        duration = size / (RATE * 2)
        received += duration
        if play is None:
            if received >= buffer_ms / 1000:
                play = t
                until = t + received
        else:
            if t > until + 0.0001:
                gaps.append(ms(t - until))
            until = max(t, until) + duration
    return {
        "prebuffer_ms": buffer_ms,
        "play_ms": ms(play if play is not None else chunks[-1][0]),
        "gaps": len(gaps),
        "gap_ms": round(sum(gaps), 2),
    }


async def run_clip(session, e, folder, key, text, seed=up.SEED, cfg=up.CFG, normal=True, round_id=0):
    pcm = bytearray()
    chunks = []
    rendering = spoken(text) if normal else text
    start = now()
    async with await up.request(session, e, rendering, seed, cfg, False) as r:
        if r.headers.get("X-Sample-Rate") != "24000" or r.headers.get("X-Sample-Format") != "s16le":
            raise RuntimeError("Unexpected engine audio format")
        async for data, _ in r.content.iter_chunks():
            if not data:
                continue
            chunks.append((now() - start, len(data)))
            pcm.extend(data)
            if len(pcm) > RATE * 2 * 90:
                raise ValueError("runaway generation")
    end = now()
    audio = wav(pcm)
    if pcm_from_wav(audio) != pcm:
        raise ValueError("bad WAV")
    m = metrics(pcm)
    name = f"{key}-r{round_id}-c{cfg}.wav"
    save_bytes(folder / name, audio)
    row = dict(
        key=key,
        round=round_id,
        cfg=cfg,
        seed=seed,
        text=text,
        rendered=rendering,
        file=name,
        sha256=hashlib.sha256(audio).hexdigest(),
        first_ms=ms(chunks[0][0]),
        request_ms=ms(end - start),
        rtf=round((end - start) / m["duration_s"], 4),
        chunks=[[ms(t), n] for t, n in chunks],
        **m,
        **playback(chunks, up.PREBUFFER_MS),
    )
    return row


async def probe_slot(session, e, baseline):
    refused = 0
    while now() - baseline < 10:
        t = now()
        try:
            r = await up.request(session, e, "好的。")
        except up.Busy:
            refused += 1
            await asyncio.sleep(0.022)
            continue
        async with r:
            first = await r.content.read(2)
            arrived = now()
            assert first
            await r.read()
        return {
            "previous_409": refused,
            "accepted_probe_sent_ms": ms(t - baseline),
            "new_audio_ms": ms(arrived - baseline),
        }
    raise TimeoutError("No slot after abort")


async def cancellation(session, e):
    long = corpus()["R08"][0] * 3
    r = await up.request(session, e, long)
    async with r:
        first = await r.content.read(3840)
        assert first
        t = now()
        r.close()
    http = await probe_slot(session, e, t)
    ws = await up.connect(session, e)
    try:
        start = now()
        for x in [long[:3], long[3:10]]:
            await ws.send_json({"type": "text", "text": x})
        await ws.send_json({"type": "flush"})
        for _ in range(40):
            m = await up.recv(ws)
            if isinstance(m, bytes):
                break
        if not isinstance(m, bytes):
            raise up.EngineError("WS did not stream")
        early = ms(now() - start)
        await ws.send_json({"type": "text", "text": long[10:]})
        t = now()
        resp, tail = await up.cancel(ws)
        ack = ms(now() - t)
        probe = await probe_slot(session, e, t)
        await ws.send_json({"type": "end", "text": "新的句子。"})
        data = bytearray()
        segments = []
        while True:
            m = await up.recv(ws)
            if isinstance(m, bytes):
                data.extend(m)
            elif m["type"] == "speaking":
                segments.append(m.get("text"))
            elif m["type"] == "done":
                break
        wsinfo = dict(
            first_before_end_ms=early,
            cancel_status=resp,
            ack_ms=ack,
            discarded_bytes=tail,
            new_segments=segments,
            **probe,
            **metrics(data),
        )
    finally:
        await ws.close()
    return {"http_disconnect": http, "ws": wsinfo}


def summarize(rows):
    if not rows:
        return {}
    return {
        "count": len(rows),
        "valid": sum(r["signal_ok"] for r in rows),
        "rtf_median": round(median(r["rtf"] for r in rows), 4),
        "rtf_p95": percentile([r["rtf"] for r in rows], 95),
        "first_p50_ms": median(r["first_ms"] for r in rows),
        "first_p95_ms": percentile([r["first_ms"] for r in rows], 95),
        "play_p95_ms": percentile([r["play_ms"] for r in rows], 95),
        "gaps": sum(r["gaps"] for r in rows),
        "max_gap_ms": max(r["gap_ms"] for r in rows),
        "min_trailing_ms": min((r["trailing_ms"] or 0) for r in rows),
        "min_free_mib": min((r["resources"]["min_free_mib"] or 0) for r in rows),
    }


def blind(folder, rows):
    shuffled = [r for r in rows if r["round"] == 1]
    if len(shuffled) != 30:
        raise ValueError("Incomplete first round")
    random.SystemRandom().shuffle(shuffled)
    mapping = {}
    for i, row in enumerate(shuffled, 1):
        code = f"Q{i:02d}"
        save_bytes(folder / "blind" / (code + ".wav"), (folder / row["file"]).read_bytes())
        mapping[code] = {k: row[k] for k in ("key", "sha256", "file")}
    save_json(folder / "reveal.json", mapping)


async def main(args):
    verify_roots()
    prompts = corpus()
    label = args.mode + "-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    folder = CHECKS / label
    folder.mkdir()
    print(label, flush=True)
    e = Engine(log_tag=label, idle_seconds=0.6)
    results = {
        "run": label,
        "local_time": datetime.now().astimezone().isoformat(),
        "corpus_sha256": FROZEN,
        "version": "Breeze-TTS-2.cpp v0.1.7",
        "model": TTS_MODEL.name,
        "voice_sha256": hashlib.sha256((VOICES / (VOICE + ".breeze")).read_bytes()).hexdigest(),
        "normalizer": VERSION if not args.raw else None,
        "prebuffer_ms": up.PREBUFFER_MS,
        "cold": [],
        "warm": [],
        "completed": False,
    }

    def snapshot():
        save_json(folder / "result.json", results)

    async with aiohttp.ClientSession(trust_env=False) as http:
        with Watch(label, lambda: e.pid) as mon:

            async def clip(k, cfg, cycle, cold=False):
                t = now()
                await e.start(http)
                row = await run_clip(http, e, folder, k, prompts[k][0], args.seed, cfg, not args.raw, cycle)
                row["resources"] = mon.summary(t, now())
                if cold:
                    row["startup_s"] = e.start_seconds
                    row["from_launch_ms"] = round(row["first_ms"] + e.start_seconds * 1000, 2)
                    results["cold"].append(row)
                else:
                    results["warm"].append(row)
                snapshot()
                print(
                    k, cycle, cfg, row["first_ms"], row["rtf"], row["duration_s"], row["gaps"], flush=True
                )

            try:
                cfgs = [1, 2] if args.mode == "tune" else [args.cfg]
                for cfg in cfgs:
                    e.slots = 2 if cfg != 1 else 1
                    cold_cycle = 3 if args.mode == "regression" else 1
                    for c in range(cold_cycle):
                        await clip("N01", cfg, -c - 1, True)
                        if c != cold_cycle - 1:
                            await e.stop()
                    keys = (
                        SMOKE if args.mode == "smoke" else COMPARE if args.mode == "tune" else list(prompts)
                    )
                    for i in range(1, 4 if args.mode == "regression" else 2):
                        for k in keys:
                            await clip(k, cfg, i)
                    if args.mode == "tune" and cfg == 1:
                        results["cancellation"] = await cancellation(http, e)
                        old = e.pid
                        e.last_use = now()
                        await asyncio.sleep(0.7)
                        released = await e.idle()
                        assert released and not psutil.pid_exists(old)
                        await e.start(http)
                        after = await run_clip(http, e, folder, "wake", prompts["N08"][0])
                        results["wake"] = {
                            "released": released,
                            "new_pid": e.pid != old,
                            "start_s": e.start_seconds,
                            "clip": after,
                        }
                        snapshot()
                    await e.stop()
                if args.mode == "regression":
                    blind(folder, results["warm"])
                results["completed"] = True
            except Exception as exc:
                results["failure"] = type(exc).__name__ + " " + str(exc)[:200]
                raise
            finally:
                await e.stop()
                results["resources"] = mon.summary()
                results["summary"] = {
                    str(c): summarize([r for r in results["warm"] if r["cfg"] == c]) for c in cfgs
                }
                log = e.log.read_text("utf8", errors="ignore") if e.log.exists() else ""
                results["oom_in_log"] = bool(
                    re.search(r"out of (?:device )?memory|\boom\b|failed to allocate", log, re.IGNORECASE)
                )
                results["gpu"] = [s[:220] for s in log.splitlines() if "NVIDIA" in s][:3]
                snapshot()
                print(results["summary"], results["resources"], results["gpu"], flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["smoke", "tune", "regression"])
    p.add_argument("--seed", type=int, default=up.SEED)
    p.add_argument("--cfg", type=int, choices=[1, 2], default=up.CFG)
    p.add_argument("--raw", action="store_true")
    asyncio.run(main(p.parse_args()))
