"""Run python -m pytest tests/test_acoustics.py for short, offline PCM checks."""

import numpy as np

from aisounds.acoustics import EchoGuard


def test_clear_copy_and_louder_near_vowel_are_distinct():
    rng = np.random.default_rng(90)
    frames = rng.integers(-2200, 2200, (14, 160), dtype=np.int16) * 4
    for gain in [0.18, -0.14, 0.9, 1.32]:
        guard = EchoGuard("speaker")
        for f in frames:
            guard.append(np.repeat(f, 3).astype("<i2").tobytes())
            mic = np.repeat(f * gain, 2).astype("<i2").tobytes()
            actual, muted = guard.apply(mic)
        if abs(gain) < 0.6:
            assert muted and actual == bytes(len(mic))
        else:
            assert not muted and actual == mic
        for _ in range(58):
            guard.append(bytes(960))
        assert guard.apply(mic) == (mic, False)
        assert guard.last_corr == 0


def test_one_similar_syllable_does_not_erase_near_sound():
    rng = np.random.default_rng(2027)
    guard = EchoGuard("speaker")
    r = rng.normal(0, 5000, 160).astype("<i2")
    x = (r * 0.2 + rng.normal(0, 630, 160)).astype("<i2")
    guard.append(np.repeat(r, 3).tobytes())
    near = np.repeat(x, 2).tobytes()
    assert guard.apply(near) == (near, False)
    assert guard.peak > 0.65 and guard.last_corr == 0


def test_headset_does_not_touch_mic():
    guard = EchoGuard("headset")
    pcm = np.arange(320, dtype="<i2").tobytes()
    assert guard.apply(pcm) == (pcm, False)
    assert not guard.stats()["enabled"]
