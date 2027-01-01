"""Check the fixed QA plan, measurement gates and archive paths without speech hardware."""

from hashlib import sha256
from types import SimpleNamespace

import pytest

from tools.duplex_check import case_list, exact_set, percentiles, recovery, summarize
from tools.mic_bank import DIGEST, FILE, PLAN, key
from tools.provision import inside


def test_plan():
    assert not exact_set([{"key": "I01"}] * 20, "I", 20)
    e = [{"type": "gate", "command": "resume", "savedSamples": 384}]
    assert not recovery(e)["complete"]
    e.append({"type": "replayed", "samples": 384})
    assert recovery(e)["complete"]
    assert not recovery(e + [{"type": "replay_overflow"}])["complete"]
    assert DIGEST == sha256(FILE.read_bytes()).hexdigest()
    assert sum(len(PLAN[k]) for k in ("latency", "interrupt", "pause", "feedback")) == 80
    assert len(set(PLAN["latency"])) == 30
    assert len(case_list(SimpleNamespace(suite="scenes"))) == 60
    assert key("latency", 0) == "Q01" and key("pause", 9) == "P10"


def test_fails_closed_and_measures_tail():
    assert percentiles(range(1, 21)) == {"n": 20, "p50": 10.5, "p95": 19, "maximum": 20}
    rows = [
        {
            "mode": "headset",
            "case": "latency",
            "key": "Q01",
            "ok": True,
            "generated": {},
            "first_render_ms": 770,
            "streamed_before_final": False,
            "speech_before_final": False,
            "phone_error": 0.0,
        }
    ]
    status = summarize(rows)["headset"]
    assert not status["latency_passed"] and not status["scenes_passed"]
    assert status["delay"]["n"] == 1 and status["silence"]["n"] == 0


@pytest.mark.parametrize("name", ["../x", "x/../../y", "c:/bad", "/unsafe", "dir\\file", "x:secret", ""])
def test_reject_non_local_members(tmp_path, name):
    with pytest.raises(ValueError):
        inside(tmp_path, name)
    assert inside(tmp_path, "one/f.txt") == tmp_path / "one" / "f.txt"


def test_injection_phase_only_changes_the_wait():
    from tools.duplex_check import overlap_delay_ms

    sample = {"leading_ms": 140}
    assert overlap_delay_ms(9, sample, False) == 430
    assert overlap_delay_ms(9, sample, True) == 278
    assert sample == {"leading_ms": 140}
    assert overlap_delay_ms(9, None, True) == 430
    assert overlap_delay_ms(0, {"leading_ms": 300}, True) == 0
    for i in range(20):
        assert overlap_delay_ms(i, sample, True) + 152 == 280 + 75 * (i % 7)


def test_uniform_early_overlap_preserves_waveform_lead_and_echo_timing():
    from tools.duplex_check import overlap_delay_ms

    for i in range(20):
        for lead in (0, 90, 180, 230):
            target = 260 + 20 * (i % 7)
            stim = {"leading_ms": lead}
            delay = overlap_delay_ms(i, stim, False, early=True)
            assert delay + lead + 12 == target
            assert overlap_delay_ms(i, stim, True, early=True) == delay
            assert stim == {"leading_ms": lead}
        assert overlap_delay_ms(i, None, True, early=True) == 280 + 75 * (i % 7)
    assert overlap_delay_ms(0, {"leading_ms": 500}, True, early=True) == 0
