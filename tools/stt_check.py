"""Offline validation on speech prompts distinct from later conversation fixtures.
python -m tools.stt_check --regression RUN
Reports streaming and final recognition, CPU cost, and fixed VAD/EOT comparisons.
"""

from __future__ import annotations

import argparse
import itertools
import os
import re
from datetime import datetime
from statistics import median
from time import perf_counter as clock

import numpy as np
import psutil

from aisounds.paths import CHECKS, save_json
from aisounds.recognition import FinalRecognizer, PartialRecognizer
from aisounds.sound import at_16k, pcm_from_wav
from aisounds.turns import SR, EndDetector, Silero
from tools.corpus import corpus
from tools.inspect_audio import distance, tokens
from tools.monitor import Watch


def rate(a, b):
    x = tokens(a)
    return round(distance(x, tokens(b)) / max(1, len(x)), 4)


def spans(x):
    n = 320
    y = x[: len(x) // n * n].reshape(-1, n)
    power = np.sqrt(np.mean(y * y, axis=1))
    idx = np.flatnonzero(power > 0.004)
    gaps = [(int(i), int(j)) for i, j in itertools.pairwise(idx) if j - i >= 6]
    return power, idx, gaps


def trial(det, voice, x):
    """Position a 720 ms inserted hesitation within a real Mandarin utterance."""
    power, voiced, gaps = spans(x)
    candidates = [(i, j) for i, j in gaps if 0.22 * len(power) < i < 0.67 * len(power)]
    if candidates:
        cut = max(candidates, key=lambda item: item[1] - item[0])[0] + 1
    else:
        segment = power[len(power) // 3 : len(power) // 2]
        cut = int(segment.argmin()) + len(power) // 3 + 1
    results = []
    for label, end, pause in [("interior", cut, 0.72), ("final", int(voiced[-1]) + 1, 1.2)]:
        prefix = x[: end * 320]
        data = np.pad(prefix, (3200, round(SR * pause)))
        pcm = (np.clip(data * 32768, -32768, 32767).astype("<i2")).tobytes()
        voice.reset()
        obs = []
        for off in range(0, len(pcm), 640):
            if voice.feed(pcm[off : off + 640]) >= 0.5:
                obs.append(off // 640)
        t = clock()
        prob = det(pcm[: (len(prefix) + 3200 + 1600) * 2])
        spent = (clock() - t) * 1000
        tail = (len(pcm) // 640 - 1 - obs[-1]) * 20 if obs else 0
        result = {
            "label": label,
            "at_ms": len(prefix) / 16,
            "prob": round(prob, 5),
            "ms": round(spent, 3),
            "vad_silence_ms": tail,
            "detected": bool(obs),
        }
        results.append(result)
    return results


def compare(rows, threshold):
    trials = [t for r in rows for t in r.get("trials", [])]
    results = []
    for name, silence, cutoff in [
        ("VAD 240", 240, None),
        ("VAD 540", 540, None),
        ("VAD 850", 850, None),
        ("v1-mini low", 240, 0.20),
        ("v1-mini zh", 240, threshold),
        ("v1-mini strict", 240, 0.44),
        ("v1-mini high", 240, 0.58),
        ("v1-mini conservative", 240, 0.81),
    ]:
        cuts = slow = 0
        end = []
        for t in trials:
            wait = 850 if cutoff and t["prob"] < cutoff else silence
            if t["label"] == "interior":
                cuts += int(t["detected"] and t["vad_silence_ms"] >= wait)
            else:
                slow += int(wait >= 850)
                end.append(wait)
        results.append(
            {
                "method": name,
                "threshold": cutoff,
                "pauses": len(trials) // 2,
                "premature": cuts,
                "slow_ends": slow,
                "median_end_ms": median(end),
            }
        )
    return results


def main(args):
    if not re.fullmatch(r"regression-[0-9a-f-]+", args.regression):
        raise ValueError("Bad run ID")
    label = datetime.now().strftime("stt-%Y%m%d-%H%M%S")
    folder = CHECKS / label
    print(label, flush=True)
    rows = []
    with Watch(label, lambda: os.getpid()) as watch:
        start = clock()
        cpu0 = psutil.Process().cpu_times()
        online = PartialRecognizer()
        final = FinalRecognizer.for_dialogue() if args.dialogue else FinalRecognizer()
        voice = Silero()
        det = EndDetector()
        for key, (text, _) in corpus().items():
            pcm = pcm_from_wav((CHECKS / args.regression / (key + "-r1-c1.wav")).read_bytes())
            x = at_16k(pcm)
            t = clock()
            stream = online.stream()
            partials = []
            for i in range(0, len(x), 1600):
                v = online.feed(stream, x[i : i + 1600])
                if v and (not partials or partials[-1][1] != v):
                    partials.append([round(i / 16 + 100), v])
            last = online.feed(stream, np.zeros(8000, dtype="f"), True)
            stream_time = clock() - t
            t = clock()
            value = final(x)
            final_time = clock() - t
            row = {
                "key": key,
                "source": text,
                "partial": partials,
                "stream_end": last,
                "final": value,
                "stream_rtf": round(stream_time * SR / len(x), 4),
                "final_ms": round(final_time * 1e3, 3),
                "partial_phone_error": rate(text, last),
                "final_phone_error": rate(text, value),
            }
            if key.startswith("R"):
                row["trials"] = trial(det, voice, x)
            rows.append(row)
            save_json(folder / "progress.json", rows)
            if len(rows) % 5 == 0:
                print("reviewed", len(rows), flush=True)
        comparison = compare(rows, det.threshold)
        det.close()
        cpu1 = psutil.Process().cpu_times()
        elapsed = clock() - start
        cpu_seconds = (cpu1.user + cpu1.system) - (cpu0.user + cpu0.system)
        summary = {
            "partials": sum(bool(r["partial"]) for r in rows),
            "finals": sum(bool(r["final"]) for r in rows),
            "stream_rtf_median": median(r["stream_rtf"] for r in rows),
            "final_ms_median": median(r["final_ms"] for r in rows),
            "stream_phone_error_mean": round(sum(r["partial_phone_error"] for r in rows) / len(rows), 4),
            "final_phone_error_mean": round(sum(r["final_phone_error"] for r in rows) / len(rows), 4),
            "cpu_peak_cores": round(max(s.get("cpu_percent", 0) for s in watch.rows) / 100, 2),
            "mean_cores": round(cpu_seconds / elapsed, 3),
            "detector_median_ms": median(t["ms"] for r in rows for t in r.get("trials", [])),
            "resources": watch.summary(),
        }
        print(summary, comparison, flush=True)
        save_json(
            folder / "result.json",
            {
                "summary": summary,
                "comparison": comparison,
                "rows": rows,
                "regression": args.regression,
                "dialogue": args.dialogue,
                "context_ms": final.context_ms if final.focus else None,
            },
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--regression", required=True)
    parser.add_argument("--dialogue", action="store_true", help="use the current dialogue onset processing")
    main(parser.parse_args())
