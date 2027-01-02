"""Read-only E01/E03/E04/F01 audit in the pinned speech environment.

python -m tools.audit_frontend [--stt stt-YYYYMMDD-HHMMSS] [--stream stream-YYYYMMDD-HHMMSS]
Writes only a redacted JSON report to stdout. No inference, media devices or services.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import re
import wave
from importlib import metadata
from itertools import pairwise
from statistics import median
from zipfile import ZipFile

from aisounds.paths import BREEZE, CHECKS, HOST, LLAMA, LOGS, REPO, RUNTIME
from aisounds.sound import metrics, pcm_from_wav
from tools.audit_phase1 import Gap, load, need, number, resources, unique
from tools.corpus import corpus

STT = "stt-20270101-004929"
STREAM = "stream-20270101-010650"
RTC = "rtc-20270101-003223"
PACKAGES = (
    "aiohttp",
    "aiortc",
    "aioice",
    "av",
    "pylibsrtp",
    "livekit",
    "livekit-api",
    "livekit-protocol",
    "livekit-local-inference",
    "onnxruntime",
    "sherpa-onnx",
    "sherpa-onnx-core",
    "numpy",
    "soxr",
    "pypinyin",
)


def _source(module):
    return ast.unparse(ast.parse((REPO / "aisounds" / (module + ".py")).read_text("utf-8-sig")))


def _records(tag, kind):
    need(isinstance(tag, str) and re.fullmatch(kind + r"-[0-9]{8}-[0-9]{6}", tag), "invalid_run")
    directory = CHECKS / tag
    result = load(directory / "result.json")
    need(result["rows"] == load(directory / "progress.json"), "progress_disagrees")
    return result


def _versions():
    text = (REPO / "requirements-windows.txt").read_text("utf-8-sig")
    pins = unique(re.findall(r"^([a-z0-9-]+)==([0-9]+(?:\.[0-9]+)*)$", text, flags=re.MULTILINE))
    need(all(name in pins for name in PACKAGES), "missing_version_pin")
    actual = {name: metadata.version(name) for name in PACKAGES}
    need(all(version == pins[name] for name, version in actual.items()), "installed_version_differs")
    return actual


def _installed_binary(binary, pattern, diagnostic=False):
    """Compare the current executable with the pinned archive without opening a process."""
    matches = [
        (m, entry)
        for entry in load(REPO / "tools/assets.json")
        if (m := re.fullmatch(pattern, entry["file"]))
    ]
    need(len(matches) == 1, "binary_manifest")
    match, entry = matches[0]
    need(bool(entry.get("diagnostic")) == diagnostic, "binary_role")
    archive = RUNTIME / entry["file"]
    need(archive.resolve() == archive and binary.resolve() == binary, "redirected_asset")
    member_name = binary.relative_to(RUNTIME / entry["extract"]).as_posix()
    with archive.open("rb") as source:
        need(hashlib.file_digest(source, "sha256").hexdigest() == entry["sha256"], "binary_archive")
    with ZipFile(archive) as z, z.open(member_name) as member, binary.open("rb") as local:
        need(
            hashlib.file_digest(member, "sha256").digest() == hashlib.file_digest(local, "sha256").digest(),
            "installed_binary_differs",
        )
    return match.group(1)


def _diagnostic_server():
    """LiveKit Server is an optional lab diagnostic, not the product media path."""
    from aisounds.room import SERVER

    if not SERVER.is_file():
        return None
    config = _source("room")
    need(
        all(
            fragment in config
            for fragment in (
                "'bind_addresses': [HOST]",
                "'node_ip': HOST",
                "'use_external_ip': False",
                "'127.0.0.1/32'",
                "'stun_servers': [f'{HOST}:",
                "'turn': {'enabled': False}",
            )
        ),
        "diagnostic_loopback_policy",
    )
    return _installed_binary(SERVER, r"downloads/livekit_([0-9.]+)_windows_amd64\.zip", diagnostic=True)


def _loopback():
    from types import SimpleNamespace as NS

    from aisounds import rtc

    need(HOST == "127.0.0.1", "listener_not_loopback")
    # Exercise SDP and ICE policy with in-memory transports, without opening sockets.
    sdp = (
        "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendrecv\r\na=rtpmap:111 opus/48000/2\r\n"
        "a=candidate:1 1 UDP 1 192.0.2.1 5000 typ host\r\na=remote-candidates:1 192.0.2.1 5000\r\n"
        "a=end-of-candidates\r\n"
    )
    sanitized = rtc.local_offer(sdp)
    need("candidate" not in sanitized and "opus/48000" in sanitized, "remote_candidates_retained")
    allowed = [HOST, "192.168.1.2"]
    conn = NS(
        stun_server=None,
        turn_server=None,
        get_component_candidates=lambda **kw: kw["addresses"],
        request_received=lambda *args: True,
    )
    ice = NS(iceGatherer=NS(_connection=conn))
    tx = NS(receiver=NS(transport=NS(transport=ice)))
    rtc.restrict_local(tx, allowed)
    need(
        conn.get_component_candidates(1, ["192.0.2.1"]) == allowed
        and not conn.request_received(None, ("192.0.2.1", 9), None),
        "local_component_policy",
    )
    need(
        not rtc.local_answer(sdp, allowed) and rtc.local_answer(sdp.replace("192.0.2.1", HOST), allowed),
        "local_candidate_filter",
    )
    pair = NS(
        local_addr=(HOST, 9),
        remote_addr=(allowed[1], 10),
        local_candidate=NS(type="host"),
        remote_candidate=NS(type="prflx"),
    )
    conn._nominated = {1: pair}
    need(rtc.selected_pair(conn, allowed), "local_pair_rejected")
    pair.remote_addr = ("192.168.1.3", 10)
    need(not rtc.selected_pair(conn, allowed), "nonlocal_pair_accepted")
    checks = {
        "rtc": (
            "RTCConfiguration(iceServers=[])",
            "restrict_local(tx[0], allowed)",
            "conn.stun_server or conn.turn_server",
            "sdp=local_offer(sdp)",
            "local_answer(result, self.allowed)",
            "self.pair = selected_pair(self.ice, self.allowed)",
            "self.out.authorized = self.connected",
        ),
        "dialogue": ("BrowserPeer(self.receive)",),
        "server": ("listener.bind((HOST, port))",),
        "gateway": ("request.remote != HOST", "trust_env=False"),
        "engines": ("addr != HOST", "verify_port_owner, self.pid, self.ports", "'--host', HOST"),
        "turns": ("from livekit.local_inference import EOT", "CPUExecutionProvider"),
        "listening": ("self.turn = EndDetector()", "self.vad = Silero()"),
    }
    for module, required in checks.items():
        code = _source(module)
        need(all(fragment in code for fragment in required), "local_component_policy")
    for module in ("listening", "dialogue", "recognition", "turns"):
        need(
            not re.search(r"(?:https?|wss?)://|ClientSession\(|requests\.", _source(module)),
            "review_external_speech_route",
        )
    browser = (REPO / "web/app.js").read_text("utf-8-sig")
    need(
        re.search(r"new RTCPeerConnection\(\{\s*iceServers:\s*\[\]\s*\}\)", browser)
        and not re.search(r"""['"](?:stun|turn)s?:""", browser, re.IGNORECASE),
        "external_browser_ice",
    )
    progress = load(CHECKS / RTC / "progress.json")
    result = load(CHECKS / RTC / "result.json")
    need(result["physical"] is False and progress and result["final"] == progress[-1], "rtc_record")
    need(
        all(number(a["elapsed"]) < number(b["elapsed"]) for a, b in pairwise(progress)), "rtc_sample_order"
    )
    need(
        all(
            x["server"]["local_only"] is True
            and x["browser"]["pair"] == "succeeded"
            and x["browser"]["rtc"] == "connected"
            and x["browser"]["codec"].lower() == "audio/opus"
            for x in progress
        ),
        "rtc_path_not_confirmed",
    )
    return len(progress)


def _components():
    from aisounds import llm

    cfg = llm.load_config()
    external = cfg.provider != "local" and not llm.is_local_url(cfg.base_url)
    return {
        "dialogue_model": "external" if external else "local",
        "versions": _versions(),
        "transport": "aiortc Opus",
        "local_peer_samples": _loopback(),
        "external_ice_servers": False,
        "turn_detector": "LiveKit local inference EOT",
        "cloud_interruption": False,
        "setup_network": "Provisioning can download pinned packages and assets",
        "runtime_links": "Loopback gateway, on-host WebRTC",
        "livekit_server_diagnostic_only": _diagnostic_server(),
        "fallback": "local reading mode",
        "scope": "Current pins and source controls plus recorded loopback peer stats. No packet capture.",
    }


def _phone_error(reference, hypothesis):
    from tools.inspect_audio import distance, tokens

    source = tokens(reference)
    need(source, "empty_phonetic_reference")
    return round(distance(source, tokens(hypothesis)) / len(source), 4)


def _samples(record, tag):
    peaks = resources(record, tag)
    samples = [
        json.loads(line, object_pairs_hook=unique)
        for line in (LOGS / (tag + ".jsonl")).read_text("utf-8-sig").splitlines()
    ]
    need(peaks["distinct_pids"] == 1 and len(samples) > 1 and not peaks["pdh_warning"], "resource_coverage")
    return {
        "samples": len(samples),
        "sample_interval_median_ms": round(1000 * median(b["t"] - a["t"] for a, b in pairwise(samples)), 2),
        "cpu_peak_cores": round(
            max(number(s["cpu_percent"]) for s in samples if "cpu_percent" in s) / 100, 2
        ),
        "process_rss_peak_mib": peaks["peak_rss_mib"],
        "process_gpu_peak_mib": peaks["peak_pid_dedicated_mib"],
        "system_gpu_peak_mib": peaks["peak_total_mib"],
        "system_gpu_peak_percent": max(number(s["gpu_percent"]) for s in samples if "gpu_percent" in s),
    }


def _stt_data(tag):
    data = _records(tag, "stt")
    expected = corpus()
    need([row["key"] for row in data["rows"]] == list(expected), "stt_coverage")
    need(all(row["source"] == expected[row["key"]][0] for row in data["rows"]), "corpus_mismatch")
    return data


def _recognition(tag):
    data = _stt_data(tag)
    rows, saved = data["rows"], data["summary"]
    need(_source("recognition").count("provider='cpu'") == 2, "recognizer_provider")
    for row in rows:
        need(row["partial"] and row["stream_end"].strip() and row["final"].strip(), "missing_transcript")
        previous, last = 0, None
        for stamp, text in row["partial"]:
            need(
                number(stamp) > previous and stamp % 100 == 0 and text.strip() and text != last,
                "invalid_partial",
            )
            previous, last = stamp, text
        for field, metric in (("stream_end", "partial_phone_error"), ("final", "final_phone_error")):
            need(_phone_error(row["source"], row[field]) == number(row[metric]), "recognition_error_rate")
    summary = {
        "partials": sum(bool(r["partial"]) for r in rows),
        "finals": sum(bool(r["final"]) for r in rows),
        "stream_rtf_median": median(number(r["stream_rtf"]) for r in rows),
        "final_ms_median": median(number(r["final_ms"]) for r in rows),
        "stream_phone_error_mean": round(sum(r["partial_phone_error"] for r in rows) / len(rows), 4),
        "final_phone_error_mean": round(sum(r["final_phone_error"] for r in rows) / len(rows), 4),
    }
    need(all(saved[k] == v for k, v in summary.items()), "recognition_summary")
    peaks = _samples(saved, tag)
    need(peaks["cpu_peak_cores"] == saved["cpu_peak_cores"], "cpu_peak_mismatch")
    summary["final_ms_median"] = round(summary["final_ms_median"], 4)
    return {
        **summary,
        "rows": len(rows),
        "partial_updates": sum(len(r["partial"]) for r in rows),
        "first_partial_input_ms_median": median(r["partial"][0][0] for r in rows),
        "recognizers": "CPU streaming Zipformer and final SenseVoice",
        "error_metric": "Mean per-utterance edit rate on normalized toneless pinyin",
        "scope": "Recorded synthetic transcripts. Partial timestamps are input positions at 100 ms steps.",
        "resources": peaks,
    }


def _compare_trials(trials, threshold):
    methods = [
        ("VAD 240", 240, None),
        ("VAD 540", 540, None),
        ("VAD 850", 850, None),
        ("v1-mini low", 240, 0.20),
        ("v1-mini zh", 240, threshold),
        ("v1-mini strict", 240, 0.44),
        ("v1-mini high", 240, 0.58),
        ("v1-mini conservative", 240, 0.81),
    ]
    results = []
    for method, silence, cutoff in methods:
        early = 0
        waits = []
        for t in trials:
            wait = 850 if cutoff is not None and t["prob"] < cutoff else silence
            if t["label"] == "interior":
                early += int(t["detected"] and t["vad_silence_ms"] >= wait)
            else:
                waits.append(wait)
        results.append(
            {
                "method": method,
                "threshold": cutoff,
                "pauses": len(waits),
                "premature": early,
                "slow_ends": sum(t >= 850 for t in waits),
                "median_end_ms": median(waits),
            }
        )
    return results


def _turns(tag):
    # Reading the immutable metadata constant does not construct an EOT model.
    from livekit.local_inference import EOT_THRESHOLDS

    data = _stt_data(tag)
    trials = []
    for row in data["rows"]:
        pair = row.get("trials", [])
        if not row["key"].startswith("R"):
            need(not pair, "unexpected_turn_trials")
            continue
        need([t["label"] for t in pair] == ["interior", "final"], "missing_turn_pair")
        need(0 < number(pair[0]["at_ms"]) < number(pair[1]["at_ms"]), "turn_position")
        for t in pair:
            need(
                t["detected"] is True
                and number(t["prob"]) <= 1
                and number(t["ms"]) > 0
                and number(t["vad_silence_ms"]) % 20 == 0
                and t["at_ms"] % 20 == 0,
                "turn_observation",
            )
        trials.extend(pair)
    need(len(trials) == 20, "turn_coverage")
    elapsed = median(t["ms"] for t in trials)
    need(elapsed == data["summary"]["detector_median_ms"], "turn_latency")
    comparison = _compare_trials(trials, float(EOT_THRESHOLDS["zh"]))
    need(comparison == data["comparison"], "turn_comparison")

    def rank(r):
        return r["premature"], r["slow_ends"], r["median_end_ms"]

    match = re.search(r"return 240 if score >= ([0-9.]+) else 850", _source("turns"))
    need(match and "s.wait = endpoint_ms(" in _source("listening"), "operating_point_missing")
    selected = next((r for r in comparison if r["threshold"] == float(match.group(1))), None)
    need(selected and rank(selected) == min(map(rank, comparison)), "operating_point_differs")
    return {
        "comparison": comparison,
        "selected": selected,
        "detector_ms_median": round(elapsed, 3),
        "selection": "Fewest premature cuts, then fewest long waits on development data",
        "scope": "Ten synthetic Mandarin pause and end pairs. Deployed timing also uses text rules.",
    }


def _time_stats(values):
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50": round(median(ordered), 2),
        "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 2),
    }


def _timeline(row):
    marks = row["metrics"]
    # The model can finish either before or after first PCM. Do not order those two clocks.
    sequences = (
        ("tts_ready", "llm_first", "tts_text", "first_clause", "tts_end_sent"),
        ("llm_first", "llm_end", "tts_end_sent", "tts_done", "socket_closed"),
        ("tts_text", "tts_speaking", "tts_first", "tts_done"),
    )
    for seq in sequences:
        need(all(number(marks[a]) <= number(marks[b]) for a, b in pairwise(seq)), "stream_event_order")
    early = {
        "early_text": marks["tts_text"] < marks["llm_end"],
        "early_audio": marks["tts_first"] < marks["llm_end"],
        "early_clause": marks["first_clause"] < marks["llm_end"],
    }
    need(
        row["early_audio"] is early["early_audio"] and row["early_text"] is early["early_text"],
        "early_marker_disagrees",
    )
    start, end = "test_backpressure_start", "test_backpressure_end"
    if row["paced"]:
        need(
            marks["first_clause"] <= number(marks[start]) < number(marks[end]) <= marks["llm_end"],
            "invalid_pacing_window",
        )
        early["pause_ms"] = round(marks[end] - marks[start], 2)
        early["during_pause"] = marks[start] <= marks["tts_first"] < marks[end]
    else:
        need(start not in marks and end not in marks, "paced_data_in_live_group")
    playback = row["playback"]
    need(
        playback["prebuffer_ms"] == 120
        and marks["tts_first"] <= number(playback["play_ms"]) <= marks["tts_done"]
        and type(playback["gaps"]) is int
        and number(playback["gaps"]) >= 0
        and number(playback["gap_ms"]) >= 0,
        "invalid_playback_summary",
    )
    return early


def _audio(folder, row, i):
    name = f"answer-{i}.wav"
    path = folder / name
    need(row["file"] == name and path.resolve() == path, "unexpected_audio_member")
    payload = path.read_bytes()
    try:
        signal = metrics(pcm_from_wav(payload))
    except (ValueError, wave.Error, EOFError):
        raise Gap("invalid_pcm_wave") from None
    need(signal == row["signal"] and signal["signal_ok"], "waveform_or_signal_mismatch")
    need(
        row["answer"].strip()
        and row["recognized"].strip()
        and type(row["tokens"]) is int
        and row["tokens"] > 0,
        "empty_stream_result",
    )
    rate = _phone_error(row["answer"], row["recognized"])
    need(rate == number(row["phone_error"]) and rate < 0.35, "stream_transcript_error")
    return hashlib.sha256(payload).digest()


def _stream(tag):
    data = _records(tag, "stream")
    rows = data["rows"]
    code = _source("brain")
    need(
        all(
            part in code
            for part in (
                "'stream': True",
                "'flush' if force else 'text'",
                "asyncio.create_task(feed_tokens(",
                "native = await up.connect(",
                "clock.mark('first_clause')",
            )
        ),
        "stream_implementation_differs",
    )
    tree = ast.parse((REPO / "tools/stream_check.py").read_text("utf-8-sig"))
    prompts = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "INPUTS"
    )
    need(len(rows) == 6 and [r["prompt"] for r in rows] == prompts, "stream_coverage")
    requests, audio, timings = set(), set(), []
    for i, row in enumerate(rows, 1):
        need(
            row["index"] == i and row["paced"] is (i == len(rows)) and row["source"] == "Qwen2.5 1.5B",
            "stream_grouping",
        )
        need(isinstance(row["request_id"], str) and row["request_id"].strip(), "missing_request")
        requests.add(row["request_id"])
        audio.add(_audio(CHECKS / tag, row, i))
        timings.append(_timeline(row))
    need(len(requests) == len(audio) == len(rows), "duplicate_stream_evidence")
    live, paced = timings[:-1], timings[-1]
    counts = {
        "unpaced": len(live),
        **{"unpaced_" + k: sum(t[k] for t in live) for k in ("early_text", "early_audio", "early_clause")},
    }
    need(
        all(data[k] == counts[k] for k in ("unpaced", "unpaced_early_text", "unpaced_early_audio")),
        "stream_count_mismatch",
    )
    need(
        counts["unpaced_early_text"] > 0
        and counts["unpaced_early_clause"] > 0
        and paced["early_audio"]
        and data["passed"] is True,
        "streaming_not_demonstrated",
    )
    marks = [r["metrics"] for r in rows[:-1]]
    return {
        **counts,
        "pathway": "Qwen2.5 1.5B to Breeze native WebSocket text, flush and end",
        "installed_versions": {
            "Breeze": _installed_binary(
                BREEZE / "breeze-server.exe", r"downloads/breeze-tts-2-v([0-9.]+)-windows-x64-vulkan\.zip"
            ),
            "llama.cpp": _installed_binary(
                LLAMA / "llama-server.exe", r"downloads/llama-(b[0-9]+)-bin-win-vulkan-x64\.zip"
            ),
        },
        "valid_mono_pcm16_24khz": len(audio),
        "unpaced_ms": {
            k: _time_stats(m[k] for m in marks)
            for k in ("llm_first", "tts_text", "first_clause", "tts_first")
        },
        "unpaced_clause_to_pcm_ms": _time_stats(m["tts_first"] - m["first_clause"] for m in marks),
        "paced_probe": {**paced, "first_pcm_ms": rows[-1]["metrics"]["tts_first"]},
        "max_phone_error": max(r["phone_error"] for r in rows),
        "recorded_playback_gaps": sum(r["playback"]["gaps"] for r in rows),
        "tts_resources": _samples(data, tag),
        "scope": "First PCM from request start, not audible latency. No raw per-flush or chunk trace.",
    }


def audit(stt=STT, stream=STREAM):
    """Evaluate each group independently. Only fixed diagnostics and derived fields leave the audit."""
    checks = {
        "E01": _components,
        "E03": lambda: _recognition(stt),
        "E04": lambda: _turns(stt),
        "F01": lambda: _stream(stream),
    }
    results = {}
    for name, run in checks.items():
        try:
            results[name] = {"passed": True, **run()}
        except Gap as exc:
            results[name] = {"passed": False, "reason": str(exc)}
        except (ImportError, metadata.PackageNotFoundError):
            results[name] = {"passed": False, "reason": "missing_dependency"}
        except FileNotFoundError:
            results[name] = {"passed": False, "reason": "missing_evidence"}
        except KeyError:
            results[name] = {"passed": False, "reason": "missing_field"}
        except json.JSONDecodeError:
            results[name] = {"passed": False, "reason": "invalid_json"}
        except Exception:  # noqa: BLE001 - raw exception text may contain a prompt or private path
            results[name] = {"passed": False, "reason": "invalid_or_unreadable_evidence"}
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stt", default=STT)
    parser.add_argument("--stream", default=STREAM)
    args = parser.parse_args()
    report = audit(args.stt, args.stream)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    raise SystemExit(0 if all(result["passed"] for result in report.values()) else 1)
