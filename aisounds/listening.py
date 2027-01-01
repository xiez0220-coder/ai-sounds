"""Nonblocking microphone state machine for 20 ms, signed 16-bit mono frames.
A decision is valid only while the recognizer still observes the same silence.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from time import perf_counter as now

import numpy as np

from .acoustics import EchoGuard
from .recognition import FinalRecognizer, PartialRecognizer
from .turns import (
    EndDetector,
    Silero,
    brief_feedback,
    compact,
    corroborated_stop,
    endpoint_ms,
    feedback,
    samples,
    stop_request,
    uncertain_syllable,
)


class LocalSpeech:
    def __init__(self):
        self.vad = Silero()
        self.stt = FinalRecognizer.for_dialogue()
        self.online = PartialRecognizer()
        self.turn = EndDetector()
        self.stt_lock = asyncio.Lock()
        self.partial_lock = asyncio.Lock()
        self.turn_lock = asyncio.Lock()

    def warm(self):
        empty = bytes(32000)
        self.stt(samples(empty))
        self.turn(empty)
        self.online.feed(self.online.stream(), samples(empty), True)

    async def locked(self, lock, fn, *args):
        async with lock:
            work = asyncio.create_task(asyncio.to_thread(fn, *args))
            try:
                return await asyncio.shield(work)
            except asyncio.CancelledError:
                await work
                raise

    async def recognize(self, pcm):
        return await self.locked(self.stt_lock, self.stt, samples(pcm))

    async def predict(self, pcm):
        return await self.locked(self.turn_lock, self.turn, pcm)

    async def partial(self, stream, pcm):
        return await self.locked(self.partial_lock, self.online.feed, stream, samples(pcm))


@dataclass
class Utterance:
    start: float
    data: bytearray
    stream: object
    overlap: bool = False
    last_voice: float = 0.0
    revision: int = 0
    evaluated: int = -1
    partial_text: str = ""
    silence: int = 0
    voice_frames: int = 0
    vad_frames: int = 0
    sent: int = 0
    interim: asyncio.Task | None = None
    decision: asyncio.Task | None = None
    preview: asyncio.Task | None = None
    preview_text: str = ""
    confirmed: bool = False
    stop_pending: bool = False
    holding: bool = False
    hold_at: float | None = None
    final_text: str | None = None
    eot: float = 0
    infer_ms: float = 0
    wait: int = 0
    reason: str = ""


def even_ms(d):
    return round(d * 1000, 1)


class Listener:
    def __init__(self, session, model, mode):
        self.session = session
        self.model = model
        self.model.vad.reset()
        self.echo = EchoGuard(mode)
        self.session.peer.out.tap = self.echo.append
        # Preserve unvoiced leading consonants while the VAD accumulates confidence.
        self.frames = deque(maxlen=20)
        self.recent = deque(maxlen=5)
        self.onsets = deque(maxlen=4)
        self.ambient = 0.00045
        self.segment = None
        self.tasks = set()
        self.closed = False
        self.muted = False
        self.level_floor = 0.0022
        self.error = None
        self.last_metrics = None

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)

        def done(t):
            self.tasks.discard(t)
            if not t.cancelled() and (error := t.exception()):
                self.error = type(error).__name__
                self.session.internal_error(error)

        task.add_done_callback(done)
        return task

    def reset(self):
        self.frames.clear()
        self.recent.clear()
        self.onsets.clear()
        self.model.vad.reset()
        self.segment = None

    def receive(self, pcm):
        if self.closed or self.muted or not self.session.ready:
            return
        t = now()
        pcm, echo = self.echo.apply(pcm)
        x = samples(pcm)
        rms = float(np.sqrt(x @ x / max(1, len(x))))
        p = self.model.vad.feed(pcm)
        energetic = not echo and rms > self.level_floor
        high = not echo and rms > max(self.level_floor * 2.2, 0.0055)
        self.frames.append(pcm)
        self.recent.append(high)
        s = self.segment
        if not s:
            # A quiet consonant may precede the first voiced phoneme. In a
            # quiet room, a sustained increase above the local floor can
            # provisionally hold speech. It cannot confirm an interruption.
            self.onsets.append(not echo and rms > max(0.0023, self.ambient * 4))
            if p < 0.12:
                self.ambient = max(0.00015, 0.965 * self.ambient + 0.035 * min(rms, 0.025))
            if p < 0.12 and not high:
                self.level_floor = min(0.009, max(0.0019, self.level_floor * 0.985 + rms * 0.027))
            # During playout a provisional gate may precede final word recognition.
            overlap = self.session.in_reply
            if not (
                (energetic and p > 0.48)
                or (
                    overlap
                    and self.echo.last_corr < 0.45
                    and ((high and sum(self.recent) >= 3) or (self.onsets[-1] and sum(self.onsets) >= 3))
                )
            ):
                return
            s = Utterance(
                start=t,
                data=bytearray(b"".join(self.frames)),
                stream=self.model.online.stream(),
                overlap=overlap,
                last_voice=t,
            )
            self.segment = s
            self.onsets.clear()
            self.session.activity(s)
            if overlap:
                s.holding = True
                s.hold_at = t
                self.session.hold(s)
        else:
            s.data.extend(pcm)
        if (energetic and p > 0.24) or high and not echo:
            s.voice_frames += 1
            if p > 0.45:
                s.vad_frames += 1
            if s.silence:
                s.revision += 1
                s.final_text = None
                s.stop_pending = False
                s.evaluated = -1
            s.silence = 0
            s.last_voice = t
        else:
            s.silence += 20
        if s.voice_frames >= 2 and len(s.data) - s.sent >= 6400 and (not s.interim or s.interim.done()):
            chunk = bytes(s.data[s.sent :])
            s.sent = len(s.data)
            s.interim = self.spawn(self.interim(s, chunk))
        age = (t - s.start) * 1000
        if age > 520 and not s.vad_frames and p < 0.1:
            # Continuous fan noise should never hold a reply for 30 seconds.
            self.level_floor = max(self.level_floor, min(0.035, rms * 1.15))
            self.ambient = max(self.ambient, min(0.035, rms))
            self.discard(s, "stationary_noise")
            return
        if s.holding and age > 1450 and s.voice_frames >= 32 and s.vad_frames > 4:
            self.confirm(s, "sustained_voice")
        if s.holding and s.preview is None and age >= 420 and s.vad_frames > 3 and s.silence < 60:
            s.preview = self.spawn(self.preview(s))
        if age > 30000:
            self.commit(s, s.partial_text, "length_limit")
            return
        if s.silence >= 100 and (s.voice_frames < 3 or not s.vad_frames) and age > 200:
            self.discard(s, "noise")
            return
        if s.silence >= 80 and s.evaluated != s.revision and (not s.decision or s.decision.done()):
            s.evaluated = s.revision
            s.decision = self.spawn(self.finalize(s, s.revision, bytes(s.data)))
        if s.stop_pending and s.holding and s.silence >= 300:
            self.confirm(s, "stop_phrase")
        if s.final_text is not None and s.silence >= s.wait:
            self.commit(s, s.final_text, "endpoint")

    async def interim(self, s, chunk):
        value = await self.model.partial(s.stream, chunk)
        if self.segment is s and value and value != s.partial_text:
            s.partial_text = value
            self.session.emit("partial", text=value)
            if s.holding and len(compact(value)) > 3 and not feedback(value):
                self.confirm(s, "partial")

    async def preview(self, s):
        text = await self.model.recognize(bytes(s.data))
        if self.segment is not s or not s.holding:
            return
        s.preview_text = text
        t = compact(text)
        if t.startswith(
            ("停", "请停", "不要", "别说", "等一", "换一", "不对", "打住", "暂停", "打断", "等等")
        ):
            self.confirm(s, "stop_phrase")

    async def finalize(self, s, rev, clip):
        started = now()
        text, prob = await asyncio.gather(
            self.model.recognize(clip), self.model.predict(clip), return_exceptions=True
        )
        if self.segment is not s or s.revision != rev:
            return
        # A failed endpoint is already marked as evaluated. Release any
        # provisional hold now, without committing a stale partial transcript.
        for result in (text, prob):
            if isinstance(result, BaseException):
                self.discard(s, "recognition_failed")
                raise result
        s.infer_ms = even_ms(now() - started)
        s.final_text = text.strip()
        s.eot = round(prob, 4)
        s.wait = endpoint_ms(text, prob, s.overlap)
        # A polite trailing clause can arrive after a short pause. Cancel the
        # old answer promptly, but keep transcribing before opening a new turn.
        t = compact(text)
        s.stop_pending = bool(s.overlap and len(t) >= 2 and stop_request(t) and not t.endswith("谢谢"))
        if s.stop_pending:
            s.wait = max(s.wait, 680)
            if s.holding and s.silence >= 300:
                self.confirm(s, "stop_phrase")
        if s.overlap and not s.confirmed and (brief_feedback(text, s.partial_text) or not compact(text)):
            s.wait = 160
        if s.silence >= s.wait:
            self.commit(s, text, "endpoint")

    def confirm(self, s, reason):
        if not s.holding:
            return
        s.confirmed = True
        s.holding = False
        self.session.interrupt(s, reason)

    def discard(self, s, reason, text=""):
        if self.segment is not s:
            return
        self.segment = None
        if s.holding:
            self.session.resume(s, reason, text)
        else:
            self.session.emit("ignored", reason=reason)
        self.frames.clear()
        self.recent.clear()

    def commit(self, s, text, reason):
        if self.segment is not s:
            return
        if not compact(text):
            self.discard(s, "empty")
            return
        if s.overlap and not s.confirmed and brief_feedback(text, s.partial_text):
            self.discard(s, "backchannel" if feedback(text) else "backchannel_consensus", text)
            return
        speech = even_ms(s.last_voice - s.start)
        hint = corroborated_stop(text, s.partial_text, s.preview_text) if s.overlap else None
        if (
            s.holding
            and self.echo.enabled
            and self.echo.live
            and not hint
            and uncertain_syllable(text, s.partial_text, s.preview_text, speech)
        ):
            self.discard(s, "uncertain_overlap", text)
            return
        if s.holding:
            self.confirm(s, "recognized")
        self.segment = None
        self.recent.clear()
        self.frames.clear()
        self.last_metrics = {
            "eot": s.eot,
            "stt_and_eot_ms": s.infer_ms,
            "threshold_ms": s.wait,
            "endpoint_ms": even_ms(now() - s.last_voice),
            "speech_ms": speech,
            "voice_frames": s.voice_frames,
            "vad_frames": s.vad_frames,
            "stop_evidence": hint,
            "final_reason": reason,
            "overlap": s.overlap,
        }
        self.session.heard(text, s.last_voice, self.last_metrics)

    def mute(self, value):
        self.muted = bool(value)
        if self.segment and self.segment.holding:
            self.session.resume(self.segment, "muted", "")
        self.reset()

    async def close(self):
        self.closed = True
        self.segment = None
        work = list(self.tasks)
        for t in work:
            t.cancel()
        if work:
            await asyncio.gather(*work, return_exceptions=True)
        self.session.peer.out.tap = None
