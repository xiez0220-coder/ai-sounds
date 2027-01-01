"""Adverse cases for the offline A–D audit. No physical devices or private fixtures."""

import json
from hashlib import sha256
from statistics import mean

import pytest

from aisounds.sound import wav
from tools import audit_phase1 as p


def test_exact_coverage_preserves_multiplicity(tmp_path):
    p.exact([("A", 1), ("B", 1)], [("B", 1), ("A", 1)])
    for observed in [["A"], ["A", "A"], ["A", "B", "B"], ["A", "C"]]:
        with pytest.raises(p.Gap, match="coverage_mismatch"):
            p.exact(observed, ["A", "B"])
    f = tmp_path / "duplicate.json"
    f.write_text('{"Q01": 1, "Q01": 2}', encoding="utf8")
    with pytest.raises(p.Gap, match="duplicate_json_key"):
        p.load(f)


def test_signal_format_identity_and_truncation(tmp_path):
    path = tmp_path / "sample.wav"
    body = b"\x00\x18\x00\xe8" * 2400
    blob = wav(body)
    path.write_bytes(blob)
    assert p.waveform(path, sha256(blob).hexdigest()) == body
    with pytest.raises(p.Gap, match="wav_hash"):
        p.waveform(path, sha256(body).hexdigest())
    path.write_bytes(wav(body, 16000))
    with pytest.raises(ValueError, match="unexpected wave"):
        p.waveform(path)
    path.write_bytes(blob[:-4])
    with pytest.raises(ValueError, match="truncated"):
        p.waveform(path)
    path.write_bytes(wav(bytes(len(body))))
    with pytest.raises(p.Gap, match="invalid_audio"):
        p.waveform(path)


def test_gateway_routes_cannot_be_replaced_by_repeated_denials():
    g = {
        "status": p.expected_statuses(),
        "ownership": {
            "cross_cancel": 404,
            "duplicate": 409,
            "queue_full": 429,
            "queued_cancel": True,
            "running_cancel": True,
            "other_digest_matches": True,
        },
        "separate_browser_sessions": True,
    }
    assert p.gateway_api(g)["route_checks"] == 23
    g["status"][-1] = g["status"][0]
    with pytest.raises(p.Gap, match="coverage_mismatch"):
        p.gateway_api(g)


def test_replay_detects_gap_and_inflated_throughput(tmp_path):
    body = b"\x00\x18\x00\xe8" * 6000
    audio = wav(body)
    name = "N01-r1-c1.wav"
    (tmp_path / name).write_bytes(audio)
    row = {
        "key": "N01",
        "round": 1,
        "cfg": 1,
        "file": name,
        "seed": 42,
        "text": "prompt",
        "sha256": sha256(audio).hexdigest(),
        "chunks": [[100, 12000], [300, 12000]],
        "request_ms": 300,
        "first_ms": 100,
        "play_ms": 100,
        "prebuffer_ms": 240,
        "rtf": 0.6,
        "gaps": 0,
        "gap_ms": 0,
        **p.metrics(body),
    }
    prompts = {"N01": ("prompt", "")}
    p.validate_clip(tmp_path, row, prompts)
    with pytest.raises(p.Gap, match="rtf_mismatch"):
        p.validate_clip(tmp_path, {**row, "rtf": 0.2}, prompts)
    with pytest.raises(p.Gap, match="playback_mismatch"):
        p.validate_clip(tmp_path, {**row, "chunks": [[100, 12000], [380, 12000]]}, prompts)
    with pytest.raises(p.Gap, match="stream_timeline"):
        p.validate_clip(tmp_path, {**row, "chunks": [[100, 12000], [300, 12002]]}, prompts)


def test_raw_engine_trace_overrides_false_success(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "LOGS", tmp_path)
    log = tmp_path / "test.log"
    ok = "Vulkan listening on 127.0.0.1"
    log.write_text(ok, encoding="utf8")
    p.engine_trace(log.name, 1)
    for suffix in ("OOM", "failed to allocate", "out of device memory"):
        log.write_text(ok + "\n" + suffix, encoding="utf8")
        with pytest.raises(p.Gap, match="engine_oom"):
            p.engine_trace(log.name, 1)
    log.write_text(ok.replace("127.0.0.1", "0.0.0.0"), encoding="utf8")
    with pytest.raises(p.Gap, match="engine_listeners"):
        p.engine_trace(log.name, 1)


def gate_run():
    return {
        "passed": True,
        "restart_same_digest": True,
        "separate_browser_sessions": True,
        "cycles": [{"number": i} for i in range(1, 6)],
        "wakes": [{"old": i, "new": i + 1, "ms": 4040} for i in range(1, 6)],
    }


def test_newest_completed_gateway_only(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "CHECKS", tmp_path)
    assert p.select_gateway() is None
    good = gate_run()
    partial = dict(good, cycles=good["cycles"][:-1])
    duplicate = dict(good, cycles=[*good["cycles"][:-1], good["cycles"][0]])
    for i, record in enumerate(
        [
            good,
            good,
            dict(good, passed=False),
            dict(good, separate_browser_sessions=False),
            dict(good, wakes=[]),
            partial,
            duplicate,
        ]
    ):
        path = tmp_path / f"gateway-20270101-01000{i}"
        path.mkdir()
        (path / "result.json").write_text(json.dumps(record), encoding="utf8")
    assert p.select_gateway() == "gateway-20270101-010001"
    assert p.select_gateway("gateway-20270101-010000") == "gateway-20270101-010000"
    for tag in ["", "../other", r".\gateway-20270101-010000", "gateway-20270101-010000/other"]:
        with pytest.raises(p.Gap):
            p.select_gateway(tag)


def test_c04_uses_actual_replay_pcm(monkeypatch):
    record = gate_run()
    data = b"\x00\x12\x00\xe8" * 3200
    near = b"\x01\x12\x01\xe8" * 3200
    record["baseline"] = sha256(data).hexdigest()
    for c in record["cycles"]:
        same = c["number"] != 1
        audio = data if same else near
        c.update(
            token_denied=401,
            voice_denied=403,
            management_denied=[404] * 3,
            ws_voice_denied=True,
            disconnect={"next_is_clean": True, "released_by_ms": 45},
            ws_cancel=True,
            after_ack_packets=0,
            after_ack_observation_ms=180,
            bytes_before_ack=0,
            cancel_ack_ms=43,
            ws_reuse={
                "bytes": len(audio),
                "sha256": sha256(audio).hexdigest(),
                "same_digest": same,
                "signal": p.compare(audio, data),
            },
        )
    monkeypatch.setattr(p, "gateway_record", lambda tag: record)
    monkeypatch.setattr(p, "waveform", lambda path: near if path.name == "ws-reuse-1.wav" else data)
    monkeypatch.setattr(p, "resources", lambda r, tag: {})
    summary = p.gateway_cycles("test")
    assert summary["ws_signal_matches"] == 5 and summary["ws_same_digest"] == 4
    c = record["cycles"][0]
    c["after_ack_packets"] = 1
    with pytest.raises(p.Gap, match="late_delivery"):
        p.gateway_cycles("test")
    c["after_ack_packets"] = 0
    c["ws_reuse"]["same_digest"] = True
    with pytest.raises(p.Gap, match="gateway_reuse"):
        p.gateway_cycles("test")
    c["ws_reuse"]["same_digest"] = False
    c["ws_reuse"]["signal"]["corr"] = 0.88
    with pytest.raises(p.Gap, match="gateway_reuse"):
        p.gateway_cycles("test")


def test_blind_scores_cannot_be_inflated(tmp_path, monkeypatch):
    prompts = {f"N{i:02}": (str(i), "") for i in range(1, 31)}
    mapping = {}
    records = {}
    warm = []
    revealed = []
    for i, key in enumerate(prompts):
        code = f"Q{30 - i:02}"
        mapping[code] = {"key": key, "sha256": str(i), "file": str(i) + ".wav"}
        warm.append({**mapping[code], "round": 1})
        records[code] = {
            "sha256": str(i),
            "clarity": 3 if i < 3 else 5,
            "identity": 4,
            "prosody": 5,
            "critical_error": False,
            "usable": i >= 3,
        }
        revealed.append({**records[code], "code": code, "key": key, "expected": prompts[key][0]})
    summary = {
        "source": "assistant",
        "n": 30,
        "usable": 27,
        "critical_errors": [],
        "flagged": ["N01", "N02", "N03"],
        "averages": {field: mean(r[field] for r in revealed) for field in p.SCORES},
    }
    files = {
        "reveal.json": mapping,
        "review-assistant.json": {
            "source": "assistant",
            "records": records,
            "run": tmp_path.name,
            "frozen": True,
        },
        "revealed-assistant.json": {"rows": revealed, "summary": summary},
    }
    monkeypatch.setattr(p, "load", lambda path: files[path.name])
    monkeypatch.setattr(p, "waveform", lambda *args: None)
    assert p.blind(tmp_path, warm, prompts)["usable"] == 27
    files["reveal.json"] = dict(zip(sorted(mapping), mapping.values(), strict=True))
    with pytest.raises(p.Gap, match="unshuffled_review"):
        p.blind(tmp_path, warm, prompts)
    files["reveal.json"] = mapping
    records["Q30"]["usable"] = True
    with pytest.raises(p.Gap, match="score_mismatch"):
        p.blind(tmp_path, warm, prompts)
    records["Q30"]["usable"] = False
    summary["usable"] = 30
    with pytest.raises(p.Gap, match="review_reveal"):
        p.blind(tmp_path, warm, prompts)
    summary["usable"] = 27
    records["Q30"]["critical_error"] = True
    revealed[0]["critical_error"] = True
    summary["critical_errors"] = ["N01"]
    with pytest.raises(p.Gap, match="review_threshold"):
        p.blind(tmp_path, warm, prompts)


def test_concurrency_requires_overlapping_hosts_and_full_duration():
    spans = {
        (side, i): (i * 37 + offset, i * 37 + 1)
        for side, offset in (("codex", 0), ("dsh", 0.2))
        for i in range(50)
    }
    assert p.paired_window(spans) == 1814
    short = {idx: (a / 10, b / 10) for idx, (a, b) in spans.items()}
    with pytest.raises(p.Gap, match="pairs_too_short"):
        p.paired_window(short)
    spans["dsh", 0] = (1, 2)
    with pytest.raises(p.Gap, match="not_concurrent"):
        p.paired_window(spans)
    spans["dsh", 0] = (0.2, 40)
    with pytest.raises(p.Gap, match="pair_not_drained"):
        p.paired_window(spans)


def test_cancels_reject_duplicate_late_or_cross_client():
    rows = [
        {
            "client": side,
            "index": first + 8 * i,
            "ok": True,
            "status": "cancelled",
            "foreign_status": 404,
            "late": 0,
        }
        for side, first in (("codex", 1), ("dsh", 2))
        for i in range(6)
    ]
    p.verify_cancels(rows)
    for candidate in [
        [*rows[:-1], rows[0]],
        [dict(rows[0], foreign_status=200), *rows[1:]],
        [*rows[:-1], dict(rows[-1], late=3840)],
    ]:
        with pytest.raises(p.Gap):
            p.verify_cancels(candidate)


def test_redaction_fails_closed_without_exposing_source(monkeypatch):
    def throw(*unused):
        raise ValueError("secret-fixture-not-for-export")

    for name in (
        "roots",
        "reference",
        "assets",
        "encoded",
        "protocol",
        "benchmark",
        "gateway_record",
        "gateway_cycles",
        "dsh_provider",
        "dsh_agent",
        "dual",
    ):
        monkeypatch.setattr(p, name, throw)
    result = p.audit("gateway-20270101-010000")
    assert not result["passed"] and result["verified"] == 0
    assert len(result["failed"]) == result["total"] == 15
    assert "secret-fixture" not in json.dumps(result)
    assert not result["scope"]["hardware_playback_verified"]
    assert not result["scope"]["human_listening_verified"]
