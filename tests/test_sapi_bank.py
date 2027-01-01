"""Exercise the SAPI fixture format entirely in memory. No synthesis or device access."""

from types import SimpleNamespace

import numpy as np
import pytest

from aisounds.sound import pcm_from_wav, wav
from tools import sapi_bank


def test_resample_and_pad():
    samples = np.zeros(11025, dtype="<i2")
    samples[2205:8820] = 9000
    pcm, origin = sapi_bank.convert(wav(samples.tobytes(), 22050))
    assert origin["native_hz"] == 22050
    assert len(pcm) == 24000
    assert pcm_from_wav(wav(pcm)) == pcm
    partial = b"\x01\x00" * 2401
    padded, _ = sapi_bank.convert(wav(partial))
    assert padded == partial + bytes(478)


def test_fixed_cases_and_pause_samples():
    class MemoryFiles(dict):
        def __truediv__(self, name):
            return SimpleNamespace(read_bytes=lambda: self[name])

    prompt_ids = dict(sapi_bank._utterances())
    assert len(prompt_ids) == 90
    ms = sapi_bank.BYTES_PER_MS
    pulse = b"\x10\x20" * (ms * 100)
    fixture = bytes(20 * ms) + pulse + bytes(30 * ms)
    sources = {k: (fixture, {}) for k in prompt_ids}
    rows, files = {}, MemoryFiles()
    for k, row, data in sapi_bank._assemble(sources):
        rows[k] = row
        files[row["file"]] = data
        if k.startswith("P"):
            pause_ms = sapi_bank.PLAN["pause"][int(k[1:]) - 1]["ms"]
            gap = bytes(ms * pause_ms)
            assert row["gap_start_ms"] == 250 and row["gap_ms"] == pause_ms
            assert pcm_from_wav(data) == bytes(50 * ms) + pulse + gap + pulse + bytes(50 * ms)
    assert len(rows) == len(files) == 80
    sapi_bank.verify(files, rows)
    rows["P10"]["gap_ms"] += 1
    with pytest.raises(ValueError, match="incorrect pause"):
        sapi_bank.verify(files, rows)


def test_silent_source_rejected():
    sources = {"Q01": (bytes(24000), {})}
    with pytest.raises(ValueError, match="insufficient signal"):
        next(sapi_bank._assemble(sources))
