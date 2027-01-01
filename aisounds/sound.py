"""PCM s16le, 24 kHz, mono. Reuse the same framing for CLI, tests and browser."""

from __future__ import annotations

import io
import math
import wave

from .paths import RATE


def wav(pcm: bytes, rate: int = RATE) -> bytes:
    if len(pcm) % 2 or not pcm:
        raise ValueError("incomplete PCM")
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(pcm)
    return bio.getvalue()


def pcm_from_wav(data: bytes, rate: int = RATE) -> bytes:
    with wave.open(io.BytesIO(data), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getcomptype()) != (1, 2, rate, "NONE"):
            raise ValueError("unexpected wave format")
        pcm = w.readframes(w.getnframes())
        if not pcm or len(pcm) != w.getnframes() * 2:
            raise ValueError("truncated WAV")
        return pcm


def metrics(pcm: bytes, rate: int = RATE):
    import numpy as np

    x = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
    if len(x) < rate // 10:
        raise ValueError("clip too short")

    def db(y):
        return round(20 * math.log10(max(1e-7, float(np.sqrt(np.mean(y * y))))), 2)

    frame = rate // 100
    env = np.sqrt(np.mean(x[: len(x) // frame * frame].reshape(-1, frame) ** 2, axis=1))
    voiced = np.flatnonzero(env > max(0.005, float(env.max()) * 0.04))
    level = db(x)
    peak = round(float(np.abs(x).max()), 5)
    clip = round(float((np.abs(x) >= 0.9999).mean()), 6)
    return {
        "duration_s": round(len(x) / rate, 4),
        "rms_db": level,
        "peak": peak,
        "clip_fraction": clip,
        "last_20ms_db": db(x[-2 * frame :]),
        "leading_ms": int(voiced[0] * 10) if len(voiced) else None,
        "trailing_ms": int((len(env) - 1 - voiced[-1]) * 10) if len(voiced) else None,
        "signal_ok": bool(peak > 0.015 and level > -52 and clip < 0.01 and len(voiced) > 8),
    }


def at_16k(pcm: bytes, source_rate: int = RATE):
    import numpy as np
    import soxr

    x = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
    return soxr.resample(x, source_rate, 16000, quality="HQ") if source_rate != 16000 else x
