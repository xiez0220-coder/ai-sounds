"""Synthetic event replay only. Run python -m pytest -q tests/test_phrase_check.py.
Check the terminal for failures before preparing the private phrase inputs.
"""

from unittest.mock import AsyncMock

import pytest

from aisounds.sound import wav
from tools import phrase_check as phrases


def test_protocol_and_paths():
    assert phrases.digest(phrases.PHRASES) == phrases.PHRASES_SHA256
    assert {k: len(v) for k, v in phrases.PHRASES.items()} == {"stop": 5, "continue": 5, "redirect": 5}
    assert len({c["text"] for c in phrases.CASES.values()}) == 15
    for tag in ("../phrases-20270101-000000", "bank-20270101-000000", "phrases-20270101-000000/x"):
        with pytest.raises(ValueError):
            phrases.directory(tag)


def test_fixture_integrity(monkeypatch, tmp_path):
    def sources():
        for i, key in enumerate(phrases.CASES):
            pcm = (2000 + i).to_bytes(2, "little") * 4800
            yield key, wav(pcm), {}

    monkeypatch.setattr(phrases, "render", sources)
    phrases.prepare(tmp_path)
    rows, clips, digest = phrases.read_inputs(tmp_path)
    assert list(rows) == list(clips) == list(phrases.CASES)
    assert len(digest) == 64
    (tmp_path / "S01.wav").write_bytes(clips["C01"])
    with pytest.raises(ValueError, match="changed"):
        phrases.read_inputs(tmp_path)
    (tmp_path / "S01.wav").write_bytes(clips["S01"])
    file = tmp_path / "inputs.json"
    manifest = phrases.load_json(file)
    manifest["inputs"]["rows"]["S01"]["text"] = "changed"
    phrases.save_json(file, manifest)
    with pytest.raises(ValueError, match="manifest"):
        phrases.read_inputs(tmp_path)
    manifest["sha256"] = phrases.digest(manifest["inputs"])
    phrases.save_json(file, manifest)
    with pytest.raises(ValueError, match="changed"):
        phrases.read_inputs(tmp_path)


def packet(key):
    """Two clocks with a 1000 ms offset. Each audio millisecond is 48 frames."""
    stim = {"key": key, **phrases.CASES[key], "leading_ms": 50, "trailing_ms": 50, "duration_s": 0.5}
    inject = {
        "key": key,
        "level": phrases.LEVEL,
        "rate": 48000,
        "start": 300,
        "end": 700,
        "at": 1300,
        "until": 1700,
    }
    events = []

    def emit(kind, t, turn=1, **extra):
        event = {"type": kind, "observed": t + 1000, **extra}
        if kind in phrases.evidence.METER:
            event.update(frame=t * 48, frameMs=t, sampleRate=48000)
        else:
            event.update(turn_id=turn, sequence=len(events) + 1, session_id="session")
        events.append(event)

    def gate(t, cmd, samples=0):
        emit(
            "gate",
            t,
            command=cmd,
            closed=cmd in {"hold", "mute"},
            savedSamples=samples,
            bufferedSamples=samples,
        )

    emit("final", 0, text=stim["intro"], metrics={"typed": True})
    emit("thinking", 10, request_id="old")
    emit("synthesized", 55)
    gate(60, "play")
    emit("render_start", 100, rms=0.01)
    emit("activity", 380, overlap=True)
    emit("hold", 390)
    gate(400, "hold")
    emit("render_end", 400)
    if stim["kind"] == "continue":
        emit("resume", 760, reason="backchannel")
        gate(770, "resume", 960)
        emit("render_start", 770, rms=0.01)
        emit("replayed", 790, samples=960)
        emit("render_end", 850)
        emit("done", 880, request_id="old")
    else:
        emit("interrupted", 710, reason="recognized")
        gate(720, "mute")
        emit("released", 740, request_id="old")
        emit("final", 770, 2, metrics={"overlap": True}, text="语音")
        if stim["kind"] == "stop":
            emit("done", 830, 2, reason="stop_command")
        else:
            emit("thinking", 790, 2, request_id="new")
            emit("delta", 800, 2, text="回答")
            emit("synthesized", 830, 2)
            gate(840, "play")
            emit("render_start", 910, rms=0.01)
    return stim, events, inject


def replay(stim, events, inject, until=3000):
    owner, _ = phrases.evidence._ownership(events, "session", 0, set())
    return phrases.score(stim, events, inject, until, owner)


def test_full_mode_and_group_counts():
    rows = [replay(*packet(k)) for k in phrases.CASES]
    report = phrases.summarize(rows)
    assert report["passed"] and all(g["passed"] == 5 for g in report["groups"].values())
    assert not phrases.summarize(rows[:-1])["passed"]
    assert not phrases.summarize([rows[0], *rows[:-1]])["passed"]


def test_distinguish_absent_overlap_and_gap():
    stim, events, inject = packet("S01")
    assert phrases.score(stim, events, None, 3000, True)["overlap"] == "not_injected"
    events[8].update(frame=250 * 48, frameMs=250)
    none = replay(stim, events, inject)
    assert not none["passed"] and none["overlap"] == "none"
    events[8].update(frame=400 * 48, frameMs=400)
    events[4].update(frame=350 * 48, frameMs=350, observed=1350)
    gap = replay(stim, events, inject)
    assert gap["behavior_ok"] and not gap["passed"] and gap["overlap"] == "after_gap"
    assert gap["overlap_ms"] == 50


@pytest.mark.parametrize("fault", ["short", "thinking", "gate", "audio", "missing_ack", "missing_release"])
def test_stop_must_be_acknowledged_and_remain_silent(fault):
    stim, events, inject = packet("S03")
    until = 3000
    if fault == "short":
        until = 2829
    elif fault == "thinking":
        events.append({**events[1], "sequence": 100, "turn_id": 2, "request_id": "new", "observed": 1999})
    elif fault == "gate":
        events.append({**events[3], "frame": 48000, "frameMs": 1000, "observed": 2000})
    elif fault == "audio":
        events.append({**events[4], "frame": 48000, "frameMs": 1000, "observed": 2000})
    elif fault == "missing_ack":
        events.pop()
    else:
        events.remove(next(e for e in events if e["type"] == "released"))
    assert not replay(stim, events, inject, until)["passed"]


@pytest.mark.parametrize("fault", ["overflow", "missing", "off_by_one", "noise", "unplayed"])
def test_continue_requires_real_recovery(fault):
    stim, events, inject = packet("C04")
    if fault == "overflow":
        events.append({**events[12], "type": "replay_overflow", "observed": 2000})
    elif fault == "missing":
        events.pop(12)
    elif fault == "off_by_one":
        events[12]["frame"] += 1
        events[12]["frameMs"] += 1 / 48
    elif fault == "noise":
        events[9]["reason"] = "noise"
    else:
        events.pop(13)
        events.pop(11)
    assert not replay(stim, events, inject)["passed"]


@pytest.mark.parametrize(
    "fault", ["cross_session", "old_turn", "same_request", "typed", "no_sound", "weak"]
)
def test_redirect_requires_unique_spoken_turn_and_new_output(fault):
    stim, events, inject = packet("R05")
    if fault == "cross_session":
        events[-3]["session_id"] = "other"
    elif fault == "old_turn":
        events[-3]["turn_id"] = 1
    elif fault == "same_request":
        events[-5]["request_id"] = "old"
    elif fault == "typed":
        events[-6]["metrics"]["typed"] = True
    elif fault == "no_sound":
        events.pop()
    else:
        events[-1]["rms"] = 0
    assert not replay(stim, events, inject)["passed"]


async def test_wait_for_stop_before_observation():
    stim, events, inject = packet("S02")
    lab = AsyncMock()
    lab.index.return_value = 0
    lab.typed.return_value = events[1]
    lab.wait.side_effect = [events[4], events[-1]]
    lab.overlap.return_value = inject
    lab.snapshot.return_value = (events, {"observed_until_ms": 3000})
    evidence = await phrases.capture(lab, stim, b"fixture", 0)
    assert evidence["injection"] == inject
    assert lab.wait.await_args.kwargs["reason"] == "stop_command"
    assert lab.quiet.await_args.args[0] >= phrases.MIN_QUIET_MS
