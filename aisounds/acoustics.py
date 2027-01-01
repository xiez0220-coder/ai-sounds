"""Reject leaked playout using a short, ephemeral reference on the CPU.
This supplements browser AEC. No microphone content is written to disk.
"""

import numpy as np


class EchoGuard:
    def __init__(self, mode):
        self.enabled = mode == "speaker"
        # At 8 kHz keep up to ~1 s for browser, output, acoustic and input delay.
        self.ref = np.zeros(8000, dtype=np.float32)
        self.recent = np.zeros(800, dtype=np.float32)
        self.live = 0
        self.peak = 0.0
        self.filtered = 0
        self.suppressed = 0
        self.last_corr = 0.0
        self.last_delay_ms = None
        self.tentative = None
        self.hits = 0
        self.rejected = 0

    def append(self, pcm):
        if not self.enabled:
            return
        a = np.frombuffer(pcm, dtype="<i2").astype("float32").reshape(-1, 3).mean(1)
        if np.max(np.abs(a)) > 70:
            self.live = 56
        elif self.live <= 0:
            return
        else:
            self.live -= 1
        self.ref[: -len(a)] = self.ref[len(a) :]
        self.ref[-len(a) :] = a

    def apply(self, pcm):
        self.last_corr = 0.0
        if not self.enabled or self.live <= 0:
            self.hits = 0
            return pcm, False
        x = np.frombuffer(pcm, dtype="<i2").astype("float32")
        down = x.reshape(-1, 2).mean(1)
        self.recent[: -len(down)] = self.recent[len(down) :]
        self.recent[-len(down) :] = down
        power = float(self.recent @ self.recent)
        if power < 800 * 35**2:
            self.hits = 0
            return pcm, False
        n = len(self.recent)
        corr = np.correlate(self.ref, self.recent, mode="valid")
        cumulative = np.concatenate(([0.0], np.cumsum(self.ref * self.ref, dtype=np.float64)))
        energy = cumulative[n:] - cumulative[:-n]
        scores = np.abs(corr) / np.sqrt(power * np.maximum(energy, 800 * 24**2))
        i = int(np.argmax(scores))
        peak = float(scores[i])
        self.peak = max(peak, self.peak)
        if peak < 0.64:
            self.hits = 0
            return pcm, False
        delay = round((len(self.ref) - i - n) / 8, 1)
        buf = self.ref[i + n - len(down) : i + n]
        scale = float(corr[i]) / max(float(energy[i]), 1.0)
        # Independent voiced vowels may have the same fundamental frequency.
        # A single high correlation in a large lag search is not evidence of
        # echo. Require both an attenuated path and a consistent signed gain.
        if not 0.002 <= abs(scale) <= 0.60:
            self.rejected += 1
            self.hits = 0
            return pcm, False
        steady = (
            self.tentative and abs(self.tentative[0] - delay) <= 6 and 0.5 <= scale / self.tentative[1] <= 2
        )
        self.hits = self.hits + 1 if steady else 1
        self.tentative = (delay, scale)
        err = down - buf * scale
        ratio = float((err @ err) / max(down @ down, 1))
        certain = peak > 0.965 and ratio < 0.04
        if not certain and (self.hits < 3 or ratio > 0.65):
            self.rejected += 1
            return pcm, False
        self.last_corr = peak
        self.last_delay_ms = delay
        if certain:
            self.suppressed += 1
            return bytes(len(pcm)), True
        self.filtered += 1
        return np.clip(x - np.repeat(buf, 2) * scale, -32768, 32767).astype("<i2").tobytes(), False

    def stats(self):
        return {
            "enabled": self.enabled,
            "peak": round(self.peak, 4),
            "filtered": self.filtered,
            "suppressed": self.suppressed,
            "unconfirmed": self.rejected,
            "delay_ms": self.last_delay_ms,
        }
