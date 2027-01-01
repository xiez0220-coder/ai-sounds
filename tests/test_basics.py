from __future__ import annotations

import struct

import pytest

from aisounds.paths import OUTPUT, PRIVATE, private_file
from aisounds.sound import metrics, pcm_from_wav, wav
from aisounds.text import plain_text, spoken
from tools.benchmark import percentile, playback
from tools.corpus import corpus
from tools.inspect_audio import distance


def test_original_frozen():
    bank = corpus()
    assert len(bank) == 30
    for key, words in {
        "D01": ["二零二六年十二月三十一日", "九点零五分"],
        "D02": ["三十条", "二十八条", "百分之九十三点三", "一点四五秒"],
        "D03": ["一二七点零点零点一", "八零八零", "八零八一"],
        "D04": ["零点一点七", "一千零二十四兆字节", "不要低于一吉字节"],
        "D05": ["二十九小时", "百分之二十五", "三十六点三小时", "一点八周"],
        "M01": ["二十四千赫兹", "十二份"],
        "M02": ["五千九百八十九兆字节", "五点二吉字节"],
        "R09": ["既不能", "也没法", "不放进"],
        "N06": ["不会"],
    }.items():
        out = spoken(bank[key][0])
        assert all(word in out for word in words)
    assert spoken("CPU 16,384 MiB") == "C P U 一万六千三百八十四兆字节"


def test_filter_fences_and_links():
    code = chr(96) * 3
    example = "**完成了。**\n" + code + "bash\necho 123\n" + code + "\n详见[记录](file:///D:/test) 。"
    assert plain_text(example) == "完成了。 详见记录 。"
    assert not plain_text(code + "txt\nabc\n" + code)
    assert not plain_text("~~~\nno\n~~~")
    assert not plain_text("   ")
    assert not plain_text("https://example.invalid/secret")
    assert not plain_text("    echo hidden")
    assert plain_text("未提交。\n~~~\n未闭合") == "未提交。"
    with pytest.raises(ValueError):
        plain_text("大" * 501)
    assert len(plain_text("大" * 500)) == 500


def test_file_paths():
    assert private_file(OUTPUT, "job-123", ".wav").is_relative_to(PRIVATE)
    for k in ("../voice", "..", "a\\b", "/abs", "a:bad", "a.wav", "*", ""):
        with pytest.raises(ValueError):
            private_file(OUTPUT, k, ".wav")


def test_wav():
    pcm = struct.pack("<h", 1000) * 7200
    data = wav(pcm)
    assert pcm_from_wav(data) == pcm
    assert metrics(pcm)["signal_ok"]
    assert not metrics(bytes(len(pcm)))["signal_ok"]
    with pytest.raises(ValueError):
        pcm_from_wav(data[:-2])
    with pytest.raises(ValueError):
        pcm_from_wav(wav(pcm, 16000))
    with pytest.raises(ValueError):
        wav(b"\x00")


def test_stats():
    assert playback([(0.1, 4800), (0.18, 4800), (0.26, 4800), (0.60, 4800)], 240)["gap_ms"] == 40
    assert playback([(0.1, 4800), (0.18, 4800), (0.26, 4800), (0.35, 4800)], 240)["gaps"] == 0
    assert percentile(range(1, 101), 95) == 95
    assert distance("没有", "有") == 1
