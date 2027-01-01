"""In-memory device-export fixtures. No physical devices or private evidence files."""

import io
import json
import os
import stat
from copy import deepcopy
from types import SimpleNamespace

import pytest

from tools import audit_device_export as audit


def sample(key, mode="headset", call=1):
    quiet = key in {f"I{i:02}" for i in (*range(1, 11), 14, 19, 20)}
    r = {
        "mode": mode,
        "key": key,
        "kind": audit.KEYS[key],
        "call_number": call,
        "complete": True,
        "passed": True,
        "holds": 0,
        "overlap": False,
        "start_ms": None,
        "end_ms": None,
        "render_ms": 300,
        "confirm_ms": None,
        "gate_ms": None,
        "release_ms": None,
        "silence_ms": None,
        "latency_ms": None,
        "spoken_turns": 0,
        "playback_done": True,
        "paused_and_resumed": False,
        "muted_manually": False,
        "cancel_ack": False,
        "buffer_overflow": False,
        "error": False,
    }
    if key[0] in "QP":
        r.update(start_ms=100, end_ms=900, render_ms=1600, latency_ms=700, spoken_turns=1)
    if key[0] in "IB":
        r.update(start_ms=600, overlap=True, gate_ms=800, holds=1)
    if key[0] == "I":
        r.update(
            confirm_ms=850,
            release_ms=900,
            silence_ms=200,
            spoken_turns=1,
            playback_done=False,
            cancel_ack=True,
            expected_quiet=quiet,
            quiet_after_stop=quiet,
            unwanted_follow_up=False,
        )
    if key[0] == "B":
        r.update(paused_and_resumed=True, saved_samples=640, replayed_samples=640, replay_complete=True)
    return r


def total(mode):
    headset = mode == "headset"
    return {
        "attempts": 90 if headset else 60,
        "completed": 90 if headset else 60,
        "latency": {"n": 30, "p50": 700, "p95": 700, "max": 700} if headset else {"n": 0},
        "silence": {"n": 20, "p50": 200, "p95": 200, "max": 200},
        "misses": 0,
        "false_stops": 0,
        "early_or_failed": 0,
        "echo_triggers": 0,
        "held_feedback": 20,
        "questions_met": headset,
        "scenes_met": True,
        "stop_commands": 13,
        "quiet_confirmed": 13,
        "unwanted_follow_up": 0,
        "feedback_recovery_incomplete": 0,
        "buffer_overflows": 0,
        "scenes_strict_met": True,
    }


def call(mode, number):
    return {
        "mode": mode,
        "call_number": number,
        "spoken": True,
        "rendered": True,
        "muted": False,
        "observed_15min": mode == "headset",
        "seconds": 900 if mode == "headset" else 300,
        "received_frames": 42300,
        "send_frames": 42300,
        "rx_while_tx": 51,
        "speech_frames": 100,
        "max_rx_gap_ms": 23.5,
        "speech_with_fresh_input": 95,
        "sender_stalls": 2,
        "input_error": False,
        "local_only": True,
        "underruns": 0,
        "lost": 0,
    }


def export():
    return {
        "schema": 2,
        "source": "browser_measurement_and_manual_review",
        "independent_verification": False,
        "time": "2027-01-01T00:00:00.000Z",
        "limits": dict(audit.LIMITS),
        "sessions": [call("headset", 1), call("speaker", 2)],
        "records": [sample(k) for k in audit.KEYS]
        + [sample(k, "speaker", 2) for k in audit.KEYS if not k.startswith("Q")],
        "summary": {m: {"first": total(m), "latest": total(m)} for m in ("headset", "speaker")},
    }


def test_complete_coverage_never_verifies_hardware_or_identity():
    source = export()
    before = deepcopy(source)
    result = audit.audit(source)
    assert result["export_complete"] and result["summary_matches"]
    assert not result["independent_verification"] and not result["hardware_verified"]
    assert result["manual_review_required"]
    h, s = (result["modes"][m] for m in ("headset", "speaker"))
    assert (h["required"], s["required"]) == (90, 60)
    assert h["linked_15min_sessions"] == 1 and not s["linked_15min_sessions"]
    assert h["sessions"][0]["sender_stalls"] == 2
    assert h["sessions"][0]["first"]["questions_with_15min"]
    assert s["first"]["browser"]["scenes_strict_met"]
    assert not s["first"]["browser"]["questions_met"]
    assert not h["missing"] and not s["missing"] and source == before
    assert not audit.audit(source, synthetic_hint=True)["export_complete"]


def test_legacy_has_aggregate_metrics_but_cannot_upgrade_to_linked_evidence():
    d = export()
    d["schema"] = 1
    for item in d["sessions"] + d["records"]:
        for key in ("call_number", "speech_with_fresh_input", "input_error", "sender_stalls"):
            item.pop(key, None)
    r = audit.audit(d)
    h = r["modes"]["headset"]
    assert r["summary_matches"] and not r["call_links_in_schema"]
    assert h["sessions"][0]["observed_15min"] and not h["linked_15min_sessions"]
    assert h["unlinked_attempts"] == 90 and h["first"]["mixed_calls"] is None
    assert not h["single_call_set_documented"] and not r["export_complete"]


def test_requested_limit_and_summary_are_recomputed_with_original_thresholds():
    d = export()
    d["limits"]["latency_p95_ms"] = 9000
    d["records"][28].update(latency_ms=2010)
    d["records"][29].update(latency_ms=4000)
    result = audit.audit(d)
    a = result["modes"]["headset"]["first"]["browser"]
    assert (a["latency"]["p50"], a["latency"]["p95"], a["latency"]["max"]) == (700, 2010, 4000)
    assert not a["questions_met"] and not result["limits_match"] and not result["summary_matches"]
    assert result["pinned_limits"]["latency_p95_ms"] == 2000
    assert not result["export_complete"]


def test_identical_copies_and_unknown_keys_cannot_replace_omitted_trials():
    d = export()
    d["records"][29] = deepcopy(d["records"][0])
    d["records"].extend(
        [
            {"mode": "speaker", "key": "Q31", "kind": "latency"},
            {"mode": "headset", "key": "I01", "kind": "echo"},
            None,
        ]
    )
    r = audit.audit(d)
    h = r["modes"]["headset"]
    assert h["attempts"] == 90 and h["unique"] == 89 and h["missing"] == ["Q30"]
    assert h["retested_keys"] == ["Q01"] and h["retest_attempts"] == 1
    assert r["identical_record_copies"] == 1 and r["invalid_record_count"] == 3
    assert not r["export_complete"]


def test_first_and_last_do_not_erase_failed_retries_or_imply_full_rerun():
    d = export()
    d["records"][0].update(passed=False, complete=False, latency_ms=None)
    d["records"].insert(90, sample("Q01") | {"latency_ms": 800, "passed": False})
    d["records"].insert(91, sample("Q01") | {"latency_ms": 750})
    r = audit.audit(d)
    h = r["modes"]["headset"]
    assert h["retest_attempts"] == 2 and h["retested_keys"] == ["Q01"]
    assert h["failed_attempts"] == 2
    assert h["repeated_key_history"]["Q01"] == {"attempts": 3, "failed": [1, 2], "measurement_gaps": [1]}
    assert h["first"]["failed"] == ["Q01"] and h["first"]["measurement_gaps"] == ["Q01"]
    assert h["first"]["browser"]["latency"]["n"] == 29
    assert h["latest"]["browser"]["latency"]["n"] == 30 and h["latest"]["mixed_attempt_numbers"]
    assert h["latest_retests_only"]["browser"]["latency"] == {"n": 1, "p50": 750, "p95": 750, "max": 750}
    assert not h["sessions"][0]["all_required_repeated"] and not h["single_call_set_documented"]


def test_mixing_calls_cannot_supply_a_missing_question():
    d = export()
    d["sessions"].insert(1, call("headset", 2))
    d["sessions"][2]["call_number"] = 3
    for i, r in enumerate(d["records"]):
        r.update(call_number=1 if i < 29 else 2 if i < 90 else 3)
    result = audit.audit(d)
    h = result["modes"]["headset"]
    assert result["summary_matches"] and result["in_call_order"]
    assert h["first"]["browser"]["questions_met"] and h["first"]["mixed_calls"]
    assert h["linked_15min_sessions"] == 2
    assert not any(s["first"]["questions_with_15min"] for s in h["sessions"])
    assert not h["single_call_set_documented"] and not result["export_complete"]


def test_short_calls_never_add_to_fifteen_minutes_and_new_calls_can_lack_stats():
    d = export()
    d["sessions"][0].update(seconds=450, observed_15min=False)
    d["sessions"].append(d["sessions"][0] | {"call_number": 3})
    d["sessions"].append(
        {
            "mode": "speaker",
            "call_number": 4,
            "spoken": False,
            "rendered": False,
            "muted": False,
            "observed_15min": False,
        }
    )
    r = audit.audit(d)
    assert r["invalid_session_count"] == 0 and not r["export_complete"]
    assert r["modes"]["headset"]["linked_15min_sessions"] == 0
    assert not r["modes"]["speaker"]["sessions"][1]["has_stats"]


@pytest.mark.parametrize(
    "patch",
    [
        {"seconds": 899},
        {"received_frames": 42299},
        {"send_frames": 42299},
        {"rx_while_tx": 50},
        {"speech_frames": 50},
        {"speech_with_fresh_input": 94},
        {"speech_with_fresh_input": 101},
        {"local_only": False},
        {"lost": 1},
        {"underruns": 1},
        {"input_error": True},
        {"spoken": False},
        {"rendered": False},
        {"muted": True},
        {"observed_15min": False},
        {"call_number": 2},
        {"call_number": True},
        {"seconds": "900"},
        {"lost": False},
    ],
)
def test_continuity_evidence_must_match_all_browser_conditions(patch):
    d = export()
    d["sessions"][0].update(patch)
    r = audit.audit(d)
    assert not r["modes"]["headset"]["linked_15min_sessions"]
    assert not r["export_complete"]


@pytest.mark.parametrize(
    ("key", "patch"),
    [
        ("Q01", {"latency_ms": None}),
        ("Q02", {"latency_ms": True}),
        ("Q03", {"latency_ms": 0}),
        ("I01", {"gate_ms": None}),
        ("I02", {"confirm_ms": None}),
        ("I03", {"release_ms": 800}),
        ("I04", {"silence_ms": -1}),
        ("I05", {"start_ms": None}),
        ("I06", {"overlap": False}),
        ("I07", {"quiet_after_stop": False}),
        ("I08", {"unwanted_follow_up": True}),
        ("I09", {"expected_quiet": False}),
        ("B01", {"replayed_samples": 639}),
        ("B02", {"replay_complete": False}),
        ("B03", {"buffer_overflow": True}),
        ("B04", {"saved_samples": False}),
        ("B05", {"paused_and_resumed": False}),
        ("P01", {"latency_ms": None}),
        ("E01", {"render_ms": None}),
        ("E02", {"error": True}),
    ],
)
def test_suspect_measurements_cannot_hide_behind_a_true_checkbox(key, patch):
    d = export()
    next(r for r in d["records"] if r["key"] == key).update(patch)
    result = audit.audit(d)
    assert result["modes"]["headset"]["first"]["measurement_gaps"] == [key]
    assert not result["export_complete"]


def test_summary_type_and_missing_sections_are_never_trusted():
    d = export()
    d["summary"]["headset"]["first"]["questions_met"] = 1
    d["limits"]["misses"] = True
    r = audit.audit(d)
    assert not r["summary_matches"] and not r["limits_match"]
    for section in ("records", "sessions", "summary", "source", "independent_verification", "time"):
        assert not audit.audit({k: v for k, v in export().items() if k != section})["export_complete"]
    for schema in (None, True, 3, "2"):
        assert not audit.audit({"schema": schema})["supported_schema"]


def test_call_and_mode_links_are_ordered_and_cannot_alias_boolean_or_unknown_ids():
    d = export()
    d["records"].reverse()
    result = audit.audit(d)
    assert not result["in_call_order"] and not result["export_complete"]
    d = export()
    for index, bad in enumerate((True, None, [], "1", 2, 90)):
        d["records"][index]["call_number"] = bad
    r = audit.audit(d)
    assert r["modes"]["headset"]["unlinked_attempts"] == 6
    assert not r["export_complete"]


def test_zero_silence_valid_half_tenths_round_up_and_only_one_miss_tolerated():
    assert audit._distribution([700.0, 700.1])["p50"] == 700.1
    rows = [sample(k) for k in audit.KEYS]
    interrupt = [r for r in rows if r["kind"] == "interrupt"]
    interrupt[0].update(silence_ms=0)
    interrupt[10].update(silence_ms=None, passed=False, complete=False)
    s = audit._summary(rows, len(rows))
    assert s["scenes_met"] and s["silence"]["n"] == 19 and s["misses"] == 1
    interrupt[11].update(silence_ms=None)
    assert not audit._summary(rows, len(rows))["scenes_met"]


@pytest.mark.parametrize(
    "blob",
    [
        b'{"schema":2,"schema":1}',
        b'{"records":[{"key":"I01","key":"I02"}]}',
        b'{"value":1e999}',
        b'{"value":NaN}',
        b'{"value":Infinity}',
        b"[1,2]",
        b"\xff",
        b"",
    ],
)
def test_decode_rejects_hidden_duplicate_keys_malformed_and_nonfinite_values(blob):
    with pytest.raises((TypeError, ValueError)):
        audit.audit_bytes(blob)


@pytest.mark.parametrize(
    "bad",
    [
        r"\\outside\share\secret.json",
        "//outside/share/secret.json",
        r"\\?\C:\secret.json",
        r"\\.\pipe\secret.json",
        "file:///C:/secret.json",
        "https://secret.test/token.json",
        "C:secret.json",
        "record.json:secret.json",
        "NUL.json",
        "voice.wav",
        "",
        "-",
    ],
)
def test_invalid_input_paths_are_rejected_before_file_io(monkeypatch, bad):
    monkeypatch.setattr(audit.Path, "open", lambda *_: pytest.fail("opened rejected path"))
    with pytest.raises(ValueError):
        audit._local_path(bad)


@pytest.mark.skipif(os.name != "nt", reason="Windows mapped drive and cloud attributes")
def test_network_drive_and_offline_placeholders_are_rejected_without_file_io(monkeypatch):
    import ctypes

    monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda *_: 4)
    with pytest.raises(ValueError, match="nonlocal_drive"):
        audit._local_path(r"W:\secret.json")
    monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda *_: 3)
    for attr in (0x400, 0x1000, 0x40000, 0x400000):
        monkeypatch.setattr(ctypes.windll.kernel32, "GetFileAttributesW", lambda *_, flag=attr: flag)
        with pytest.raises(ValueError, match="nonlocal_path"):
            audit._local_path(r"W:\secret.json")


def test_only_bounded_read_and_no_untrusted_text_in_report(monkeypatch, capsys):
    secret = "do-not-emit-token-987"
    d = export()
    d["records"][0].update(text=secret, token=secret, audio=secret, device_id=secret)
    d["records"].append({"mode": secret, "key": secret, "kind": secret})
    d["sessions"].append({"mode": secret})
    d["summary"][secret] = secret
    d["time"] = secret
    blob = b"\xef\xbb\xbf" + json.dumps(d).encode()
    file_stat = SimpleNamespace(st_size=len(blob), st_mode=stat.S_IFREG, st_ino=3, st_dev=5)
    handle = io.BytesIO(blob)
    handle.fileno = lambda: 99

    def read_only(mode):
        assert mode == "rb"
        return handle

    path = SimpleNamespace(lstat=lambda: file_stat, name=secret + ".json", open=read_only)
    monkeypatch.setattr(audit, "_local_path", lambda *_: path)
    monkeypatch.setattr(audit.os, "fstat", lambda *_: file_stat)
    assert audit.main([secret + ".json"]) == 0
    out = capsys.readouterr()
    assert not out.err and secret not in out.out
    result = json.loads(out.out)
    assert result["invalid_record_count"] == result["invalid_session_count"] == 1
    assert not result["export_complete"]
    file_stat.st_size = audit.MAX_BYTES + 1
    path.open = lambda *_: pytest.fail("oversized file opened")
    assert audit.main([secret + ".json"]) == 2
    assert secret not in capsys.readouterr().out
    with pytest.raises(ValueError):
        audit.audit_bytes(b" " * (audit.MAX_BYTES + 1))


def test_cli_never_scans_or_echoes_path_or_exception(monkeypatch, capsys):
    secret = "private-account-path"
    calls = []

    def fail(path):
        calls.append(path)
        raise OSError(secret)

    monkeypatch.setattr(audit, "audit_file", fail)
    for args in ([], [secret, secret], ["--" + secret], [secret]):
        assert audit.main(args) == 2
        out = capsys.readouterr()
        assert not out.err and secret not in out.out and not json.loads(out.out)["hardware_verified"]
    assert calls == [secret]


def test_console_retains_failed_first_measurements_and_separates_retries(capsys):
    from tools.acceptance import show_call

    data = export()
    data["records"][0].update(latency_ms=None, complete=False, passed=False)
    data["records"].insert(90, sample("Q01"))
    s = audit.audit(data)["modes"]["headset"]["sessions"][0]
    assert s["missing"] == [] and s["retested_required"] == 1
    assert s["first"]["measurement_gaps"] == ["Q01"] and s["first"]["failed"] == ["Q01"]
    assert s["latest"]["measurement_gaps"] == [] and s["latest"]["failed"] == []
    show_call("headset", s)
    text = capsys.readouterr().out
    assert "首测" in text and "Q01" in text and "问答首音 29/30" in text
    assert "各题最近一次" in text and "不能计为整组重测" in text and "问答首音 30/30" in text
    assert text.count("问答数值达标 是") == 1 and "打断静音 20/20" in text
    assert "P95 700 毫秒" in text and "P95 200 毫秒" in text


def test_console_does_not_certify_a_partial_session(capsys):
    from tools.acceptance import show_call

    data = export()
    data["records"] = [sample("Q01")]
    s = audit.audit(data)["modes"]["headset"]["sessions"][0]
    show_call("headset", s)
    text = capsys.readouterr().out
    assert "本次待测" in text and "Q02" in text and "Q30" in text and "I20" in text
    assert "问答首音 1/30" in text and "暂无计时" in text
    assert "数值达标" not in text and "各题最近一次" not in text


def test_console_speaker_omits_headset_only_targets(capsys):
    from tools.acceptance import show_call

    data = export()
    data["records"][-1]["passed"] = False
    s = audit.audit(data)["modes"]["speaker"]["sessions"][0]
    show_call("speaker", s)
    text = capsys.readouterr().out
    assert "问答首音" not in text and "15 分钟" not in text
    assert "回声误触 1/10" in text and "场景数值达标 否" in text and "E10" in text


@pytest.mark.parametrize("direction", ["max_tx_gap_ms", "max_rx_gap_ms"])
def test_continuity_checks_both_directions_without_misinterpreting_scheduling_jitter(direction, capsys):
    from tools.acceptance import show_call

    data = export()
    link = data["sessions"][0]
    link.update(max_tx_gap_ms=87, sender_stalls=5)
    link[direction] = 999.9
    assert audit.audit(data)["export_complete"]
    link[direction] = 1000
    result = audit.audit(data)
    s = result["modes"]["headset"]["sessions"][0]
    assert s["long_gap_review"] and not s["linked_15min"] and not s["consistent"]
    assert not result["export_complete"]
    show_call("headset", s)
    text = capsys.readouterr().out
    assert "至少 1 秒" in text and "超过 80 毫秒 5 次" in text and "问答数值达标 是" not in text
    link[direction] = 32000
    link["observed_15min"] = False
    s = audit.audit(data)["modes"]["headset"]["sessions"][0]
    assert s["long_gap_review"] and s["consistent"] and not s["latest"]["questions_with_15min"]


@pytest.mark.parametrize("value", [False, None, -1, float("inf"), "84"])
def test_invalid_tx_gap(value):
    data = export()
    data["sessions"][0]["max_tx_gap_ms"] = value
    assert not audit.audit(data)["export_complete"]


def test_history_requires_same_page_ownership_and_no_new_input(monkeypatch):
    from tools import audit_delivery

    files, entries, calls, stops = {}, [], [], []
    for index, (mode, first, last) in enumerate(
        [
            ("headset", "headset", "headset-ended"),
            ("speaker", "speaker", "speaker-ended"),
            ("speaker", "speaker-reconnected", "speaker-disconnected"),
        ],
        1,
    ):
        calls.append(dict(call(mode, index), max_tx_gap_ms=91))
        for key in ["Q02"] if index == 3 else ["Q01", "I01", "B04", "P01", "E07"]:
            entries.append(sample(key, mode, index))
        obj = export()
        obj.update(records=deepcopy(entries), sessions=deepcopy(calls), summary={})
        for owner in {e["mode"] for e in entries}:
            selected = [e for e in entries if e["mode"] == owner]
            summary = audit._summary(selected, len(selected))
            obj["summary"][owner] = {"first": summary, "latest": summary}
        for label in (first, last):
            files[label + "-synthetic-export.json"] = deepcopy(obj)
        stops.append(
            {
                "mode": mode,
                "records_unchanged": True,
                "records": len(entries),
                "sessions": index,
                "synthetic_calls_before": index,
                "synthetic_calls_after": index,
                "live_before": 0,
                "live_after": 0,
            }
        )
    before = {
        k: {"selected": prefix + "01", "total": n, "recorded": 0, "tested": []}
        for k, (prefix, n) in audit.GROUPS.items()
    }
    after = deepcopy(before)
    after["latency"].update(recorded=1, tested=["Q02"])
    reconnect = {
        "mode": "speaker",
        "same_page": True,
        "call_number": 3,
        "prior_records_retained": True,
        "new_key": "Q02",
        "new_case_enabled": True,
        "before": before,
        "after": after,
    }
    stops[-1]["method"] = "dialogue_websocket_close"
    info = {
        "rows": [{"mode": r["mode"], "id": r["key"], "enabled": True} for r in entries[:-1]],
        "history": {"passed": True, "manual": stops[:2], "reconnect": reconnect, "disconnect": stops[-1]},
    }
    monkeypatch.setattr(audit_delivery, "read", lambda tag, kind, name: files[name])
    check = audit_delivery.retention_evidence
    assert check("devices", info) and not check("devices", {})
    stops[-1]["synthetic_calls_after"] = 4
    assert not check("devices", info)
    stops[-1]["synthetic_calls_after"] = 3
    after["latency"]["recorded"] = 2
    assert not check("devices", info)
    after["latency"]["recorded"] = 1
    files["speaker-disconnected-synthetic-export.json"]["records"][-1]["call_number"] = 2
    assert not check("devices", info)
