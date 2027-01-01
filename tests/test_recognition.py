"""Check the input boundary without loading neural models. python -m pytest tests/test_recognition.py"""

import numpy as np
import pytest

from aisounds.recognition import focus_onset


@pytest.mark.parametrize("leading", [0, 2, 6, 11, 20, 30, 40, 50])
def test_normalized_preroll_keeps_identical_speech_and_trailing_silence(leading):
    rng = np.random.default_rng(250)
    voice = rng.uniform(-0.03, 0.03, 9000).astype("f")
    voice[3000:5500] = 0
    raw = np.pad(voice, (160 * leading, 1600))
    before = raw.copy()
    sound, pad = focus_onset(raw)
    aligned = np.pad(sound, (pad, 0))
    expected = np.pad(voice, (1600, 1600))
    assert np.array_equal(aligned, expected)
    assert np.array_equal(raw, before)


def test_do_not_delete_unvoiced_lead():
    x = np.zeros(48000, dtype="f")
    x[6400 - 860 : 6400] = 0.00032
    x[6400:12000] = 0.1
    trimmed, pad = focus_onset(x)
    assert np.count_nonzero(trimmed) == np.count_nonzero(x)
    assert pad == 640


@pytest.mark.parametrize("size", [0, 100, 1600, 16000])
def test_no_amplification_or_cropping_when_there_is_no_onset(size):
    x = np.zeros(size, dtype="f")
    trimmed, pad = focus_onset(x)
    assert trimmed is x and pad == 1920


def test_keep_noisy_room_and_all_internal_pauses():
    x = np.zeros(64000, dtype="f")
    x[:1400] = 0.004
    x[45000:51000] = 0.075
    data, pad = focus_onset(x)
    assert np.array_equal(data, x) and pad == 1600


@pytest.mark.parametrize("lead", [0, 10, 180, 300, 470, 550])
def test_context_is_added_digitally_without_waiting_for_microphone(lead):
    voiced = np.ones(4800, dtype="f") * 0.04
    raw = np.pad(voiced, (lead * 16, 1600))
    trimmed, padding = focus_onset(raw, 740)
    assert np.array_equal(np.pad(trimmed, (padding, 0)), np.pad(voiced, (740 * 16, 1600)))
    earlier, original = focus_onset(raw)
    assert np.array_equal(earlier, trimmed)
    assert padding - original == 640 * 16


@pytest.mark.parametrize("bad", [-1, 59, 1001, 1.4, False])
def test_bad_context(bad):
    with pytest.raises(ValueError):
        focus_onset(np.ones(8000, dtype="f"), bad)
