"""Validate the measurement logic without a device. python -m pytest tests/test_endurance.py"""

import pytest

from aisounds import rtc
from tools.endurance import totals


def test_input_recent_only_when_speech_sent(monkeypatch):
    clock = 15
    monkeypatch.setattr(rtc, "now", lambda: clock)
    out = rtc.Playout()
    gen = out.begin()
    out.feed(gen, b"\1" * rtc.FRAME * 10)
    out.take()
    assert out.speech_with_fresh_input == 0
    out.last_input_at = clock - 0.044
    out.take()
    out.hold = True
    out.take()
    assert out.speech_frames == 2 and out.speech_with_fresh_input == 1
    out.hold = False
    clock += 0.01
    out.take()
    assert out.speech_frames == 3 and out.speech_with_fresh_input == 1
    out.clear()
    assert out.take() == rtc.MUTE
    assert out.speech_frames == 3 and out.speech_with_fresh_input == 1


def record():
    rtc_info = {
        "received_frames": 45000,
        "send_frames": 45000,
        "speech_frames": 33000,
        "rx_while_tx": 33500,
        "speech_with_fresh_input": 32900,
        "local_only": True,
        "error": None,
        "lost": 0,
        "underruns": 0,
    }
    browser = {
        "lost": 0,
        "pc": "connected",
        "live": 1,
        "enabled": 1,
        "ctx": "running",
        "realMic": False,
        "received": 45000,
        "sent": 45000,
    }
    rows = [
        {
            "kind": "spoken",
            "ok": True,
            "index": i + 1,
            "latency_ms": 835,
            "interrupted": False,
            "complete": True,
        }
        for i in range(30)
    ]
    rows += [{"kind": "manual", "ok": True, "index": 31, "release_ms": 112, "job": {"verified": True}}]
    return {
        "seconds": 901,
        "initial": {"tts": 4, "llm": 6},
        "browser": browser,
        "stats": {"rtc": rtc_info},
        "rows": rows,
        "observations": [
            {"instances": {"tts": 4, "llm": 6}, "connected": True, "rss_mib": 1122} for _ in rows
        ],
    }


def test_steady_input_and_manual_interrupts():
    r = record()
    x = totals(r)
    assert x["strict"] and x["rtc_15min"] and x["turns"] == 30 and x["real_jobs"] == 1
    assert x["simultaneous_ratio"] == round(32900 / 33000, 5)
    r["rows"][0]["ok"] = False
    x = totals(r)
    assert x["rtc_15min"] and not x["strict"] and x["failed"] == [1]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("lost", 1),
        ("underruns", 1),
        ("local_only", False),
        ("speech_with_fresh_input", 33100),
        ("speech_with_fresh_input", 29000),
        ("received_frames", 30100),
        ("send_frames", 30100),
        ("error", "decoder"),
        ("speech_frames", 100),
    ],
)
def test_failed_continuity(field, value):
    r = record()
    r["stats"]["rtc"][field] = value
    assert not totals(r)["rtc_15min"]


def test_no_credit_for_short_or_unobserved_call():
    r = record()
    r["seconds"] = 899.99
    assert not totals(r)["rtc_15min"]
    r = record()
    r["observations"].pop()
    assert not totals(r)["rtc_15min"]
    r = record()
    r["observations"][12]["connected"] = False
    assert not totals(r)["rtc_15min"]
    r = record()
    r["observations"][12]["instances"]["llm"] = 7
    assert not totals(r)["rtc_15min"]
    r = record()
    r["browser"]["lost"] = None
    assert not totals(r)["rtc_15min"]


def test_warmup_does_not_count_toward_the_media_rate():
    r = record()
    r["initial_stats"] = {"rtc": {"received_frames": 250, "send_frames": 250}}
    r["initial_browser"] = {"received": 250, "sent": 250}
    result = totals(r)
    assert result["rtc_15min"]
    assert result["rx_fps"] == result["tx_fps"] == round(44750 / 901, 3)
    r["initial_stats"]["rtc"]["received_frames"] = 1250
    assert not totals(r)["rtc_15min"]


def test_unfinished_gap_counts_without_waiting_for_new_audio():
    assert rtc.gap_ms(0.02, 5.0, 6.2) == 1200
    assert rtc.gap_ms(1.2, 9.98, 10) == 1200
    assert rtc.gap_ms(0.0, None, 10) == 0


def test_delayed_sender_records_largest_gap(monkeypatch):
    import asyncio

    t = 12.0
    monkeypatch.setattr(rtc, "now", lambda: t)
    player = rtc.Playout()
    asyncio.run(player.recv())
    assert player.max_tx_gap == 0
    t = 14.0
    asyncio.run(player.recv())
    assert player.delayed == 1 and player.max_tx_gap == 2.0
    t = 14.05
    asyncio.run(player.recv())
    assert player.max_tx_gap == 2.0
