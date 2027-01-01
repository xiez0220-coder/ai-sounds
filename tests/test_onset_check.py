"""In-memory tests. python -B -m pytest -p no:cacheprovider tests/test_onset_check.py"""

from hashlib import sha256
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest

from tools import onset_check as check


def test_cli_reproduces_original_defaults_and_confirmation_flags():
    original = check.options([])
    assert original.context_ms == 100 and not original.holdout and not original.primary_only
    confirm = check.options(["--context-ms", "740", "--holdout", "--primary-only"])
    assert confirm.context_ms == 740 and confirm.holdout and confirm.primary_only
    assert not set(check.BANKS) & set(check.HOLDOUT_BANKS)


@pytest.mark.parametrize("arg", ["59", "1001", "100.5", "nan"])
def test_cli_rejects_out_of_range_context(arg):
    with pytest.raises(SystemExit):
        check.options(["--context-ms", arg])


def test_other_banks_and_aliases_rejected_before_read(monkeypatch):
    loader = Mock(side_effect=AssertionError("not an allowed bank"))
    monkeypatch.setattr(check, "load_json", loader)
    with pytest.raises(SystemExit):
        check.options(["--bank", "bank-20270101-999999"])
    for holdout, other in [(False, check.HOLDOUT_BANKS[0]), (True, check.BANKS[0])]:
        for bank in (other, "../" + other, "bank-20270101-999999"):
            with pytest.raises(ValueError, match="unexpected source"):
                next(check.fixtures(bank, "", {}, holdout=holdout))
    loader.assert_not_called()


def test_context_retains_weak_onset_and_pads_both_short_edges():
    x = np.zeros(16 * 500, dtype=np.float32)
    x[16 * 22] = 1e-4  # unvoiced onset before the annotated energy marker
    x[16 * 140 : 16 * 460] = 0.1
    x[-1] = -0.001
    y = check.window(x, 140, 40, 300)
    assert y.dtype == np.float32 and len(y) == (300 + 320 + 80) * 16
    assert not y[: 160 * 16].any() and not y[-40 * 16 :].any()
    np.testing.assert_array_equal(y[160 * 16 : -40 * 16], x)
    _, bounds = check._extract(x, 140, 40, 300)
    assert bounds == {
        "source_samples": 8000,
        "source_start": 0,
        "source_stop": 8000,
        "left_zeros": 2560,
        "right_zeros": 640,
        "clip_onset": 4800,
        "clip_end": 9920,
    }


@pytest.mark.parametrize("pre", check.PRE_MS)
def test_window_uses_original_audio_and_preserves_internal_silence(pre):
    x = np.arange(16 * 1900, dtype=np.float32)
    x[16 * 750 : 16 * 1200] = 0
    y = check.window(x, 600, 250, pre)
    np.testing.assert_array_equal(y, x[(600 - pre) * 16 : 1730 * 16])
    _, bounds = check._extract(x, 600, 250, pre)
    assert bounds["source_start"] == (600 - pre) * 16 and bounds["source_stop"] == 1730 * 16
    assert bounds["left_zeros"] == bounds["right_zeros"] == 0


@pytest.mark.parametrize("lead,tail", [(-1, 0), (100, 0), (80, 21), (None, 10)])
def test_invalid_markers_rejected(lead, tail):
    with pytest.raises(ValueError):
        check.window(np.zeros(1600), lead, tail, 300)


def test_scoring_distinguishes_punctuation_homophones_and_initial_deletion():
    punct = check.score("水结冰。", "水结冰")
    assert not punct["literal"] and punct["exact"] and punct["phone_error"] == 0
    sub = check.score("水结冰。", "水结病")
    assert not sub["exact"] and sub["phone_error"] == 0 and not sub["only_first_deleted"]
    drop = check.score("水结冰。", "结冰")
    assert drop["only_first_deleted"] and drop["phone_error"] == 0.3333
    assert check.score("水结冰。", "")["phone_error"] == 1


@pytest.mark.parametrize("context_ms", [60, 100, 740, 1000])
def test_both_decoders_receive_identical_clips_and_failures_stay_in_denominator(monkeypatch, context_ms):
    calls = []
    target = context_ms

    class Stub:
        def __init__(self, threads, focus, context_ms):
            assert threads == 2 and context_ms == target
            self.focus = focus
            self.items = iter(["水结冰", ""] if focus else ["结冰", "嗯"])

        def __call__(self, clip):
            calls.append((self.focus, clip.copy()))
            clip[:] = -1
            text = next(self.items)
            if not text:
                raise RuntimeError("recognizer failure")
            return text

    monkeypatch.setattr(check, "FinalRecognizer", Stub)
    folder = MagicMock()
    folder.__truediv__.return_value.exists.return_value = False
    clip = np.ones(8000, dtype=np.float32)
    examples = [
        ({"key": key, "expected": text, "leading_ms": 0, "trailing_ms": 0}, clip)
        for key, text in (("Q01", "水结冰。"), ("B01", "嗯。"))
    ]
    rows = check.compare(examples, 300, folder, context_ms=context_ms)
    assert [method for method, _ in calls] == [False, False, True, True]
    for a, b in zip(calls[:2], calls[2:], strict=True):
        np.testing.assert_array_equal(a[1], b[1])
    for row in rows:
        assert row["input_sha256"] == sha256(calls[0][1].tobytes()).hexdigest()
        assert row["focus_marker_ms"] == context_ms
        assert row["focus_retained_pre_ms"] == 60
        assert row["focus_left_pad_ms"] == context_ms - 60
    result = check.summarize(rows)
    assert result["n"] == 2
    assert result["fixed"] == ["Q01"] and result["regressed"] == ["B01"]
    assert result["focus"]["decode_errors"] == ["B01"]
    assert result["focus"]["phone_error"] == 0.25
    assert result["focus"]["mean_phone_error"] == 0.5


def test_confirm_command_selects_only_two_sources_and_one_window(monkeypatch):
    observed, saved = [], {}
    folder = MagicMock()
    monkeypatch.setattr(check, "CHECKS", folder)
    monkeypatch.setattr(check, "verify_roots", lambda **kw: None)
    monkeypatch.setattr(check, "save_json", lambda path, obj: saved.update(obj))

    def fixtures(bank, digest, plan, *, holdout):
        assert holdout is True
        observed.append(bank)
        for prefix, (field, count) in check.GROUPS.items():
            for i, text in enumerate(plan[field], 1):
                yield {"bank": bank, "key": f"{prefix}{i:02}", "expected": text}

    def compare(inputs, pre, folder, *, context_ms):
        assert pre == 300 and context_ms == 740 and len(inputs) == 140
        rows = []
        for item in inputs:
            scores = {**check.score(item["expected"], item["expected"]), "ms": 50, "error": None}
            rows.append({**item, "focus_retained_pre_ms": 60, "original": scores, "focus": scores})
        return rows

    monkeypatch.setattr(check, "fixtures", fixtures)
    monkeypatch.setattr(check, "compare", compare)
    check.main(["--holdout", "--primary-only", "--context-ms", "740"])
    assert tuple(observed) == check.HOLDOUT_BANKS
    assert saved["pre_ms"] == (300,) and saved["context_ms"] == 740
    assert len(saved["rows"]) == 140
    counts = {k: r["n"] for k, r in saved["combined"]["300"].items()}
    assert counts == {"all": 140, "Q": 60, "I": 40, "B": 40, "numbers": 20, "watch": 6}
