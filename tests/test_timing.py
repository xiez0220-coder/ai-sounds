"""Run python -m pytest tests/test_timing.py. No models or devices needed."""

import numpy as np
import pytest

from tools.audit_latency import speech_endpoint


class Blocks:
    def __init__(self, scores):
        self.scores = scores

    def reset(self):
        self.i = 0

    def feed(self, data):
        assert len(data) == 1024
        i = self.i
        self.i += 1
        return self.scores.get(i, 0)


def clip(second=1500):
    pcm = np.zeros(48000, dtype="<i2")
    pcm[2400:24000] = 5000
    pcm[second * 24 : second * 24 + 480] = 1200
    return pcm.tobytes()


def test_preparation_padding_is_not_part_of_a_real_isolated_click():
    # 37 covers 984..1016. 53,54 cover the 1500..1520 ms click.
    probe = Blocks({37: 0.93, 44: 0.35, 53: 0.04, 54: 0.03, 55: 0.24, 72: 0.3})
    t = speech_endpoint(clip(), probe, True)
    assert t["vad_range"] == [53, 54]
    assert t["energy_end_ms"] == 1520 and t["end_ms"] == 1000
    assert t["tail_window_ms"] == [1500, 1520]
    assert t["tail_probability"] == 0.04 and t["raw_full_tail_peak"] == 0.35
    assert t["gap_ms"] == 500


@pytest.mark.parametrize("second,score", [(1490, 0.01), (1500, 0.10), (1500, 0.95), (1510, 0.4)])
def test_keep_uncertain_or_adjacent_sound(second, score):
    t = speech_endpoint(clip(second), Blocks({37: 0.87, 53: score}), True)
    assert t["association"] == "energy" and t["end_ms"] == second + 20


def test_no_speech_marker_does_not_authorize_timing_correction():
    t = speech_endpoint(clip(), Blocks({}), True)
    assert t["association"] == "energy" and t["end_ms"] == 1520
