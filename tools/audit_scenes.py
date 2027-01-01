"""Replay F02/F03 evidence offline. No browser, audio devices or inference.

python -m tools.audit_scenes scenes-YYYYMMDD-HHMMSS
Only the CLI writes scene-audit.json. All source files remain unchanged.
The input onset is scheduled synthetic speech. Output is the muted render bus.
"""

from __future__ import annotations

import argparse
import math
import re
from collections import Counter
from hashlib import sha256
from itertools import pairwise
from statistics import median

from aisounds.paths import CHECKS, REPO, load_json, save_json

PLAN = REPO / "templates" / "duplex-cases.json"
GROUPS = {"interrupt": ("I", 20), "feedback": ("B", 20), "pause": ("P", 10), "echo": ("E", 10)}
QUIET = {f"I{i:02}" for i in (*range(1, 11), 14, 19, 20)}
METER = {"gate", "render_start", "render_end", "replayed", "replay_overflow"}


def require(value, message):
    if not value:
        raise ValueError(message)


def _number(x):
    require(type(x) in (int, float) and math.isfinite(x), "invalid measurement")
    return x


def _stats(values):
    data = sorted(x for x in values if x is not None)
    if not data:
        return {"n": 0}
    n = len(data)
    return {
        "n": n,
        "p50": round(median(data), 2),
        "p95": data[math.ceil(0.95 * n) - 1],
        "maximum": data[-1],
    }


def _folder(name, prefix):
    require(re.fullmatch(prefix + r"-[0-9]{8}-[0-9]{6}", name), "invalid run")
    folder = CHECKS / name
    require(folder.resolve() == CHECKS.resolve() / name and folder.is_dir(), "invalid folder")
    return folder


def _file(folder, name):
    path = (folder / name).resolve()
    require(path.parent == folder.resolve() and path.is_file(), "missing or unsafe evidence file")
    return path


def _bank(name, digest, plan):
    folder = _folder(name, "bank")
    bank = load_json(_file(folder, "result.json"))
    require(bank["plan"] == digest and bank["synthetic"] is True, "wrong stimulus bank")
    for case, (prefix, count) in GROUPS.items():
        if case == "echo":
            continue
        for i in range(count):
            item = bank["rows"][f"{prefix}{i + 1:02}"]
            wav = _file(folder, item["file"])
            require(sha256(wav.read_bytes()).hexdigest() == item["sha256"], "stimulus changed")
            text = plan[case][i]
            if case == "pause":
                require(item["gap_ms"] == text["ms"], "wrong pause")
                text = text["prefix"] + text["suffix"]
            require(item["text"] == text, "wrong stimulus")
    return bank["rows"]


def session_setup_verified(session, mode):
    """Compare the selected mode with independent server and browser observations."""
    server = session.get("server")
    if mode not in ("headset", "speaker") or session.get("mode") != mode or not isinstance(server, dict):
        return False
    echo = server.get("echo")
    if not isinstance(echo, dict) or echo.get("enabled") is not (mode == "speaker"):
        return False
    for stage in ("before", "after"):
        state = session.get(stage)
        if not isinstance(state, dict) or not (
            state.get("realMic") is False
            and state.get("ctx") == "running"
            and state.get("pc") == "connected"
            and state.get("taps") == 2
            and all(type(state.get(k)) is int and state[k] == 1 for k in ("enabled", "live"))
            and all(type(state.get(k)) is int and state[k] > 0 for k in ("rate", "syntheticCalls"))
        ):
            return False
    return all(session["before"][k] == session["after"][k] for k in ("rate", "syntheticCalls"))


def trial_setup_verified(row, events, plan, mode, rate):
    """Check configured stimulus and active guard, separately from measured tap energy."""
    key, case = row.get("key"), row.get("case")
    if row.get("mode") != mode or mode not in ("headset", "speaker") or type(rate) is not int or rate <= 0:
        return False
    if not isinstance(key, str) or not re.fullmatch(r"[QIBPE][0-9]{2}", key):
        return False
    i = int(key[1:]) - 1
    if key.startswith("Q"):
        if (
            case != "latency"
            or not 0 <= i < len(plan["latency"])
            or row.get("expected") != plan["latency"][i]
        ):
            return False
    elif (
        not isinstance(case, str)
        or case not in GROUPS
        or key[0] != GROUPS[case][0]
        or not 0 <= i < GROUPS[case][1]
    ):
        return False
    echo = plan["echo"]
    delays = echo["delay_ms"]
    taps = {**echo[mode], "delay": delays[i % len(delays)], "later": echo["reflection_delay_ms"]}
    if row.get("echo") != taps or any(e.get("sampleRate") != rate for e in events if e["type"] in METER):
        return False
    # The speaker worklet publishes cumulative counters, even when no
    # cancellation is needed. A headset must not be routed through it.
    blocks = [e.get("blocks") for e in events if e["type"] == "echo_processing"]
    if (mode == "speaker") != bool(blocks):
        return False
    if blocks and (
        any(type(b) is not int or b < 0 for b in blocks)
        or not blocks[-1]
        or any(a >= b for a, b in pairwise(blocks))
    ):
        return False
    if case == "echo":
        return "injection" in row and row["injection"] is None
    inject = row.get("injection")
    level = 0.82 if case in ("latency", "pause") else (0.75, 0.92, 0.62, 0.83)[i % 4]
    return (
        isinstance(inject, dict)
        and inject.get("key") == key
        and inject.get("rate") == rate
        and inject.get("level") == level
    )


def _stimulus(row, plan, bank, rate):
    key = row["key"]
    i = int(key[1:]) - 1
    if row["case"] != "pause":
        require(row["intro"] == plan["intros"][i % len(plan["intros"])], "wrong prompt")
    inject = row["injection"]
    if row["case"] == "echo":
        require(inject is None, "echo trial must have no near speech")
        return
    item = bank[key]
    duration = item["duration_s"] * 1000 - item["leading_ms"] - item["trailing_ms"]
    require(
        row["expected"] == item["text"]
        and inject["key"] == key
        and inject["rate"] == rate
        and duration > 0,
        "wrong input",
    )
    for begin, end in (("start", "end"), ("at", "until")):
        measured = _number(inject[end]) - _number(inject[begin])
        require(abs(measured - duration) < 0.1, "invalid stimulus timing")


def _recovery(events):
    """Match saved and replayed buffers in order, including missing and spurious replays."""
    gates = [e for e in events if e["type"] == "gate"]
    if not any("command" in e for e in gates):
        require(
            not any(e["type"] in {"replayed", "replay_overflow"} for e in events),
            "replay without instrumented gates",
        )
        return None  # The original worklet recorded closed/open only.
    saved, played = [], []
    overflow = 0
    ordered = True
    for e in events:
        if e["type"] == "gate":
            cmd, n = e["command"], e["savedSamples"]
            require(type(n) is int and n >= 0, "invalid saved count")
            require(
                cmd in {"play", "mute", "hold", "resume"} and e["closed"] is (cmd in {"mute", "hold"}),
                "inconsistent gate command",
            )
            if cmd == "resume" and n:
                saved.append(n)
        elif e["type"] == "replayed":
            require(type(e["samples"]) is int and e["samples"] > 0, "invalid replay count")
            played.append(e["samples"])
            ordered &= len(played) <= len(saved)
        elif e["type"] == "replay_overflow":
            overflow += 1
    return {
        "buffered_samples": sum(saved),
        "replayed_samples": sum(played),
        "overflows": overflow,
        "complete": ordered and saved == played and not overflow,
    }


def _carryover(events):
    """A repeated hold can roll some of the first buffer into the next one."""
    pending = False
    carried = []
    for e in events:
        if e["type"] == "gate":
            cmd = e.get("command")
            if cmd == "hold" and pending:
                carried.append(e["savedSamples"])
            elif cmd in {"play", "mute", "resume"}:
                pending = cmd == "resume" and e["savedSamples"] > 0
        elif e["type"] == "replayed":
            pending = False
    return carried


def _overlap(events, inject, cutoff):
    """render_end is backdated to the last audible block, even if delivered after gate."""
    start, end = inject["start"], min(cutoff, inject["end"])
    left = None
    duration = 0
    onset = False
    leaking = False
    for e in events:
        if e["type"] == "render_start":
            require(left is None, "unpaired render start")
            left = e["frameMs"]
        elif e["type"] == "render_end":
            right = e["frameMs"]
            require(left is not None and right > left, "unpaired render end")
            onset |= left <= start < min(right, cutoff)
            duration += max(0, min(right, end) - max(left, start))
            leaking |= left <= cutoff and right > cutoff + 1
            left = None
    # A truncated last interval is not sufficient to infer continuous speech.
    return {
        "at_onset": onset,
        "overlap_ms": round(duration, 2),
        "gap_then_overlap": not onset and duration > 0,
        "unpaired_before_gate": left is not None and left < end,
        "tail_after_gate": leaking,
    }


def _ownership(events, session, seq, seen):
    """Meter events have no owner. Bind the control stream by session, sequence, turn and request."""
    server = [e for e in events if e["type"] not in METER | {"echo_processing"}]
    ids = {}
    ok = True
    server_time = 0
    for e in server:
        ok &= e.get("session_id") == session and type(e["sequence"]) is int and e["sequence"] > seq
        seq = e["sequence"]
        if "server_ms" in e:
            t = _number(e["server_ms"])
            ok &= t >= server_time
            server_time = t
        turn = e["turn_id"]
        if e["type"] == "thinking":
            rid = e.get("request_id")
            pair = {("request", rid), ("turn", turn)}
            ok &= bool(rid) and type(turn) is int and seen.isdisjoint(pair)
            ids[turn] = rid
            seen.update(pair)
        if e["type"] in {"synthesized", "interrupted", "released", "hold", "resume", "generated", "delta"}:
            ok &= turn in ids
        if e["type"] in {"released", "generated", "done"} and e.get("reason") != "stop_command":
            ok &= turn in ids and e.get("request_id") == ids.get(turn)
    return ok, seq


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def _audio_owner(events, turn, typed, after_frame=-1):
    """Trace the first audible block through the last meter command and control events."""
    before = []
    for e in events:
        if e["type"] == "render_start" and e["frame"] > after_frame:
            if not _finite(e.get("rms")):
                return None
            gates = [g for g in before if g["type"] == "gate"]
            if not gates or gates[-1]["closed"] or gates[-1].get("command", "play") != "play":
                return False
            gate = gates[-1]
            chain = [
                v
                for v in before
                if v.get("turn_id") == turn and v["type"] in ("final", "thinking", "synthesized")
            ]
            return bool(
                [v["type"] for v in chain] == ["final", "thinking", "synthesized"]
                and chain[0].get("text", "").strip()
                and bool(chain[0]["metrics"].get("typed")) == typed
                and chain[1].get("request_id")
                and before.index(chain[-1]) < before.index(gate)
                and not any(
                    v["type"] == "synthesized"
                    and v["turn_id"] != turn
                    and v["observed"] >= chain[-1]["observed"]
                    for v in before
                )
                and after_frame < gate["frame"] <= e["frame"]
                and e["rms"] >= 0.0035
            )
        before.append(e)
    return False


def _sample_replay(events, recovery):
    """Check FIFO completion on the actual sample clock. Time spent held cannot drain the queue."""
    if recovery is None:
        return None
    if not recovery["complete"]:
        return False
    due = []
    playing = False
    previous = elapsed = 0
    for e in events:
        if e["type"] not in ("gate", "replayed"):
            continue
        frame = e["frame"]
        if frame < previous:
            return False
        if playing:
            elapsed += frame - previous
        previous = frame
        if e["type"] == "replayed":
            if not playing or not due or due.pop(0) != (elapsed, e["samples"]):
                return False
            continue
        cmd = e["command"]
        if cmd in ("play", "mute") and due:
            return False
        playing = not e["closed"]
        if cmd == "resume":
            carry = due[-1][0] - elapsed if due else 0
            n = e["savedSamples"]
            if carry < 0 or e.get("bufferedSamples", carry + n) != carry + n:
                return False
            if n:
                due.append((elapsed + carry + n, n))
    return not due


def _echo_probe(row, events):
    """Inspect the dedicated post-gain branch. Never infer injected energy from configured taps."""
    probe = row.get("echo_probe")
    fields = ("samples", "nonzero", "peak", "rms", "start_ms", "end_ms", "rate")
    if not isinstance(probe, dict) or not all(k in probe for k in fields):
        return None, None
    if not all(_finite(probe[k]) for k in fields):
        return False, None
    taps = row.get("echo")
    if not isinstance(taps, dict) or not all(_finite(taps.get(k)) for k in ("delay", "later")):
        return None, None
    samples, active, peak, rms, start, end, rate = (probe[k] for k in fields)
    starts = [e for e in events if e["type"] == "render_start"]
    ends = [e for e in events if e["type"] == "render_end"]
    full = bool(
        starts
        and ends
        and len(starts) == len(ends)
        and all(a["frameMs"] < b["frameMs"] for a, b in zip(starts, ends, strict=True))
        and start <= starts[0]["frameMs"]
        and end >= ends[-1]["frameMs"] + row["echo"]["delay"] + row["echo"]["later"]
    )
    nonzero = bool(
        starts
        and rate == starts[0]["sampleRate"]
        and type(samples) is type(active) is int
        and 0 < active <= samples
        and 0 < rms <= peak
        and peak > 1e-7
        and _finite(peak * peak)
        and start >= 0
        and abs((end - start) * rate / 1000 - samples) < 1
        and peak**2 <= rms**2 * samples * (1 + 1e-8)
        and rms**2 * samples <= (active * peak**2 + (samples - active) * 1e-14) * (1 + 1e-8)
    )
    values = {k: probe[k] for k in fields}
    values.update(nonzero_verified=nonzero, full_window=full)
    return nonzero and full, values


def _guard(events):
    """The browser emits cumulative counters. A previous trial's peak is not evidence here."""
    start = next((e["observed"] for e in events if e["type"] == "render_start"), math.inf)
    points = [e for e in events if e["type"] == "echo_processing" and e["observed"] >= start]
    fields = ("blocks", "covered", "filtered")
    if len(points) < 2 or any(type(e.get(k)) is not int for e in points for k in fields):
        return None, None
    if any(a[k] < 0 or b[k] < a[k] for a, b in pairwise(points) for k in fields):
        return False, None
    delta = {k: points[-1][k] - points[0][k] for k in fields}
    return delta["blocks"] > 0 and delta["covered"] + delta["filtered"] > 0, delta


def _strict_trial(row, events, measured, old):
    """Additional quality checks only. True, False and missing evidence (None) are distinct."""
    group = measured["key"][0]
    checks = {"first_audio": measured["ownership_ok"] and _audio_owner(events, old, group != "P")}
    details = {"checks": checks}
    if group == "P":
        checks["pause"] = measured["ok"] and measured["client_endpoint_ms"] >= 0
        return details
    until = row.get("observed_until_ms")
    checks["observation_end"] = until >= events[-1]["observed"] if _finite(until) else None
    injected, details["echo_probe"] = _echo_probe(row, events)
    counts = Counter(e["type"] for e in events)
    if group == "E":
        checks["echo_injected"] = injected
        if row.get("mode") == "speaker":
            checks["echo_guard"], details["guard_delta"] = _guard(events)
        checks["echo_clean"] = (
            measured["ok"]
            and not any(
                e["type"] in {"activity", "hold", "resume", "interrupted"}
                or (e["type"] in {"thinking", "final", "synthesized", "delta"} and e["turn_id"] != old)
                or (e["type"] == "gate" and e["closed"])
                for e in events
            )
            and all(counts[t] == 1 for t in ("final", "thinking", "synthesized", "gate", "done"))
        )
        return details

    checks["overlap_" + measured["case"]] = measured["at_onset"] and not measured["unpaired_before_gate"]
    if group == "B":
        checks["feedback_end"] = (
            measured["ok"]
            and all(counts[t] == 1 for t in ("final", "thinking", "synthesized", "done"))
            and [e["closed"] for e in events if e["type"] == "gate"]
            == [False] + [True, False] * measured["holds"]
        )
        checks["sample_replay"] = _sample_replay(events, measured["recovery"])
        return details

    checks["interrupt_clear"] = not measured["missed"] and measured["timing_ok"]
    checks["ws_ack"] = bool(measured["cancel_sent"]) if measured["websocket_result"] else None
    # Keep comparisons on the raw sample clock, especially when an end and gate
    # share a frame. Rounded display milliseconds can create a spurious tail.
    first = next(e["frame"] for e in events if e["type"] == "render_start")
    stop = next(
        (e["frame"] for e in events if e["type"] == "gate" and e["closed"] and e["frame"] >= first), None
    )
    confirmed = next(
        (e["observed"] for e in events if e["type"] == "interrupted" and e["turn_id"] == old), None
    )
    later = [e for e in events if e["type"] == "final" and e["turn_id"] > old]
    spoken = bool(
        len(later) == 1
        and counts["final"] == 2
        and later[0]["text"].strip()
        and not later[0]["metrics"].get("typed")
        and confirmed is not None
        and row["injection"]["at"] <= confirmed <= later[0]["observed"]
    )
    acks = [e for e in events if e["type"] == "done" and e.get("reason") == "stop_command"]
    if measured["expected_quiet"]:
        checks["stop_command"] = bool(
            spoken
            and len(acks) == 1
            and acks[0]["turn_id"] == later[0]["turn_id"]
            and acks[0]["observed"] >= later[0]["observed"]
        )
        checks["stay_quiet"] = bool(
            stop is not None
            and not measured["reopens"]
            and not measured["tail_after_gate"]
            and not measured["unpaired_before_gate"]
            and not measured["later_thinking"]
            and not any(
                (e["type"] == "render_start" and e["frame"] >= stop)
                or (e["type"] == "render_end" and e["frame"] > stop)
                or (e["type"] in ("synthesized", "delta", "generated") and e["turn_id"] != old)
                for e in events
            )
        )
        if checks["stop_command"] and checks["observation_end"]:
            details["after_stop_ms"] = round(until - acks[0]["observed"], 2)
            checks["observation_end"] = details["after_stop_ms"] > 0
    else:
        checks["new_answer"] = (
            spoken
            and not acks
            and counts["thinking"] == 2
            and stop is not None
            and measured["reopens"] == 1
            and not measured["illegal_reopens"]
            and _audio_owner(events, later[0]["turn_id"], False, stop)
        )
    return details


def _strict_summary(rows):
    by_check = {}
    for r in rows:
        for label, value in r["strict"]["checks"].items():
            group = by_check.setdefault(label, {"n": 0, "passed": 0, "failed": [], "unobserved": []})
            group["n"] += 1
            if value:
                group["passed"] += 1
            else:
                group["unobserved" if value is None else "failed"].append(r["key"])
    failed = [label for label, group in by_check.items() if group["failed"]]
    missing = [label for label, group in by_check.items() if group["unobserved"]]
    windows = [r["strict"]["after_stop_ms"] for r in rows if r["strict"].get("after_stop_ms", 0) > 0]
    buffers = [r for r in rows if r["case"] == "feedback" and r["recovery"]]
    guards = [r["strict"]["guard_delta"] for r in rows if r["strict"].get("guard_delta")]
    probes = [r["strict"]["echo_probe"] for r in rows if r["case"] == "echo" and r["strict"]["echo_probe"]]
    return {
        "status": "failed" if failed else "incomplete" if missing else "passed",
        "met": not failed and not missing,
        "failed": failed,
        "unobserved": missing,
        "checks": by_check,
        "minimum_after_stop_ms": min(windows, default=None),
        "observed_stops": len(windows),
        "buffered_trials": sum(r["recovery"]["buffered_samples"] > 0 for r in buffers) if buffers else None,
        "no_samples_to_replay": [r["key"] for r in buffers if not r["recovery"]["buffered_samples"]],
        "echo_probe": {
            "observed": len(probes),
            "nonzero_verified": sum(p["nonzero_verified"] for p in probes),
            "full_window": sum(p["full_window"] for p in probes),
            "min_nonzero_samples": min(p["nonzero"] for p in probes),
            "min_rms": min(p["rms"] for p in probes),
            "min_peak": min(p["peak"] for p in probes),
        }
        if probes
        else None,
        "guard_delta": {k: sum(g[k] for g in guards) for k in ("blocks", "covered", "filtered")}
        if guards
        else None,
    }


def _review(row, events, owner, gap=None):
    """Only explicitly constructed numeric fields, flags and validated case keys leave this function."""
    key = row["key"]
    inject = row["injection"]
    for e in events:
        _number(e["at"])
        _number(e["observed"])
        if e["type"] in METER:
            stamp = _number(e["frame"]) * 1000 / _number(e["sampleRate"])
            require(abs(_number(e["frameMs"]) - stamp) < 0.001, "inconsistent sample clock")
    require(all(a["observed"] <= b["observed"] for a, b in pairwise(events)), "event order")

    def select(kind, turn=None):
        return [e for e in events if e["type"] == kind and (turn is None or e["turn_id"] == turn)]

    first = next(iter(select("render_start")), None)
    thinking = select("thinking")
    old = thinking[0]["turn_id"] if thinking else None
    typed = key[0] != "P"
    finals = select("final")
    synth = select("synthesized", old)
    valid = bool(
        owner
        and old is not None
        and first
        and synth
        and finals
        and finals[0]["turn_id"] == old
        and bool(finals[0]["metrics"].get("typed")) == typed
        and finals[0]["at"] <= thinking[0]["at"] <= synth[0]["at"] <= first["at"] + 8
        and any(
            not g["closed"]
            and g.get("command", "play") == "play"
            and g["observed"] + 8 >= synth[0]["at"]
            and g["frameMs"] <= first["frameMs"]
            for g in select("gate")
        )
        and not select("error")
        and not select("job")
        and not select("disconnected")
        and (not typed or not inject or first["frameMs"] <= inject["start"])
    )
    out = {"key": key, "case": row["case"]}
    extra = {"ownership_ok": valid}
    compare = {}
    if not typed:
        early = bool(len(finals) > 1 or (finals and finals[0]["at"] < inject["until"] - 100))
        first_ms = round(first["frameMs"] - inject["end"], 2) if first else None
        heard = "".join(e["text"] for e in finals)
        answer = "".join(e["text"] for e in select("delta", old)) if thinking else ""
        marks = next(iter(select("generated") or synth), {}).get("metrics", {})
        out.update(
            pause_ms=gap,
            premature=early,
            recognized_once=len(finals) == 1,
            client_endpoint_ms=round(finals[0]["at"] - inject["until"], 2) if finals else None,
            first_render_ms=first_ms,
            wall_first_ms=round(first["at"] - inject["until"], 2) if first else None,
            interrupt=bool(select("interrupted")),
            no_jobs=not select("job"),
        )
        out["ok"] = bool(valid and not early and heard and answer and first_ms > 0 and not out["interrupt"])
        compare.update(
            recognized=heard,
            assistant=answer,
            partials=len(select("partial")),
            final_metrics=finals[0]["metrics"] if finals else {},
            generated=marks,
            streamed_before_final=marks.get("tts_text", math.inf) < marks.get("llm_end", 0),
            speech_before_final=marks.get("tts_first", math.inf) < marks.get("llm_end", 0),
        )
    else:
        require(first and thinking, "missing initial turn")
        holds, resumes = select("hold", old), select("resume", old)
        cuts, releases = select("interrupted", old), select("released", old)
        cut, released = next(iter(cuts), None), next(iter(releases), None)
        done = bool(select("done", old))
        later = [e for e in finals if e["turn_id"] != old]
        gates = [e for e in select("gate") if e["at"] >= first["at"]]
        gate = next((e for e in gates if e["closed"]), None)
        stop = gate["frameMs"] if gate else math.inf
        opened = [e for e in gates if not e["closed"] and e["frameMs"] >= stop]
        until = opened[0]["frameMs"] if opened else math.inf
        late = sum(stop + 1 < e["frameMs"] < until - 1 for e in select("render_start"))
        marks = released["metrics"] if released else {}
        ack = next((k for k in ("cancel_cancelled", "cancel_done") if k in marks), None)
        if ack:
            require(
                "cancel_sent" in marks and _number(marks["cancel_sent"]) <= _number(marks[ack]),
                "invalid websocket cancellation timing",
            )
        quiet = any(
            e["turn_id"] > old
            and e.get("reason") == "stop_command"
            and any(f["turn_id"] == e["turn_id"] and f["at"] <= e["at"] for f in later)
            for e in select("done")
        )
        replay = _recovery(events)
        out.update(
            holds=len(holds),
            resumes=len(resumes),
            done=done,
            hard_stop=bool(cut),
            max_hold_ms=max((_number(e["held_ms"]) for e in resumes), default=0),
            new_turns=len(later),
            late_blocks=late,
            websocket_result=ack,
            played_again=bool(
                resumes and any(e["at"] >= resumes[-1]["at"] for e in select("render_start"))
            ),
            expected_quiet=key in QUIET,
            quiet_after_stop=quiet and len(thinking) == 1,
            recovery=replay,
        )
        compare.update(
            old_turn=old,
            rendered=True,
            intro=finals[0]["text"] if finals else None,
            reason=cut.get("reason") if cut else None,
            release_marks=marks,
            holds_for=[e.get("reason") for e in resumes],
            assistant="".join(e["text"] for e in select("delta", old)),
            recognized="".join(e["text"] for e in later) or "".join(e.get("text", "") for e in resumes),
        )
        if inject:
            start = inject["start"]
            last = max(
                (e["frameMs"] for e in select("render_end") if e["frameMs"] <= stop + 1), default=None
            )

            def offset(e):
                return round(e["observed"] - inject["at"], 2) if e else None

            out.update(
                start_frame_ms=round(start, 2),
                detected_ms=offset(holds[0]) if holds else None,
                confirm_ms=offset(cut),
                release_ms=offset(released),
                release_lag_ms=_number(released["release_ms"]) if released else None,
                silence_ms=round(stop - start, 2) if gate else None,
                render_tail_ms=round(last - start, 2) if last is not None else None,
                genuine_overlap=bool(last is not None and last >= start - 50 and first["frameMs"] <= start),
            )
            extra.update(_overlap(events, inject, stop))
            extra.update(
                scheduled_onset_ms=round(inject["at"], 2),
                gate_frame_ms=round(stop, 2) if gate else None,
                confirmed_observed_ms=round(cut["observed"], 2) if cut else None,
                released_observed_ms=round(released["observed"], 2) if released else None,
            )
        if key[0] == "I":
            # A legitimate new answer must follow the final, thinking and synth of the SAME later turn.
            allowed = {
                e["turn_id"]: e["at"]
                for e in select("synthesized")
                if cut
                and e["turn_id"] > old
                and any(
                    f["turn_id"] == e["turn_id"] and cut["at"] <= f["at"] <= t["at"] <= e["at"]
                    for f in later
                    for t in select("thinking", e["turn_id"])
                )
            }
            bad = 0
            for g in opened:
                turn = next((n for n, t in allowed.items() if t < g["observed"] + 8), None)
                if turn is None or g.get("command", "play") != "play":
                    bad += 1
                else:
                    del allowed[turn]
            order = bool(
                cut
                and released
                and len(cuts) == len(releases) == 1
                and 0 <= out["confirm_ms"] <= out["release_ms"]
                and cut.get("reason") not in ("manual", "cleared")
            )
            if order and "server_ms" in cut and "server_ms" in released:
                # Independently rounded server stamps can differ by one tenth of a millisecond.
                elapsed = released["server_ms"] - cut["server_ms"]
                order = abs(elapsed - out["release_lag_ms"]) <= 0.2
            extra.update(
                reopens=len(opened),
                illegal_reopens=bad,
                cancel_sent="cancel_sent" in marks,
                timing_ok=order,
                later_thinking=len(thinking) > 1,
                later_render=any(e["frameMs"] >= until for e in select("render_start")),
            )
            out["missed"] = not (
                valid
                and order
                and gate
                and stop >= start
                and not late
                and not bad
                and not done
                and not extra["tail_after_gate"]
                and not extra["unpaired_before_gate"]
            )
            out["ok"] = not out["missed"]
        elif key[0] == "B":
            extra["reheld_samples"] = _carryover(events)
            paired = [e["type"] for e in events if e["type"] in ("hold", "resume") and e["turn_id"] == old]
            matched = paired == ["hold", "resume"] * len(holds)
            if matched and holds:
                matched = len(opened) == len(resumes) and all(
                    r["observed"] <= g["observed"] + 8 and g.get("command", "resume") == "resume"
                    for r, g in zip(resumes, opened, strict=True)
                )
            closed = [e["frameMs"] for e in gates if e["closed"]]
            extra["gate_pause_ms"] = [
                round(g["frameMs"] - f, 2) for f, g in zip(closed, opened) if f <= g["frameMs"]
            ]
            out["false_stop"] = bool(
                cut or not done or later or not matched or (holds and not out["played_again"])
            )
            out["ok"] = valid and not out["false_stop"]
        else:
            extra["activity_events"] = len(select("activity"))
            out["echo_trigger"] = bool(cut or later or not done or holds)
            out["ok"] = valid and not out["echo_trigger"]
    compare.update(out)
    if out.get("recovery") is None and "recovery" not in row:
        for k in ("recovery", "expected_quiet", "quiet_after_stop"):
            if k not in row:
                compare.pop(k, None)
    out["mismatches"] = sorted(k for k, v in compare.items() if k not in row or row[k] != v)
    out.update(extra)
    out["strict"] = _strict_trial(row, events, out, old)
    return out


def _coverage(rows):
    return {
        "at_onset": sum(r["at_onset"] for r in rows),
        "gap_at_onset": [r["key"] for r in rows if not r["at_onset"]],
        "gap_then_overlap": [r["key"] for r in rows if r["gap_then_overlap"]],
        "no_overlap": [r["key"] for r in rows if not r["overlap_ms"]],
        "unpaired": [r["key"] for r in rows if r["unpaired_before_gate"]],
        "tail_after_gate": [r["key"] for r in rows if r["tail_after_gate"]],
    }


def _summarize(rows, reported):
    groups = {name: [r for r in rows if r["case"] == name] for name in GROUPS}
    ints, feedback, pauses, echoes = (groups[k] for k in GROUPS)
    buffers = [r["recovery"] for r in feedback if r["recovery"] is not None]
    recovery = {
        "tracked": len(buffers),
        "incomplete": sum(not b["complete"] for b in buffers),
        "saved": sum(b["buffered_samples"] for b in buffers),
        "replayed": sum(b["replayed_samples"] for b in buffers),
        "overflows": sum(b["overflows"] for b in buffers),
    }
    # These fields are directly comparable to the experiment's two result schemas.
    stats = {
        "counts": {k: len(v) for k, v in groups.items()},
        "failed": [r["key"] for r in rows if not r["ok"]],
        "misses": sum(r["missed"] for r in ints),
        "stop_commands": sum(r["expected_quiet"] for r in ints),
        "unwanted_follow_up": [r["key"] for r in ints if r["expected_quiet"] and not r["quiet_after_stop"]],
        "feedback_recovery": recovery if buffers else None,
        "released": sum(r["release_ms"] is not None for r in ints),
        "ws_cancel_acks": sum(r["websocket_result"] == "cancel_cancelled" for r in ints),
        "genuine_overlap": sum(r["genuine_overlap"] for r in ints),  # historical tail >= onset - 50 ms
        "late_blocks": sum(r["late_blocks"] for r in ints),
        "false_stops": sum(r["false_stop"] for r in feedback),
        "held_feedback": sum(bool(r["holds"]) for r in feedback),
        "max_feedback_hold_ms": max(r["max_hold_ms"] for r in feedback),
        "resumed": sum(r["played_again"] for r in feedback),
        "premature": sum(r["premature"] for r in pauses),
        "echo_triggers": sum(r["echo_trigger"] for r in echoes),
    }
    for field in ("silence", "confirm", "release", "release_lag"):
        stats[field] = _stats(r[field + "_ms"] for r in ints)
    # docs/09 §F02-F03, numerical comparison only. Missing timestamps never become zero.
    numeric = (
        stats["silence"]["n"] >= 19
        and stats["silence"]["p95"] <= 300
        and stats["misses"] <= 1
        and stats["false_stops"] <= 2
        and stats["premature"] <= 1
        and not stats["echo_triggers"]
    )
    stats["scenes_passed"] = bool(
        numeric
        and stats["genuine_overlap"] >= 10
        and not stats["late_blocks"]
        and all(r["ok"] or r["premature"] for r in pauses)
    )
    optional = {"feedback_recovery", "unwanted_follow_up", "stop_commands"} if not buffers else set()
    differences = [
        k for k, v in stats.items() if (k not in optional or k in reported) and reported.get(k) != v
    ]
    mismatches = [r["key"] for r in rows if r["mismatches"]]
    invalid = [r["key"] for r in rows if not r["ownership_ok"]]
    stats.update(
        strict=_strict_summary(rows),
        summary_mismatches=differences,
        row_mismatches=mismatches,
        ownership_errors=invalid,
        evidence_ok=not (differences or mismatches or invalid),
        numeric_met=numeric,
        detected=_stats(r["detected_ms"] for r in ints),
        render_tail=_stats(r["render_tail_ms"] for r in ints),
        timeline_complete=sum(r["timing_ok"] and r["silence_ms"] is not None for r in ints),
        ws_cancel_sent=sum(r["cancel_sent"] for r in ints),
        ws_done=sum(r["websocket_result"] == "cancel_done" for r in ints),
        missing_ws_result=[r["key"] for r in ints if not r["websocket_result"]],
        answered_after_stop=[r["key"] for r in ints if r["expected_quiet"] and r["later_thinking"]],
        rendered_after_stop=[r["key"] for r in ints if r["expected_quiet"] and r["later_render"]],
        missing_stop_confirmation=[
            r["key"]
            for r in ints
            if r["expected_quiet"] and not r["later_thinking"] and not r["quiet_after_stop"]
        ],
        reopens=sum(r["reopens"] for r in ints),
        illegal_reopens=sum(r["illegal_reopens"] for r in ints),
        overlap={"interrupt": _coverage(ints), "feedback": _coverage(feedback)},
        onset_silence=_stats(r["silence_ms"] for r in ints if r["at_onset"]),
        hold_events=sum(r["holds"] for r in feedback),
        feedback_gate_pause_ms=_stats(
            t for r in feedback if not r["false_stop"] for t in r["gate_pause_ms"]
        ),
        held_and_resumed=sum(bool(r["holds"] and r["played_again"] and r["ok"]) for r in feedback),
        feedback_unconfirmed=[
            r["key"] for r in feedback if r["recovery"] and not r["recovery"]["complete"]
        ],
        reheld_before_replay=[r["key"] for r in feedback if r["reheld_samples"]],
        echo_activity=[r["key"] for r in echoes if r["activity_events"]],
        pause_failures=[r["key"] for r in pauses if not r["ok"]],
    )
    return stats


def _run(name):
    folder = _folder(name, "scenes")
    plan = load_json(PLAN)
    digest = sha256(PLAN.read_bytes()).hexdigest()
    meta = load_json(_file(folder, "plan.json"))
    result = load_json(_file(folder, "result.json"))
    require(all(result[k] == v for k, v in meta.items()), "plan and result disagree")
    require(
        meta["tag"] == name
        and meta["suite"] == "scenes"
        and meta["plan"] == digest
        and meta["synthetic"] is True
        and meta["physical"] is False
        and meta["muted"] is True
        and result["local"] is True
        and not result["errors"]
        and result["finished"],
        "not a completed local muted simulation",
    )
    early = meta.get("early_overlap", False)
    require(
        type(early) is bool and (not early or meta.get("align_onset") is True), "invalid early schedule"
    )
    modes = meta["modes"]
    require(
        modes
        and len(modes) == len(set(modes))
        and set(modes) <= {"headset", "speaker"}
        and set(result["summary"]) == set(modes)
        and [s["mode"] for s in result["sessions"]] == modes,
        "invalid mode set",
    )
    cases = {(case, i): f"{prefix}{i + 1:02}" for case, (prefix, n) in GROUPS.items() for i in range(n)}
    order = [tuple(case) for case in meta["cases"]]
    require(Counter(order) == Counter(cases.keys()), "incomplete or duplicated plan")
    expected = [(mode, case[0], cases[case]) for mode in modes for case in order]
    actual = [(r["mode"], r["case"], r["key"]) for r in result["rows"]]
    require(actual == expected, "missing, duplicated, or out-of-order trials")
    files = {
        f.name
        for f in folder.glob("*.json")
        if re.fullmatch(r"(headset|speaker)-[IBPE][0-9]+\.json", f.name)
    }
    require(files == {f"{m}-{k}.json" for m, _, k in expected}, "trial file set mismatch")
    bank = _bank(meta["bank"], digest, plan)
    report = {
        "run": name,
        "physical": False,
        "muted": True,
        "synthetic": True,
        "basis": "Scheduled speech onset to first output gate, AudioContext ms. Control offsets use observed ms.",
        "scope": "Simulated numerical checks only. No microphone, loudspeaker, acoustic or human acceptance.",
        "strict_basis": "Additional checks, independent from numeric_met and evidence_ok. "
        "Silence after a stop is limited to the recorded window. Only speaker trials use the guard. "
        "An echo test requires measured nonzero tap output through the last delayed reflection.",
        "overlap_basis": "Intersect the injected speech window with paired render intervals before first gate. "
        "genuine_overlap retains the source 50 ms heuristic. See overlap for meter intervals, "
        "which may bridge sub-25 ms gaps. No acoustic waveform is inferred.",
        "pause_basis": "Multiple finals or a final more than 100 ms before scheduled speech end. "
        "These trials observe answer onset, not complete playout.",
        "recovery_basis": "Compare each saved buffer with a replay completion event. A second hold can "
        "carry buffered audio forward, so a discrepancy does not establish the number of lost samples.",
        "modes": {},
    }
    seen = set()
    for session in result["sessions"]:
        mode = session["mode"]
        sid = session["server"]["session_id"]
        require(
            sid
            and sid not in seen
            and session["server"]["rtc"]["local_only"] is True
            and all(
                session[stage]["realMic"] is False and session[stage]["taps"] == 2
                for stage in ("before", "after")
            )
            and session["disconnected"]["live"] == 0,
            "session mismatch",
        )
        seen.add(sid)
        session_setup = session_setup_verified(session, mode)
        seq, requests, details = 0, set(), []
        for item in result["rows"]:
            if item["mode"] != mode:
                continue
            key = item["key"]
            trial = load_json(_file(folder, f"{mode}-{key}.json"))
            require(trial["summary"] == item, "trial and result row disagree")
            rate = session["after"]["rate"]
            _stimulus(item, plan, bank, rate)
            if "align_onset" in meta and item["case"] != "pause":
                require(type(meta["align_onset"]) is bool, "invalid scheduling mode")
                phase = (int(key[1:]) - 1) % 7
                planned = (
                    260 + 20 * phase
                    if meta.get("early_overlap") and item["case"] != "echo"
                    else 280 + 75 * phase
                )
                if meta["align_onset"] and item["case"] != "echo":
                    planned = max(0, planned - bank[key]["leading_ms"] - 12)
                require(item["requested_delay_ms"] == planned, "unexpected scheduling delay")
            events = trial["events"]
            require(all(e.get("sampleRate") == rate for e in events if e["type"] in METER), "wrong clock")
            owner, seq = _ownership(events, sid, seq, requests)
            detail = _review(item, events, owner, bank.get(key, {}).get("gap_ms"))
            detail["setup_verified"] = session_setup and trial_setup_verified(
                item, events, plan, mode, rate
            )
            details.append(detail)
        summary = _summarize(details, result["summary"][mode])
        summary["setup_verified"] = all(r["setup_verified"] for r in details)
        summary["evidence_ok"] &= summary["setup_verified"]
        report["modes"][mode] = {"summary": summary, "rows": details}
    return report


def audit(name):
    """Return only de-identified metrics. Refuse partial, duplicate or malformed input."""
    try:
        return _run(name)
    except (OSError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError):
        raise ValueError("invalid scene evidence") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    tag = parser.parse_args().name
    try:
        report = audit(tag)
    except ValueError:
        parser.error("invalid or incomplete scene evidence")
    save_json(_folder(tag, "scenes") / "scene-audit.json", report)
    for mode, detail in report["modes"].items():
        print(mode, detail["summary"])
