"""Paired, offline onset check on two frozen synthetic input banks.

Run python -B -m tools.onset_check for the original 100 ms comparison, or
python -B -m tools.onset_check --context-ms 740 --holdout --primary-only
for the fixed 740 ms confirmation. Inspect checks/onset-*/primary.json and
result.json under the private root. Check regressions separately per voice.
"""

from __future__ import annotations

import argparse
import math
from datetime import datetime
from hashlib import sha256
from statistics import mean, median
from time import perf_counter

import numpy as np

from aisounds.paths import CHECKS, REPO, SENSE, load_json, save_json, verify_roots
from aisounds.recognition import FinalRecognizer, focus_onset
from aisounds.sound import at_16k, metrics, pcm_from_wav
from aisounds.turns import compact
from tools.inspect_audio import distance, tokens

BANKS = ("bank-20270101-015414", "bank-20270101-005940")
HOLDOUT_BANKS = ("bank-20270101-012909", "bank-20270101-015018")
GROUPS = {"Q": ("latency", 30), "I": ("interrupt", 20), "B": ("feedback", 20)}
NUMBERS = ("Q01", "Q04", "Q07", "Q10", "Q11", "Q18", "Q19", "Q23", "Q25", "Q27")
WATCH = ("Q10", "Q19", "Q23")
PRE_MS = (300, 200, 400, 500)
POST_MS = 80
THREADS = 2
PLAN = REPO / "templates/duplex-cases.json"


def options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--context-ms", type=int, default=100, help="focused acoustic context, 60–1000 ms")
    parser.add_argument("--holdout", action="store_true", help="use only the two fixed confirmation banks")
    parser.add_argument("--primary-only", action="store_true", help="test only the 300 ms input pre-roll")
    args = parser.parse_args(argv)
    if not 60 <= args.context_ms <= 1000:
        parser.error("--context-ms must be between 60 and 1000")
    return args


def _extract(x, leading_ms, trailing_ms, pre_ms):
    """Use the bank's energy boundaries, keeping the original samples around them."""
    if x.ndim != 1 or any(type(v) is not int or v < 0 for v in (leading_ms, trailing_ms, pre_ms)):
        raise ValueError("invalid input or markers")
    first, last = leading_ms * 16, len(x) - trailing_ms * 16
    if first >= last:
        raise ValueError("empty speech interval")
    begin, end = first - pre_ms * 16, last + POST_MS * 16
    start, stop = max(0, begin), min(len(x), end)
    left, right = start - begin, end - stop
    return np.pad(x[start:stop], (left, right)), {
        "source_samples": len(x),
        "source_start": start,
        "source_stop": stop,
        "left_zeros": left,
        "right_zeros": right,
        "clip_onset": first - begin,
        "clip_end": last - begin,
    }


def window(x, leading_ms, trailing_ms, pre_ms):
    return _extract(x, leading_ms, trailing_ms, pre_ms)[0]


def fixtures(bank, digest, plan, *, holdout=False):
    if bank not in (HOLDOUT_BANKS if holdout else BANKS):
        raise ValueError("unexpected source")
    folder = CHECKS / bank
    if folder.resolve() != folder or (folder / "result.json").resolve() != folder / "result.json":
        raise ValueError("unexpected source")
    meta = load_json(folder / "result.json")
    if meta["plan"] != digest or meta["synthetic"] is not True or meta.get("physical"):
        raise ValueError("expected frozen synthetic fixtures")
    for prefix, (field, count) in GROUPS.items():
        if len(plan[field]) != count:
            raise ValueError("changed case count")
        for i, text in enumerate(plan[field], 1):
            key = f"{prefix}{i:02}"
            item = meta["rows"][key]
            path = folder / item["file"]
            if (
                path.parent != folder
                or path.resolve() != path
                or path.suffix != ".wav"
                or text != item["text"]
            ):
                raise ValueError(f"invalid fixture {key}")
            data = path.read_bytes()
            if sha256(data).hexdigest() != item["sha256"]:
                raise ValueError(f"changed stimulus {key}")
            pcm = pcm_from_wav(data)
            marks = metrics(pcm)
            if any(item[k] != marks[k] for k in ("leading_ms", "trailing_ms", "duration_s")):
                raise ValueError(f"changed boundaries {key}")
            yield (
                {
                    "bank": bank,
                    "voice": meta["voice"],
                    "seed": meta.get("seed"),
                    "key": key,
                    "expected": text,
                    "sha256": item["sha256"],
                    "leading_ms": item["leading_ms"],
                    "trailing_ms": item["trailing_ms"],
                },
                at_16k(pcm),
            )


def score(expected, text):
    source, heard = compact(expected), compact(text)
    ref = tokens(expected)
    edits = distance(ref, tokens(text))
    return {
        "text": text,
        "literal": text == expected,
        "exact": source == heard,
        "first_char_match": source[:1] == heard[:1],
        "only_first_deleted": len(source) > 1 and heard == source[1:],
        "phone_count": len(ref),
        "phone_edits": edits,
        "phone_error": round(edits / max(1, len(ref)), 4),
    }


def compare(inputs, pre_ms, folder, *, context_ms=100):
    rows, clips = [], []
    for meta, x in inputs:
        clip, bounds = _extract(x, meta["leading_ms"], meta["trailing_ms"], pre_ms)
        focused, pad = focus_onset(clip, context_ms=context_ms)
        trim = len(clip) - len(focused)
        rows.append(
            {
                **meta,
                "pre_ms": pre_ms,
                "bounds_16k": bounds,
                "samples_16k": len(clip),
                "input_sha256": sha256(clip.tobytes()).hexdigest(),
                "context_ms": context_ms,
                "focus_trim_ms": trim / 16,
                "focus_left_pad_ms": pad / 16,
                "focus_retained_pre_ms": pre_ms - trim / 16,
                "focus_marker_ms": (bounds["clip_onset"] - trim + pad) / 16,
            }
        )
        clips.append(clip)
    # Only one two-thread recognizer is alive at a time. Both consume identical
    # float32 waveforms. Recognition failures stay in all denominators.
    for method in ("original", "focus"):
        recognizer = FinalRecognizer(threads=THREADS, focus=method == "focus", context_ms=context_ms)
        for row, clip in zip(rows, clips, strict=True):
            if (folder / "STOP").exists():
                raise InterruptedError
            started = perf_counter()
            error = None
            try:
                value = recognizer(clip.copy())
            except (RuntimeError, ValueError, OSError) as exc:
                value, error = "", type(exc).__name__
            elapsed = (perf_counter() - started) * 1000
            row[method] = dict(score(row["expected"], value), error=error, ms=round(elapsed, 2))
        del recognizer
    return rows


def summarize(rows):
    def keys(predicate):
        return [r["key"] for r in rows if predicate(r)]

    result = {
        "n": len(rows),
        "fixed": keys(lambda r: not r["original"]["exact"] and r["focus"]["exact"]),
        "regressed": keys(lambda r: r["original"]["exact"] and not r["focus"]["exact"]),
        "trim_past_marker": keys(lambda r: r["focus_retained_pre_ms"] < 0),
    }
    for method in ("original", "focus"):
        scores = [r[method] for r in rows]
        times = sorted(s["ms"] for s in scores)
        edits = sum(s["phone_edits"] for s in scores)
        count = sum(s["phone_count"] for s in scores)
        result[method] = {
            "literal": sum(s["literal"] for s in scores),
            "exact": sum(s["exact"] for s in scores),
            "failures": [r["key"] for r in rows if not r[method]["exact"]],
            "first_char_mismatch": [r["key"] for r in rows if not r[method]["first_char_match"]],
            "only_first_deleted": [r["key"] for r in rows if r[method]["only_first_deleted"]],
            "decode_errors": [r["key"] for r in rows if r[method]["error"]],
            "mean_phone_error": round(mean(s["phone_error"] for s in scores), 5),
            "phone_edits": edits,
            "phone_count": count,
            "phone_error": round(edits / count, 5),
            "p50_ms": round(median(times), 2),
            "p95_ms": times[math.ceil(len(times) * 0.95) - 1],
        }
    return result


def group_summary(rows, *, combined=False):
    groups = {"all": rows}
    for prefix in GROUPS:
        groups[prefix] = [r for r in rows if r["key"].startswith(prefix)]
    groups["numbers"] = [r for r in rows if r["key"] in NUMBERS]
    groups["watch"] = [r for r in rows if r["key"] in WATCH]
    if combined:
        for label, items in groups.items():
            groups[label] = [{**r, "key": r["bank"] + "/" + r["key"]} for r in items]
    return {label: summarize(items) for label, items in groups.items()}


def main(argv=None):
    args = options(argv)
    verify_roots(create=False)
    digest = sha256(PLAN.read_bytes()).hexdigest()
    plan = load_json(PLAN)
    banks = HOLDOUT_BANKS if args.holdout else BANKS
    pre_rolls = PRE_MS[:1] if args.primary_only else PRE_MS
    inputs = [pair for bank in banks for pair in fixtures(bank, digest, plan, holdout=args.holdout)]
    run = datetime.now().strftime("onset-%Y%m%d-%H%M%S")
    folder = CHECKS / run
    folder.mkdir()
    print(run, flush=True)
    meta = {
        "run": run,
        "plan": digest,
        "banks": banks,
        "holdout": args.holdout,
        "primary_only": args.primary_only,
        "context_ms": args.context_ms,
        "pre_ms": pre_rolls,
        "post_ms": POST_MS,
        "numbers": NUMBERS,
        "watch": WATCH,
        "bounds": "All bounds use 16 kHz samples and exclusive end indices. Clip onset/end are "
        "the bank's acoustic energy markers after extraction and zero padding. Decoder adds 150 ms "
        "on the right and 120 ms on the left for the original pass. Focus pad and trim vary per clip.",
        "physical": False,
        "synthetic": True,
        "provider": "cpu",
        "threads": THREADS,
        "model": SENSE.name,
        "scope": "Offline final recognition only. No transport, echo, VAD, or hardware.",
        "basis": "Literal includes punctuation. Exact uses compact. Tone-free pinyin edit distance "
        "is reported both as a sentence mean and weighted by reference token count.",
        "recognition_sha256": sha256((REPO / "aisounds/recognition.py").read_bytes()).hexdigest(),
        "tool_sha256": sha256((REPO / "tools/onset_check.py").read_bytes()).hexdigest(),
    }
    save_json(folder / "plan.json", meta)
    rows, summary, combined = [], {}, {}
    start = perf_counter()
    for pre in pre_rolls:
        batch = compare(inputs, pre, folder, context_ms=args.context_ms)
        rows.extend(batch)
        combined[str(pre)] = group_summary(batch, combined=True)
        report = summary[str(pre)] = {}
        for bank in banks:
            selected = [r for r in batch if r["bank"] == bank]
            groups = report[bank] = group_summary(selected)
            total = groups["all"]
            print(
                pre,
                bank,
                total["original"]["exact"],
                total["focus"]["exact"],
                total["regressed"],
                flush=True,
            )
        data = dict(
            meta, rows=rows, summary=summary, combined=combined, elapsed_s=round(perf_counter() - start, 2)
        )
        if pre == PRE_MS[0]:
            save_json(folder / "primary.json", data)
        save_json(folder / "progress.json", data)
    save_json(folder / "result.json", data)
    print("finished", len(rows), "pairs", data["elapsed_s"], flush=True)


if __name__ == "__main__":
    main()
