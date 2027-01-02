"""Read-only verification of the first local release. No model, device or server is started.

Run from the project root with the speech environment:
    python -m tools.audit_phase1 [--gateway gateway-YYYYMMDD-HHMMSS]

Only the redacted checks/phase1-audit.json is replaced. Existing raw evidence
is never rebuilt. A nonzero exit means to inspect the listed task IDs and
repeat those checks before signing off. Import audit() for an in-memory report.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
from collections import Counter
from hashlib import sha256
from itertools import pairwise
from statistics import mean

from aisounds.paths import (
    CHECKS,
    HOST,
    LOGS,
    OUTPUT,
    PRIVATE,
    RATE,
    REPO,
    RUNTIME,
    VOICE,
    VOICES,
    save_json,
)
from aisounds.sound import metrics, pcm_from_wav
from tools.audit_dual import compare
from tools.benchmark import COMPARE, SMOKE, playback, summarize
from tools.corpus import FROZEN, corpus
from tools.fetch import digest
from tools.provision import unpack

RUNS = {
    "smoke": "smoke-20261231-235719-2220",
    "tune": "tune-20261231-235838-89f1",
    "regression": "regression-20270101-000212-8cb3",
    "dsh": "dsh-e2e-20270101-002726",
    "dual": "dual-20270101-002920",
}
GATEWAY = re.compile(r"gateway-[0-9]{8}-[0-9]{6}")
ZIP = "downloads/breeze-tts-2-v0.1.7-windows-x64-vulkan.zip"
MODEL = "models/breeze-tts-2-q6_k.gguf"
LICENSE = "licenses/BreezeBlue.txt"
SCORES = ("clarity", "identity", "prosody")


class Gap(ValueError):
    """Only fixed reason codes are safe for the exported report."""


def need(condition, code):
    if not condition:
        raise Gap(code)


def number(value, minimum=0):
    need(type(value) in (float, int) and math.isfinite(value) and value >= minimum, "invalid_number")
    return value


def exact(rows, expected):
    """A set alone misses duplicates, especially when a run is partially repeated."""
    need(Counter(rows) == Counter(list(expected)), "coverage_mismatch")


def unique(pairs):
    obj = dict(pairs)
    need(len(obj) == len(pairs), "duplicate_json_key")
    return obj


def load(path):
    need(path.resolve() == path, "evidence_redirected")
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def waveform(path, checksum=None):
    need(path.resolve() == path, "audio_redirected")
    blob = path.read_bytes()
    if checksum is not None:
        need(sha256(blob).hexdigest() == checksum, "wav_hash")
    pcm = pcm_from_wav(blob)
    need(metrics(pcm)["signal_ok"], "invalid_audio")
    return pcm


def resources(record, tag):
    """Recompute displayed peaks from the saved 200 ms samples."""
    path = LOGS / (tag + ".jsonl")
    need(path.resolve() == path, "evidence_redirected")
    samples = [
        json.loads(line, object_pairs_hook=unique)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
    ]
    saved = record["resources"]
    need(len(samples) == saved["samples"] and samples, "missing_samples")
    need(all(number(a["t"]) < number(b["t"]) for a, b in pairwise(samples)), "sample_order")
    warnings = sum(bool(s.get("pdh_error")) for s in samples)
    need(bool(warnings) == bool(saved["pdh_error"]), "pdh_status")
    pids = {s["pid"] for s in samples if s["pid"]}
    if "pids" in record:
        need(pids == set(record["pids"]), "monitor_processes")
    result = {
        "samples": len(samples),
        "pdh_warning": bool(warnings),
        "pdh_warnings": warnings,
        "distinct_pids": len(pids),
    }
    for name, field, op in [
        ("peak_total_mib", "used_mib", max),
        ("min_free_mib", "free_mib", min),
        ("peak_pid_dedicated_mib", "pid_dedicated_mib", max),
        ("peak_rss_mib", "rss_mib", max),
        ("peak_temp_c", "temp_c", max),
        ("min_ram_free_mib", "ram_free_mib", min),
    ]:
        actual = op(number(s[field]) for s in samples if field in s)
        need(actual == saved[name], "resource_mismatch")
        result[name] = actual
    return result


def engine_trace(name, starts):
    path = LOGS / name
    need(path.resolve() == path, "evidence_redirected")
    text = path.read_text(encoding="utf-8-sig", errors="replace").lower()
    need(
        text.count("listening") == starts
        and text.count("127.0.0.1") >= starts
        and "0.0.0.0" not in text
        and "vulkan" in text,
        "engine_listeners",
    )
    need(not re.search(r"out of (?:device )?memory|\boom\b|failed to allocate", text), "engine_oom")


def roots():
    saved = load(CHECKS / "a01.json")
    roots = (REPO, PRIVATE, RUNTIME)
    need(
        all(p.is_dir() for p in roots)
        and all(not p.is_relative_to(q) for p in roots for q in roots if p is not q),
        "overlapping_roots",
    )
    need(saved["privateProtected"] is True and saved["privateRules"] == 1, "acl_snapshot")
    need(os.name == "nt", "windows_acl_unavailable")
    import win32api
    import win32security as sec

    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), sec.TOKEN_QUERY)
    try:
        account = sec.GetTokenInformation(token, sec.TokenUser)[0]
    finally:
        token.Close()
    paths = [PRIVATE, VOICES, PRIVATE / "config", PRIVATE / "licenses", OUTPUT, LOGS, CHECKS]
    for path in paths:
        need(path.resolve() == path and path.is_dir(), "private_path")
        sd = sec.GetFileSecurity(str(path), sec.DACL_SECURITY_INFORMATION)
        acl = sd.GetSecurityDescriptorDacl()
        need(acl is not None and acl.GetAceCount() == 1, "acl_count")
        (kind, _), mask, sid = acl.GetAce(0)
        need(kind == sec.ACCESS_ALLOWED_ACE_TYPE and sid == account and mask == 0x1F01FF, "acl_account")
        if path == PRIVATE:
            need(sd.GetSecurityDescriptorControl()[0] & 0x1000, "acl_inheritance")
    return {"roots_separate": True, "acl_directories": len(paths), "current_account_only": True}


def pinned(relative, root):
    (row,) = [x for x in load(REPO / "tools/assets.json") if x["file"] == relative]
    path = root / relative
    need(
        path.resolve() == path and path.stat().st_size == row["size"] and digest(path) == row["sha256"],
        "asset_mismatch",
    )
    return path


def license_record():
    return load(PRIVATE / "licenses/qinghe.json")


def reference():
    a = load(CHECKS / "a02.json")
    v = license_record()
    need(
        a["source"] == "local text design"
        and v["source"].startswith("Breeze-TTS-2.cpp v0.1.7 Voice Design")
        and v["voice_id"] == a["voice_id"] == VOICE
        and v["language"] == "zh-CN",
        "voice_source",
    )
    need(
        v["allowed"] == "本机个人非商用测试"
        and all(v[k] is False for k in ("real_person", "publish", "training")),
        "voice_scope",
    )
    need(digest(pinned(LICENSE, PRIVATE)) == v["license_sha256"], "license_hash")
    ref = v["reference"]
    need(
        a["seed"] == ref["seed"] == 2027 and ref == load(VOICES / "ref/design-2027.json"),
        "reference_identity",
    )
    path = VOICES / "ref/design-2027.wav"
    need(VOICES / v["reference_file"] == path, "reference_identity")
    pcm = waveform(path, ref["sha256"])
    seconds = len(pcm) / (RATE * 2)
    need(5 <= seconds <= 10 and seconds == a["seconds"] == ref["duration_s"], "reference_duration")
    need(
        ref["text"].strip() and ref["text"] == (VOICES / "qinghe.txt").read_text(encoding="utf8"),
        "reference_text",
    )
    return {
        "synthetic": True,
        "duration_s": seconds,
        "text_matches_record": True,
        "license_hash_ok": True,
        "local_noncommercial_only": True,
    }


def assets():
    model = pinned(MODEL, RUNTIME)
    archive = pinned(ZIP, RUNTIME)
    extracted = unpack(archive, RUNTIME / "engines/breeze-0.1.7", verify=True)
    return {
        "version": "0.1.7",
        "quantization": "Q6_K",
        "model_bytes": model.stat().st_size,
        "archive_bytes": archive.stat().st_size,
        "extracted_verified": extracted,
    }


def encoded():
    v = license_record()
    wav_id = VOICES / "qinghe.breeze"
    need(
        wav_id.resolve() == wav_id and wav_id.stat().st_size > 100 and digest(wav_id) == v["voice_sha256"],
        "voice_hash",
    )
    need(
        v["model_file"] == MODEL.split("/")[-1] and v["resources"] == load(CHECKS / "a02.json")["encode"],
        "voice_model",
    )
    need(HOST == "127.0.0.1" and any("Vulkan" in s for s in v["gpu_report"]), "voice_backend")
    stats = resources(v, "encode-design-2027")
    need(stats["peak_pid_dedicated_mib"] > 0, "missing_gpu_peak")
    return {"backend": "Vulkan", "encoded_voice_hash_ok": True, "resources": stats}


def validate_clip(folder, row, prompts):
    k, i, cfg = row["key"], row["round"], row["cfg"]
    name = f"{k}-r{i}-c{cfg}.wav"
    need(row["file"] == name and row["text"] == prompts[k][0] and row["seed"] == 42, "clip_identity")
    pcm = waveform(folder / name, row["sha256"])
    measure = metrics(pcm)
    need(all(row[x] == v for x, v in measure.items()), "clip_metrics")
    chunks = [(number(t) / 1000, number(n, 1)) for t, n in row["chunks"]]
    need(
        chunks
        and sum(n for _, n in chunks) == len(pcm)
        and row["chunks"][0][0] == row["first_ms"]
        and all(a[0] <= b[0] for a, b in pairwise(chunks)),
        "stream_timeline",
    )
    replay = playback(chunks, 240)
    need(all(row[x] == v for x, v in replay.items()), "playback_mismatch")
    end = number(row["request_ms"])
    need(
        end >= row["chunks"][-1][0]
        and abs(end / 1000 / measure["duration_s"] - number(row["rtf"])) <= 0.00006,
        "rtf_mismatch",
    )


def blind(folder, warm, prompts):
    mapping = load(folder / "reveal.json")
    ballot = load(folder / "review-assistant.json")
    report = load(folder / "revealed-assistant.json")
    codes = [f"Q{i + 1:02}" for i in range(30)]
    need(
        ballot["source"] == "assistant" and ballot["frozen"] is True and ballot["run"] == folder.name,
        "review_incomplete",
    )
    exact(mapping.keys(), codes)
    exact(ballot["records"].keys(), codes)
    exact((r["key"] for r in mapping.values()), prompts)
    raw = {r["key"]: r for r in warm if r["round"] == 1}
    # Presentation order follows the numbered blind clips, not JSON field order.
    need([mapping[code]["key"] for code in codes] != list(raw), "unshuffled_review")
    rows = []
    for code in codes:
        m, score = mapping[code], ballot["records"][code]
        k = m["key"]
        need(
            all(raw[k][item] == m[item] for item in ("file", "sha256")) and m["sha256"] == score["sha256"],
            "review_identity",
        )
        waveform(folder / "blind" / (code + ".wav"), m["sha256"])
        ratings = [score[field] for field in SCORES]
        need(
            all(type(n) is int and 1 <= n <= 5 for n in ratings) and type(score["critical_error"]) is bool,
            "rating_range",
        )
        need(score["usable"] is (not score["critical_error"] and min(ratings) >= 4), "score_mismatch")
        rows.append({**score, "key": k, "code": code, "expected": prompts[k][0]})
    rows.sort(key=lambda r: list(prompts).index(r["key"]))
    result = {
        "source": "assistant",
        "n": len(rows),
        "usable": sum(r["usable"] for r in rows),
        "critical_errors": [r["key"] for r in rows if r["critical_error"]],
        "flagged": [r["key"] for r in rows if not r["usable"]],
        "averages": {k: round(mean(r[k] for r in rows), 2) for k in SCORES},
    }
    need(report == {"rows": rows, "summary": result}, "review_reveal")
    need(result["usable"] >= 27 and not result["critical_errors"], "review_threshold")
    return result


def benchmark(kind):
    tag = RUNS[kind]
    folder = CHECKS / tag
    run = load(folder / "result.json")
    prompts = corpus()
    keys = {"smoke": SMOKE, "tune": COMPARE, "regression": list(prompts)}[kind]
    configs = [1, 2] if kind == "tune" else [1]
    rounds = 3 if kind == "regression" else 1
    need(
        run["run"] == tag
        and run["corpus_sha256"] == FROZEN
        and run["voice_sha256"] == license_record()["voice_sha256"]
        and run["version"] == "Breeze-TTS-2.cpp v0.1.7"
        and run["model"] == MODEL.split("/")[-1]
        and run["normalizer"] == ("zh-2" if kind == "regression" else "zh-1"),
        "run_identity",
    )
    need(
        run["completed"] is True and run["oom_in_log"] is False and run["prebuffer_ms"] == 240, "run_status"
    )
    warm, cold = run["warm"], run["cold"]
    for rows, bank, direction in [(warm, keys, 1), (cold, ["N01"], -1)]:
        exact(
            ((r["key"], r["cfg"], r["round"]) for r in rows),
            ((k, c, direction * i) for c in configs for i in range(1, rounds + 1) for k in bank),
        )
        for row in rows:
            validate_clip(folder, row, prompts)
    for r in cold:
        need(r["from_launch_ms"] == round(number(r["startup_s"]) * 1000 + r["first_ms"], 2), "cold_launch")
    cfg = {str(c): summarize([r for r in warm if r["cfg"] == c]) for c in configs}
    need(cfg == run["summary"], "warm_summary")
    for values in cfg.values():
        for value in values.values():
            number(value)
    stats = resources(run, tag)
    expected_starts = len(cold) + (kind == "tune")
    need(stats["distinct_pids"] == expected_starts, "cold_start_count")
    engine_trace(tag + "-tts.log", expected_starts)
    asr = load(folder / "asr-2025-09-09.json")["rows"]
    exact(((r["key"], r["file"]) for r in asr), ((r["key"], r["file"]) for r in warm))
    result = {
        "cold_first_ms": [r["from_launch_ms"] for r in cold],
        "warm_cfg": cfg,
        "resources": stats,
        "prebuffer_ms": 240,
        "oom": False,
        "asr_guard_flags": sum(bool(r["check_manually"]) for r in asr),
        "asr_flagged_keys": sorted(r["key"] for r in asr if r["check_manually"]),
        "asr_end_mismatches": sorted(r["key"] for r in asr if not r["boundary_match"]),
    }
    if kind == "smoke":
        need(
            stats["min_free_mib"] >= 1024
            and cfg["1"]["min_trailing_ms"] > 0
            and not result["asr_guard_flags"]
            and not result["asr_end_mismatches"],
            "smoke_gate",
        )
    elif kind == "tune":
        http, ws = run["cancellation"]["http_disconnect"], run["cancellation"]["ws"]
        wake = run["wake"]
        need(
            ws["cancel_status"] == "cancelled"
            and ws["signal_ok"] is True
            and wake["released"] is True
            and wake["new_pid"] is True,
            "engine_cancel_wake",
        )
        need(wake["clip"]["key"] == "wake", "engine_wake_clip")
        validate_clip(folder, wake["clip"], {"wake": prompts["N08"]})
        result.update(
            http_slot_ms=number(http["accepted_probe_sent_ms"]),
            ws_ack_ms=number(ws["ack_ms"]),
            ws_next_audio_ms=number(ws["new_audio_ms"]),
            wake_s=number(wake["start_s"]),
        )
    else:
        gate = cfg["1"]
        need(gate["rtf_median"] <= 0.8 and gate["gaps"] == 0 and gate["valid"] == 90, "regression_gate")
        result["review"] = blind(folder, warm, prompts)
        result["first_chunk_target"] = gate["first_p95_ms"] <= 500
        result["vram_target"] = stats["min_free_mib"] >= 1024
    return result


def protocol():
    review = (REPO / "docs/archive/07-agent-integrations.md").read_text(encoding="utf8")
    need(
        all(k in review for k in ["HachiMic", "jingjing-voice-plugins", "cancel", "WebSocket", "CLI"]),
        "integration_references",
    )
    for name in ["hachimic-video-BV1AfUszSEzB.md", "jingjing-voice-BV1Uh2wzXEVF.md"]:
        need((REPO / "research" / name).stat().st_size > 0, "integration_notes")
    help_text = (RUNTIME / "sources/server-help.txt").read_text(encoding="utf-8-sig")
    need(
        all(k in help_text for k in ("--host", "--ws-port", "--voices-dir"))
        and "--idle-unload" not in help_text,
        "native_options",
    )
    return {
        "community_notes": 2,
        "native_help_cross_checked": True,
        "idle_unload": "gateway",
        "scope": "documentation_and_installed_options_only",
    }


def expected_statuses():
    groups = [
        ("GET", "health", [401, 403, 403]),
        ("GET", "voices", [401, 400]),
        ("POST", "voices", [405]),
        ("DELETE", "voices/qinghe", [404]),
        ("GET", "voices/qinghe", [404]),
        ("POST", "load", [404]),
        ("POST", "unload", [404]),
        ("POST", "audio/speech", [404]),
        ("POST", "invite", [403]),
        ("POST", "speak", [403, 422, 422, 422, 400, 415, 413, 204]),
        ("GET", "dialogue", [404]),
        ("GET", "assessment", [401, 404]),
    ]
    return [(verb, "/v1/" + path, code) for verb, path, codes in groups for code in codes]


def gateway_record(tag):
    need(isinstance(tag, str) and GATEWAY.fullmatch(tag), "missing_gateway")
    return load(CHECKS / tag / "result.json")


def gateway_coverage(g):
    need(g["passed"] is True and g.get("separate_browser_sessions") is True, "gateway_sessions")
    exact((c["number"] for c in g.get("cycles", [])), range(1, 6))
    need(len(g["wakes"]) == 5 and g["restart_same_digest"] is True, "gateway_restart")


def select_gateway(requested=None):
    if requested is not None:
        need(isinstance(requested, str) and GATEWAY.fullmatch(requested), "invalid_gateway_id")
        return requested
    for path in sorted(CHECKS.glob("gateway-*"), reverse=True):
        if GATEWAY.fullmatch(path.name):
            try:
                gateway_coverage(gateway_record(path.name))
                return path.name
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return None


def gateway_api(g):
    exact((tuple(x) for x in g["status"]), expected_statuses())
    own = g["ownership"]
    need(
        own["cross_cancel"] == 404
        and own["duplicate"] == 409
        and own["queue_full"] == 429
        and all(own[k] is True for k in ("queued_cancel", "running_cancel", "other_digest_matches")),
        "gateway_ownership",
    )
    need(HOST == "127.0.0.1" and g["separate_browser_sessions"] is True, "gateway_sessions")
    return {
        "route_checks": len(g["status"]),
        "loopback_only": True,
        "separate_browser_sessions": True,
        "cross_cancel": 404,
        "duplicate": 409,
        "queue_full": 429,
    }


def cli(g):
    need(g["cli_empty_code_skipped"] is True and g["ownership"]["running_cancel"] is True, "cli_preflight")
    return {"empty_and_code_skipped": True, "running_cancel": True, "preflight_group": True}


def gateway_cycles(tag):
    g = gateway_record(tag)
    gateway_coverage(g)
    folder = CHECKS / tag
    reference = waveform(folder / "baseline.wav")
    need(sha256(reference).hexdigest() == g["baseline"], "gateway_baseline")
    n01 = waveform(CHECKS / RUNS["regression"] / "N01-r1-c1.wav")
    known = compare(reference, n01)
    need(known and known["nearly_identical"] is True, "gateway_reference")
    # The WS result is compared with an independent recomputation, not the stored
    # success flag. Small non-bitwise Vulkan variations remain visible.
    similarities = []
    for c in g["cycles"]:
        need(
            c["token_denied"] == 401
            and c["voice_denied"] == 403
            and c["management_denied"] == [404] * 3
            and c["ws_voice_denied"] is True,
            "gateway_denials",
        )
        need(
            c["disconnect"]["next_is_clean"] is True
            and c["ws_cancel"] is True
            and c["after_ack_observation_ms"] >= 180
            and c["after_ack_packets"] == 0,
            "late_delivery",
        )
        item = c["ws_reuse"]
        actual = waveform(folder / f"ws-reuse-{c['number']}.wav")
        checksum = sha256(actual).hexdigest()
        signal = compare(actual, reference)
        need(
            item["sha256"] == checksum
            and item["same_digest"] is (checksum == g["baseline"])
            and item["bytes"] == len(actual) > 9600
            and signal
            and signal["nearly_identical"] is True
            and signal == item["signal"],
            "gateway_reuse",
        )
        similarities.append(signal)
    wakes = g["wakes"]
    need(
        all(x["old"] != x["new"] and x["new"] for x in wakes)
        and all(a["new"] == b["old"] for a, b in pairwise(wakes)),
        "wake_sequence",
    )
    return {
        "cycles": len(g["cycles"]),
        "rejected_management_per_cycle": 3,
        "separate_browser_sessions": True,
        "ws_same_digest": sum(c["ws_reuse"]["same_digest"] for c in g["cycles"]),
        "ws_signal_matches": len(similarities),
        "min_corr": min(x["corr"] for x in similarities),
        "min_snr_db": min(x["snr"] for x in similarities),
        "reused_after_cancel": True,
        "after_ack_packets": 0,
        "min_observation_ms": min(number(c["after_ack_observation_ms"]) for c in g["cycles"]),
        "bytes_before_ack": sum(number(c["bytes_before_ack"]) for c in g["cycles"]),
        "cancel_ack_ms": [number(c["cancel_ack_ms"]) for c in g["cycles"]],
        "disconnect_release_ms": [number(c["disconnect"]["released_by_ms"]) for c in g["cycles"]],
        "wake_ms": [number(x["ms"], 1) for x in wakes],
        "restart_same_digest": True,
        "resources": resources(g, tag),
    }


def codex(g):
    r = load(CHECKS / "codex-voice.json")
    need(
        re.fullmatch(r"codex-[0-9]{8}-[0-9]{6}", r["request_id"])
        and r["status"] == "created"
        and r["client"] == "codex"
        and r["rate"] == RATE
        and r["channels"] == 1,
        "codex_cli",
    )
    wav = OUTPUT / (r["request_id"] + ".wav")
    need(str(wav) == r["wav"], "codex_output")
    pcm = waveform(wav, r["sha256"])
    need(
        len(pcm) / 2 / RATE == r["seconds"]
        and sha256(pcm).hexdigest() == load(CHECKS / "same-voice.json")["digest"],
        "codex_sample",
    )
    return {**cli(g), "seconds": number(r["seconds"]), "sample_rate": RATE, "channels": 1}


def dsh_provider():
    folder = CHECKS / "dsh-registry-04"
    info = load(folder / "provider.json")
    (provider,) = info["providers"]
    need(
        provider["location"] == "host-local"
        and provider["availability"]["phase"] == "ready"
        and provider["audio"] == {"sampleRate": RATE, "encoding": "pcm-s16le"}
        and provider["id"] == info["selected"] == "ai-sounds"
        and provider["voice"] == info["selectedVoice"] == VOICE
        and info["unknownVoiceRejected"] is True,
        "dsh_registration",
    )
    r = load(folder / "test.json")
    cross = load(CHECKS / "same-voice.json")
    pcm = (folder / "test.pcm").read_bytes()
    need(
        len(pcm) == r["bytes"] == cross["dsh_bytes"]
        and sha256(pcm).hexdigest() == r["sha256"] == cross["digest"]
        and cross["identical"] is True
        and metrics(pcm) == cross["sample"],
        "provider_digest",
    )
    need(
        r["aborted"] is True
        and cross["abort"] is True
        and r["bytesBeforeStop"] > 0
        and r["bytesAfterStop"] == cross["late"] == 0,
        "provider_cancel",
    )
    return {
        "selected": "ai-sounds",
        "host_local": True,
        "encoding": "pcm-s16le",
        "rate": RATE,
        "pcm_bytes": len(pcm),
        "same_voice_as_codex": True,
        "unknown_voice_denied": True,
        "abort": True,
        "late_bytes": 0,
    }


def dsh_agent():
    folder = CHECKS / RUNS["dsh"]
    d = load(folder / "result.json")
    cfg = (folder / "agent.yml").read_text(encoding="utf-8-sig")
    urls = re.findall(r"https?://[^/\s]+", cfg)
    need(
        "local-voice" in cfg and urls and all(re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", v) for v in urls),
        "dsh_provider_endpoint",
    )
    pcm = waveform(folder / "answer.wav")

    def answer_matches(text):
        compact = re.sub(r"[\s。！,.!，]", "", text).translate(str.maketrans("358+=", "三五八加等"))
        return compact in ("三加五等于八", "三加五等八", "八")

    need(
        d["version"] == "0.4.0-rc.2"
        and d["passed"] is True
        and d["audio"] == metrics(pcm)
        and answer_matches(d["transcript"])
        and answer_matches(d["agent"])
        and sha256(pcm).hexdigest() == d["registry"]["sha256"],
        "dsh_agent_audio",
    )
    for item, stopped in ((d["registry"], False), (d["cancel"], True)):
        need(
            item["id"] == "ai-sounds"
            and item["location"] == "host-local"
            and item["encoding"] == "pcm-s16le"
            and item["sampleRate"] == RATE
            and item["chunks"] > 0
            and item["stopped"] is stopped
            and not item["late"],
            "dsh_host",
        )
    return {
        "version": "0.4.0-rc.2",
        "isolated_headless": True,
        "local_config": True,
        "duration_s": len(pcm) / RATE / 2,
        "expected_answer_detected": True,
        "abort": True,
        "late_bytes": 0,
    }


def verify_cancels(rows):
    exact(
        ((r["client"], r["index"]) for r in rows),
        ((side, start + 8 * i) for side, start in (("codex", 1), ("dsh", 2)) for i in range(6)),
    )
    for r in rows:
        need(
            r["ok"] is True
            and r["status"] == "cancelled"
            and (r["foreign_status"] == 404 if r["client"] == "codex" else r["late"] == 0),
            "dual_cancel",
        )


def paired_window(periods):
    """Normal requests overlap across hosts, and drain before the next pair."""
    previous = None
    for i in range(50):
        a, b = periods["codex", i], periods["dsh", i]
        need(max(a[0], b[0]) < min(a[1], b[1]), "not_concurrent")
        need(previous is None or min(a[0], b[0]) >= previous, "pair_not_drained")
        previous = max(a[1], b[1])
    first = min(periods[s, 0][0] for s in ("codex", "dsh"))
    span = previous - first
    need(span >= 1800, "pairs_too_short")
    return round(span, 3)


def dual(tag=None):
    tag = RUNS["dual"] if tag is None else tag
    need(isinstance(tag, str) and re.fullmatch(r"dual-[0-9]{8}-[0-9]{6}", tag), "invalid_dual_id")
    folder = CHECKS / tag
    d = load(folder / "result.json")
    raw = load(folder / "ownership.json")
    summary = raw["summary"]
    plan = load(folder / "plan.json")
    need(
        d["regression"] == RUNS["regression"]
        and d["mode"] == "full"
        and d["clients"] == ["codex-cli", "DSH registry 0.4.0-rc.2"]
        and d["planned_pairs"] == d["completed_pairs"] == 50
        and d["passed"] is True
        and all(plan[k] == d[k] for k in ("mode", "planned_pairs", "clients", "regression", "started")),
        "dual_plan",
    )
    need(
        d["elapsed"] >= 1800
        and d["oom_in_log"] is False
        and d["max_processes"] == d["engine_starts"] == len(d["pids"]) == 1,
        "dual_runtime",
    )
    stats = resources(d, tag)
    need(re.fullmatch(r"gateway-[a-f0-9]{8}-tts\.log", d["log"]), "dual_log")
    engine_trace(d["log"], 1)
    samples = [s.split() for s in (folder / "samples.txt").read_text().splitlines()]
    need(
        len(samples) == stats["samples"]
        and {pid for _, pid in samples if pid != "-"} == {str(d["pids"][0])}
        and all(float(a[0]) < float(b[0]) for a, b in pairwise(samples))
        and float(samples[-1][0]) - float(samples[0][0]) >= 1800,
        "dual_sample_window",
    )
    verify_cancels(d["cancels"])
    prompts = list(corpus())
    ref = CHECKS / d["regression"]
    by_hash = {}
    bank = []
    for r in load(ref / "result.json")["warm"]:
        key = r["key"]
        need(
            key in prompts and r["file"] == f"{key}-r{r['round']}-c1.wav" and r["round"] in (1, 2, 3),
            "reference_name",
        )
        pcm = waveform(ref / r["file"], r["sha256"])
        by_hash.setdefault(sha256(pcm).hexdigest(), set()).add(key)
        bank.append((key, pcm))
    accounts = ("codex", "dsh")
    expected = [(side, i) for side in accounts for i in range(50)]
    for rows in (raw["checks"], d["results"]):
        exact(((x["client"], x["index"]) for x in rows), expected)
    audited = {(x["client"], x["index"]): x for x in raw["checks"]}
    exact_hits = Counter()
    signal_hits = []
    periods = {}
    for r in d["results"]:
        side, i = r["client"], r["index"]
        is_cli = side == "codex"
        key = prompts[::2][i % 15] if is_cli else prompts[1::2][(i * 7 + 3) % 15]
        name = f"{tag}-{i:02d}.wav" if is_cli else f"dsh-{i:02d}.wav"
        check = audited[side, i]
        need(
            r["file"] == name
            and check["key"] == r["key"] == key
            and (not is_cli or r["request_id"] + ".wav" == name),
            "dual_identity",
        )
        pcm = waveform((OUTPUT if is_cli else folder) / name)
        sha = sha256(pcm).hexdigest()
        need(
            sha == r["sha256"] and r["signal_ok"] is True and len(pcm) / RATE / 2 == r["seconds"],
            "dual_audio",
        )
        matches = by_hash.get(sha, set())
        need(
            not r["other_match"]
            and not check["other_match"]
            and check["ok"] is True
            and r["success"] is r["expected_match"] is bool(matches),
            "dual_routing",
        )
        if matches:
            need(matches == {key} and check["method"] == "identical", "unexpected_owner")
            exact_hits[side] += 1
        else:
            # A nearby signal must match only the intended prompt in all 90 controls.
            best = {}
            for target, reference in bank:
                m = compare(pcm, reference)
                if m and m["nearly_identical"] and (target not in best or m["corr"] > best[target]["corr"]):
                    best[target] = m
            need(
                set(best) == {key} and check["method"] == "signal" and check["reference"] == best[key],
                "ambiguous_owner",
            )
            signal_hits.append(
                {
                    "client": side,
                    "index": i,
                    "key": key,
                    "corr": best[key]["corr"],
                    "snr_db": best[key]["snr"],
                }
            )
        start = number(r["started"])
        periods[side, i] = (start, start + number(r["duration"]))
    span = paired_window(periods)
    total = sum(exact_hits.values())
    need(
        total >= 99
        and total == d["success"]
        and d["by_client"] == dict(exact_hits)
        and d["misdelivery"] == 0
        and d["unmatched"] == len(signal_hits),
        "dual_threshold",
    )
    need(
        summary["passed"] is True
        and summary["complete"] is True
        and summary["raw_success"] == total
        and summary["elapsed"] == d["elapsed"]
        and summary["verified"] == summary["results"] == 100
        and summary["methods"].get("identical") == total
        and summary["methods"].get("signal", 0) == len(signal_hits)
        and summary["by_client"] == {"codex": 50, "dsh": 50}
        and summary["other_matches"] == 0
        and summary["cancellations"] == 12
        and not summary["cancel_failures"]
        and summary["oom"] is False
        and summary["engine_starts"] == summary["max_processes"] == 1
        and summary["pids"] == d["pids"],
        "dual_summary",
    )
    manual = (REPO / "docs/10-run.md").read_text(encoding="utf8")
    for name in ("仅启动朗读.cmd", "停止语音服务.cmd"):
        need(name in manual and (REPO / name).is_file(), "rollback_instructions")
    return {
        "elapsed_s": number(d["elapsed"]),
        "overlapping_pairs": 50,
        "first_to_last_request_s": span,
        "verified": 100,
        "byte_exact": total,
        "byte_exact_by_client": dict(exact_hits),
        "signal_only": signal_hits,
        "verified_by_client": {"codex": 50, "dsh": 50},
        "other_matches": 0,
        "cancellations": 12,
        "engine_instances": 1,
        "oom": False,
        "resources": stats,
    }


def audit(gateway=None, *, dual_run=None):
    """Produce a JSON-safe report in memory, with one scoped verdict per A01–D04 task."""
    tag = select_gateway(gateway)
    jobs = {
        "A01": roots,
        "A02": reference,
        "B01": assets,
        "B02": encoded,
        "B03": lambda: benchmark("smoke"),
        "B04": lambda: benchmark("tune"),
        "B05": lambda: benchmark("regression"),
        "C01": protocol,
        "C02": lambda: gateway_api(gateway_record(tag)),
        "C03": lambda: cli(gateway_record(tag)),
        "C04": lambda: gateway_cycles(tag),
        "D01": lambda: codex(gateway_record(tag)),
        "D02": dsh_provider,
        "D03": dsh_agent,
        "D04": dual if dual_run is None else lambda: dual(dual_run),
    }
    results = {}
    for task, run in jobs.items():
        try:
            results[task] = {"passed": True, **run()}
        except Gap as exc:
            results[task] = {"passed": False, "reason": str(exc)}
        except FileNotFoundError:
            results[task] = {"passed": False, "reason": "missing_file"}
        except Exception:  # noqa: BLE001 - never expose an input value, credential or path in the export
            results[task] = {"passed": False, "reason": "unreadable_or_invalid_evidence"}
    failed = [task for task, row in results.items() if not row["passed"]]
    return {
        "schema": 1,
        "phase": 1,
        "passed": not failed,
        "total": len(jobs),
        "verified": len(jobs) - len(failed),
        "failed": failed,
        "runs": dict(RUNS, gateway=tag, dual=dual_run if dual_run is not None else RUNS["dual"]),
        "scope": {
            "existing_evidence_only": True,
            "assistant_blind_review": True,
            "human_listening_verified": False,
            "hardware_playback_verified": False,
            "desktop_dsh_out_of_scope": True,
            "license_review": "local_record_only",
        },
        "checks": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", help="Use a named run instead of the newest complete gateway report")
    parser.add_argument("--dual", help="Use a second complete dual-client trial")
    args = parser.parse_args()
    if args.gateway is not None and not GATEWAY.fullmatch(args.gateway):
        parser.error("Expected gateway-YYYYMMDD-HHMMSS")
    if CHECKS.resolve() != CHECKS or not CHECKS.is_dir():
        parser.error("Missing private evidence directory")
    if args.dual is not None and not re.fullmatch(r"dual-[0-9]{8}-[0-9]{6}", args.dual):
        parser.error("Expected dual-YYYYMMDD-HHMMSS")
    result = audit(args.gateway, dual_run=args.dual)
    save_json(CHECKS / "phase1-audit.json", result)
    print(f"phase1-audit.json   {result['verified']}/{result['total']}   failed={result['failed']}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
