"""Independent replay of timestamp evidence. Never overwrites raw timing or excludes trials.
python -m tools.audit_latency latency-YYYYMMDD-HHMMSS [--windowed]
python -m tools.audit_latency bank-YYYYMMDD-HHMMSS --freeze
Writes audit.json, audit-windowed.json or latency-reference.json beside the input.
See docs/12-phase2.md. Never rewrites result.json.
"""

from __future__ import annotations

import argparse
import re
from itertools import pairwise
from statistics import mean

import numpy as np

from aisounds.paths import CHECKS, load_json, save_json
from aisounds.sound import at_16k, metrics, pcm_from_wav
from aisounds.turns import Silero, compact
from tools.audit_scenes import session_setup_verified, trial_setup_verified
from tools.duplex_check import percentiles
from tools.mic_bank import DIGEST, PLAN, folder_for, load_bank


def speech_endpoint(pcm, detector, windowed=False):
    """Compare the original 10 ms energy marker with an independent full-clip VAD.
    Retain the original value unless an isolated energy island, separated by
    0.5 s of silence, is outside all speech regions and low-confidence throughout.
    """
    m = metrics(pcm)
    raw = m["duration_s"] * 1000 - m["trailing_ms"]
    mono = at_16k(pcm)
    padded = (np.clip(np.pad(mono, (3200, 6400)), -1, 1) * 32767).astype("<i2").tobytes()
    if windowed:
        padded += bytes((-len(padded)) % 1024)
    detector.reset()
    prob = [detector.feed(padded[i : i + 1024]) for i in range(0, len(padded), 1024)]
    active = np.flatnonzero(np.asarray(prob) >= 0.45)
    last = (int(active[-1]) + 1) * 32 - 200 if len(active) else None
    end = raw
    basis = "energy"
    peak = None
    details = {}
    if last is not None and raw > last + 500:
        x = np.frombuffer(pcm, dtype="<i2").astype("f") / 32768
        energy = np.sqrt(np.mean(x[: len(x) // 240 * 240].reshape(-1, 240) ** 2, axis=1))
        marks = (np.flatnonzero(energy > max(0.005, float(energy.max()) * 0.04)) + 1) * 10
        near = marks[marks <= last + 160]
        far = marks[marks > last + 160]
        gap = int(far[0] - near[-1] - 10) if len(near) and len(far) else 0
        original = max(prob[int((last + 360) / 32) :], default=0.0)
        peak = original
        if windowed and len(far):
            # WAV clock for VAD block i is [32*i-200,32*(i+1)-200).
            # Do not let after-responses during digital zeros, including
            # detector padding, act as confidence for a later sound.
            left, right = int(far[0]) - 10, int(far[-1])
            first = (left + 200) // 32
            stop = (right + 200 + 31) // 32
            peak = max(prob[first:stop], default=1.0)
            details = {
                "raw_full_tail_peak": round(original, 4),
                "tail_window_ms": [left, right],
                "gap_ms": gap,
                "vad_range": [first, stop],
            }
        if gap >= 500 and peak < 0.1:
            end = float(near[-1])
            basis = "isolated_non_speech"
    return {
        "energy_end_ms": round(raw, 2),
        "vad_end_ms": last,
        "end_ms": round(end, 2),
        "association": basis,
        "tail_probability": round(peak, 4) if peak is not None else None,
        **details,
    }


def freeze(name):
    """Lock all thirty reference markers BEFORE a new browser evaluation."""
    items = load_bank(name)
    folder = folder_for(name)
    detector = Silero()
    records = {}
    for i in range(30):
        k = f"Q{i + 1:02}"
        item = items[k]
        pcm = pcm_from_wav((folder / item["file"]).read_bytes())
        records[k] = {"sha256": item["sha256"], "timing": speech_endpoint(pcm, detector, True)}
    lock = folder / "latency-reference.json"
    header = {"method": "isolated-energy-window-v2", "plan": DIGEST, "records": records}
    if lock.exists():
        if load_json(lock) != header:
            raise ValueError("reference changed")
    else:
        save_json(lock, header)
    print(
        name,
        "locked",
        len(records),
        "isolated",
        [k for k, r in records.items() if r["timing"]["association"] != "energy"],
        flush=True,
    )


def attribute_response(events, row, source):
    """Bind first audible frame to a unique answer and its predeclared stimulus.

    The Web Audio meter knows frames, not request IDs. Check that no other
    answer can have opened the output gate in this evidence window. Keep
    performance.now timestamps and audio sample times on their own clocks.
    """

    def group(kind):
        return [i for i, e in enumerate(events) if e.get("type") == kind]

    reasons = []
    stages = ("final", "thinking", "synthesized", "generated", "done")
    groups = {k: group(k) for k in stages}
    if any(len(v) != 1 for v in groups.values()):
        reasons.append("incomplete_or_multiple_turns")
    renders = group("render_start")
    plays = [
        i for i in group("gate") if events[i].get("closed") is False and events[i].get("command") == "play"
    ]
    if len(plays) != 1 or not renders:
        reasons.append("missing_or_multiple_openings")
    if any(group(k) for k in ("interrupted", "released", "job", "error", "disconnected")):
        reasons.append("unexpected_transition")
    if reasons:
        return reasons
    a, b, c, d, e = [groups[k][0] for k in stages]
    start, play = renders[0], plays[0]
    if not (a < b < c < play < start < e and c < d < e):
        reasons.append("stage_order")
    if any(events[i]["closed"] for i in group("gate") if play < i < start):
        reasons.append("blocked_before_first_render")
    relevant = [events[i] for i in sorted([a, b, c, d, e, *group("delta")])]
    origin = events[a]
    if (
        not origin.get("session_id")
        or not origin.get("turn_id")
        or any(
            (x.get("session_id"), x.get("turn_id")) != (origin["session_id"], origin["turn_id"])
            for x in relevant
        )
    ):
        reasons.append("cross_session_or_turn")
    if any(x["sequence"] >= y["sequence"] for x, y in pairwise(relevant)):
        reasons.append("sender_order")
    if not events[b].get("request_id") or any(
        events[i].get("request_id") != events[b]["request_id"] for i in (d, e)
    ):
        reasons.append("request_mismatch")
    chain = [events[i] for i in sorted([a, b, c, d, e, play, start])]
    if any(x["observed"] > y["observed"] for x, y in pairwise(chain)):
        reasons.append("observer_order")
    gate, render, inject = events[play], events[start], row["injection"]
    if (
        gate["frame"] > render["frame"]
        or inject["rate"] != gate["sampleRate"]
        or any(
            x["sampleRate"] != inject["rate"]
            or abs(x["frameMs"] - 1000 * x["frame"] / x["sampleRate"]) > 0.001
            for x in (gate, render)
        )
    ):
        reasons.append("audio_clock")
    if (
        render.get("rms", 0) < 0.0035
        or round(render["frameMs"] - inject["end"], 2) != row["first_render_ms"]
    ):
        reasons.append("render_metric")
    duration = source["duration_s"] * 1000 - source["leading_ms"] - source["trailing_ms"]
    if (
        row["key"] != inject["key"]
        or row["key"] != source["key"]
        or row["expected"] != source["text"]
        or abs(inject["end"] - inject["start"] - duration) > 0.55
        or abs(inject["until"] - inject["at"] - duration) > 0.55
        or origin["metrics"].get("typed")
    ):
        reasons.append("stimulus")
    if (
        origin["text"] != row["recognized"]
        or origin["metrics"] != row["final_metrics"]
        or row["generated"] != events[e].get("metrics")
        or "".join(events[i]["text"] for i in group("delta")) != row["assistant"]
    ):
        reasons.append("transcript_or_metric")
    return reasons


def report(name, windowed=False):
    if not __debug__:
        raise ValueError("verification needs assertions enabled")
    if not re.fullmatch(r"latency-\d{8}-\d{6}", name):
        raise ValueError("invalid run")
    path = CHECKS / name
    if path.resolve().parent != CHECKS or path.is_symlink():
        raise ValueError("invalid evidence location")
    data = load_json(path / "result.json")
    planned = load_json(path / "plan.json")
    if (
        data["plan"] != DIGEST
        or data["suite"] != "latency"
        or not data["synthetic"]
        or data["physical"] is not False
        or data["muted"] is not True
        or data["local"] is not True
        or data["errors"]
        or data["tag"] != name
        or any(data.get(k) != v for k, v in planned.items())
        or data["cases"] != [["latency", i] for i in range(30)]
        or data["modes"] not in (["headset"], ["speaker"], ["headset", "speaker"])
        or len(data["rows"]) != 30 * len(data["modes"])
    ):
        raise ValueError("plan mismatch")
    bank = load_bank(data["bank"])
    audio = folder_for(data["bank"])
    lock = audio / "latency-reference.json"
    reference = load_json(lock) if windowed and lock.exists() else None
    predeclared = bool(reference and lock.stat().st_mtime_ns < (path / "plan.json").stat().st_mtime_ns)
    detector = Silero()
    modes = {}
    if [s["mode"] for s in data["sessions"]] != data["modes"]:
        raise ValueError("session order")
    seen_sessions, seen_requests = set(), set()
    for mode in data["modes"]:
        session = next(s for s in data["sessions"] if s["mode"] == mode)
        sid = session["server"]["session_id"]
        assert sid and sid not in seen_sessions and session["server"]["rtc"]["local_only"] is True
        assert session["before"]["realMic"] is False and session["after"]["realMic"] is False
        assert session["disconnected"]["live"] == 0
        seen_sessions.add(sid)
        session_setup = session_setup_verified(session, mode)
        sequence = 0
        trials = [t for t in data["rows"] if t["mode"] == mode]
        assert len(trials) == 30 and [t["key"] for t in trials] == [f"Q{i + 1:02}" for i in range(30)]
        details = []
        for raw in trials:
            k = raw["key"]
            evidence = load_json(path / (mode + "-" + k + ".json"))
            assert evidence["summary"] == raw
            events = evidence["events"]
            item = bank[k]
            attribution = attribute_response(events, raw, item)
            trial_setup = session_setup and trial_setup_verified(
                raw, events, PLAN, mode, session["after"].get("rate")
            )
            for event in events:
                if "sequence" in event:
                    if event["sequence"] <= sequence or event["session_id"] != sid:
                        attribution.append("session_order")
                    sequence = event["sequence"]
                if event["type"] == "thinking":
                    if event["request_id"] in seen_requests:
                        attribution.append("duplicate_request")
                    seen_requests.add(event["request_id"])
            pcm = pcm_from_wav((audio / item["file"]).read_bytes())
            timing = speech_endpoint(pcm, detector, windowed)
            if reference:
                assert reference["plan"] == DIGEST and reference["method"] == "isolated-energy-window-v2"
                assert reference["records"][k] == {"sha256": item["sha256"], "timing": timing}
            delta = timing["energy_end_ms"] - timing["end_ms"]
            finals = [e for e in events if e["type"] == "final"]
            render = next((e for e in events if e["type"] == "render_start"), None)
            latency = round(render["frameMs"] - raw["injection"]["end"] + delta, 2) if render else None
            accepted = round(finals[0]["at"] - raw["injection"]["until"] + delta, 2) if finals else None
            markers = raw.get("generated", {})
            exact = compact(raw["recognized"]) == compact(raw["expected"])
            pieces = {}
            if "tts_first" in markers and accepted is not None and latency is not None:
                pieces = {
                    "input_to_final": accepted,
                    "generation_to_first_clause": round(markers["first_clause"] - markers["accepted"], 2),
                    "synthesis": round(markers["tts_first"] - markers["first_clause"], 2),
                    "playback": round(latency - accepted - markers["tts_first"] + markers["accepted"], 2),
                }
            legit = bool(
                render
                and latency > 0
                and len(finals) == 1
                and accepted >= 0
                and raw["complete"]
                and raw["recognized"]
                and raw["assistant"]
                and not raw["interrupt"]
                and raw["no_jobs"]
                and not attribution
                and not any(e["type"] == "error" for e in events)
            )
            details.append(
                {
                    "key": k,
                    "ok": legit,
                    "setup_verified": trial_setup,
                    "attribution_issues": attribution,
                    "exact_text": exact,
                    "timing": timing,
                    "latency_ms": latency,
                    "original_latency_ms": raw["first_render_ms"],
                    "client_endpoint_ms": accepted,
                    "components": pieces,
                }
            )
        times = percentiles([d["latency_ms"] for d in details])
        limits = PLAN["limits"]
        parts = {
            k: percentiles([d["components"].get(k) for d in details])
            for k in ("input_to_final", "generation_to_first_clause", "synthesis", "playback")
        }
        setup = all(d["setup_verified"] for d in details)
        result = {
            "setup_verified": setup,
            "original_passed": data["summary"][mode]["latency_passed"],
            "latency": times,
            "components": parts,
            "original_failed": data["summary"][mode]["failed"],
            "failed": [d["key"] for d in details if not d["ok"]],
            "attributed": sum(not d["attribution_issues"] for d in details),
            "adjusted": [d for d in details if d["timing"]["association"] != "energy"],
            "exact_text": sum(d["exact_text"] for d in details),
            "mean_phone_error": round(mean(t["phone_error"] for t in trials), 4),
            "passed": bool(
                setup
                and all(d["ok"] for d in details)
                and times["p50"] <= limits["latency_p50_ms"]
                and times["p95"] <= limits["latency_p95_ms"]
            ),
        }
        modes[mode] = {"summary": result, "rows": details}
    return {
        "basis": "energy + independent VAD, all trials retained",
        "method": "isolated-energy-window-v2" if windowed else "full-tail-v1",
        "predeclared": predeclared,
        "physical": False,
        "run": name,
        "modes": modes,
    }


def audit(name, windowed=False):
    data = report(name, windowed)
    for mode, result in data["modes"].items():
        print(mode, result["summary"], flush=True)
    save_json(CHECKS / name / ("audit-windowed.json" if windowed else "audit.json"), data)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--windowed", action="store_true")
    ap.add_argument("--freeze", action="store_true")
    args = ap.parse_args()
    if args.freeze:
        freeze(args.name)
    else:
        audit(args.name, args.windowed)
