"""Offline evidence and redaction checks. No local experiment folders are required."""

import json
from types import SimpleNamespace

import pytest

from aisounds.sound import metrics, wav
from tools import audit_frontend as audit


def test_partial_failures_and_redaction(monkeypatch):
    def failing():
        raise OSError("private-account-path")

    monkeypatch.setattr(audit, "_components", failing)
    report = audit.audit("../private-stt", "stream-20270101-010650/private")
    assert set(report) == {"E01", "E03", "E04", "F01"}
    assert all(not item["passed"] for item in report.values())
    assert report["E03"]["reason"] == "invalid_run"
    assert "private" not in json.dumps(report)


def test_reject_dependency_and_host_drift(monkeypatch):
    monkeypatch.setattr(audit.metadata, "version", lambda _: "0.0.0")
    with pytest.raises(audit.Gap, match="installed_version_differs"):
        audit._versions()
    monkeypatch.setattr(audit, "HOST", "0.0.0.0")
    with pytest.raises(audit.Gap, match="listener_not_loopback"):
        audit._loopback()


def test_recognition_uses_frozen_sources_and_ordered_partials(monkeypatch):
    samples = [
        {
            "key": k,
            "source": reference,
            "partial": [[100, reference[:1]], [200, reference]],
            "stream_end": reference,
            "final": reference,
            "partial_phone_error": 0,
            "final_phone_error": 0,
            "stream_rtf": 0.1,
            "final_ms": 200,
        }
        for k, (reference, _) in audit.corpus().items()
    ]
    summary = {
        "partials": 30,
        "finals": 30,
        "stream_rtf_median": 0.1,
        "final_ms_median": 200,
        "stream_phone_error_mean": 0,
        "final_phone_error_mean": 0,
        "cpu_peak_cores": 2,
    }
    monkeypatch.setattr(audit, "_records", lambda *_: {"rows": samples, "summary": summary})
    monkeypatch.setattr(audit, "_samples", lambda *_: {"cpu_peak_cores": 2})
    rec = audit._recognition("unused")
    assert rec["partial_updates"] == 60
    assert samples[0]["source"] not in json.dumps(rec, ensure_ascii=False)
    samples[0]["partial"][1][0] = 100
    with pytest.raises(audit.Gap, match="invalid_partial"):
        audit._recognition("unused")
    samples[0]["partial"][1][0] = 200
    samples[0]["final_phone_error"] = 0.2
    with pytest.raises(audit.Gap, match="recognition_error_rate"):
        audit._recognition("unused")
    samples[0] = samples[1]
    with pytest.raises(audit.Gap, match="stt_coverage"):
        audit._recognition("unused")


def test_threshold_comparison_cutoff_and_slow_end():
    trials = [
        {"label": "interior", "prob": 0.8099, "vad_silence_ms": 720, "detected": True},
        {"label": "final", "prob": 0.81, "vad_silence_ms": 1100, "detected": True},
        {"label": "interior", "prob": 0.81, "vad_silence_ms": 720, "detected": True},
        {"label": "final", "prob": 0.2, "vad_silence_ms": 1100, "detected": True},
    ]
    results = audit._compare_trials(trials, 0.29)
    assert len(results) == 8
    assert [v["premature"] for v in results[:3]] == [2, 2, 0]
    strict = results[-1]
    assert (strict["premature"], strict["slow_ends"], strict["median_end_ms"]) == (1, 1, 545)


def test_turn_trials_must_be_paired(monkeypatch):
    row = {"key": "R01", "trials": [{"label": "interior"}, {"label": "interior"}]}
    monkeypatch.setattr(audit, "_stt_data", lambda *_: {"rows": [row]})
    with pytest.raises(audit.Gap, match="missing_turn_pair"):
        audit._turns("unused")


def timeline():
    return {
        "paced": False,
        "early_audio": False,
        "early_text": True,
        "metrics": {
            "tts_ready": 1,
            "llm_first": 34,
            "tts_text": 75,
            "first_clause": 110,
            "tts_speaking": 111,
            "llm_end": 118,
            "tts_end_sent": 119,
            "tts_first": 230,
            "tts_done": 1700,
            "socket_closed": 1702,
        },
        "playback": {"prebuffer_ms": 120, "play_ms": 260, "gaps": 0, "gap_ms": 0},
    }


def test_pacing_is_separate_from_natural_streaming():
    row = timeline()
    result = audit._timeline(row)
    assert result["early_clause"] and result["early_text"] and not result["early_audio"]
    row["metrics"].update(
        test_backpressure_start=112, test_backpressure_end=900, llm_end=971, tts_end_sent=972
    )
    row["early_audio"] = True
    with pytest.raises(audit.Gap, match="paced_data_in_live_group"):
        audit._timeline(row)
    row["paced"] = True
    paced = audit._timeline(row)
    assert paced["during_pause"] and paced["pause_ms"] == 788


@pytest.mark.parametrize("bad", [-1, 50, 2000, float("nan")])
def test_invalid_first_pcm(bad):
    row = timeline()
    row["metrics"]["tts_first"] = bad
    with pytest.raises(audit.Gap):
        audit._timeline(row)


def test_recompute_waveform_metrics_without_playback():
    pcm = b"\x00\x10" * 12000
    file = SimpleNamespace(read_bytes=lambda: wav(pcm))
    file.resolve = lambda: file

    class Folder:
        def __truediv__(self, name):
            assert name == "answer-1.wav"
            return file

    row = {
        "file": "answer-1.wav",
        "signal": metrics(pcm),
        "answer": "测试",
        "recognized": "测试",
        "tokens": 1,
        "phone_error": 0,
    }
    assert audit._audio(Folder(), row, 1)
    row["signal"]["duration_s"] += 1
    with pytest.raises(audit.Gap, match="waveform_or_signal_mismatch"):
        audit._audio(Folder(), row, 1)


@pytest.mark.parametrize("external", [False, True])
def test_e01_current_source_and_recorded_pair(monkeypatch, external):
    from aisounds import llm

    if external:
        llm.save_config(llm.LLMConfig(provider="openai", model="fixture", base_url="https://example.org"))
    samples = [
        {
            "elapsed": n,
            "server": {"local_only": True},
            "browser": {"pair": "succeeded", "rtc": "connected", "codec": "audio/opus"},
        }
        for n in (1, 2)
    ]
    monkeypatch.setattr(
        audit,
        "load",
        lambda p: samples if p.name == "progress.json" else {"final": samples[-1], "physical": False},
    )
    monkeypatch.setattr(audit, "_versions", dict)
    monkeypatch.setattr(audit, "_diagnostic_server", lambda: None)
    report = audit._components()
    assert report["local_peer_samples"] == 2 and report["external_ice_servers"] is False
    assert report["dialogue_model"] == ("external" if external else "local")
    samples[0]["server"]["local_only"] = False
    with pytest.raises(audit.Gap, match="rtc_path_not_confirmed"):
        audit._loopback()
