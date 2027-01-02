"""One local duplex session. WS controls and isolated jobs, WebRTC media."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from contextlib import suppress
from time import monotonic
from time import perf_counter as now

import aiohttp
from aiohttp import web

from .brain import Timeline, speak_answer, stream_answer
from .gateway import socket_protocol
from .jobs import Ledger
from .listening import Listener, LocalSpeech, even_ms
from .llm import create_llm
from .paths import VOICE
from .rtc import BrowserPeer
from .security import Problem, exact, voice_id
from .text import plain_text
from .turns import compact, stop_request
from .voices import DEFAULT_STYLE, cfg_value, style_spec


class Front:
    def __init__(self, gateway):
        self.gateway = gateway
        self.llm = create_llm(gateway.tag, gateway.idle, getattr(gateway, "llm_config", None))
        self.models = None
        self.current = None
        self.load_lock = asyncio.Lock()
        self.model_task = None
        self.closing = False

    async def prepare_llm(self, config):
        if self.current is not None:
            raise Problem(409, "session_in_use")
        replacement = create_llm(self.gateway.tag, self.gateway.idle, config)
        await self.llm.stop()
        return replacement

    async def speech(self):
        async with self.load_lock:
            if self.models:
                return self.models

            def load():
                model = LocalSpeech()
                try:
                    model.warm()
                except Exception:
                    model.turn.close()
                    raise
                return model

            if not self.model_task:
                self.model_task = asyncio.create_task(asyncio.to_thread(load))
            try:
                self.models = await asyncio.shield(self.model_task)
            except Exception:
                self.model_task = None
                raise
            return self.models

    async def warm(self):
        async def llm():
            await self.llm.start(self.gateway.http)
            if getattr(self.llm, "needs_warmup", True):
                for question in ["你好。", "三加五等于几？"]:
                    async for _ in stream_answer(
                        self.gateway.http, self.llm, question, maximum=12, warmup=True
                    ):
                        pass

        async def tts():
            async with self.gateway.broker.lease("duplex"):
                pass

        async with asyncio.TaskGroup() as group:
            group.create_task(llm())
            group.create_task(tts())
            group.create_task(self.speech())

    async def idle(self):
        if self.current:
            self.llm.last_use = self.gateway.broker.engine.last_use = monotonic()
        else:
            await self.llm.idle()
            if (
                self.gateway.idle > 0
                and monotonic() - self.llm.last_use >= self.gateway.idle
                and not self.current
                and not self.closing
                and not self.load_lock.locked()
                and self.model_task is not None
                and self.model_task.done()
            ):
                # A hangup can cancel the waiter while the shielded loader
                # finishes. Its result still owns the detector even if models
                # was never assigned. Never cancel the thread mid-load.
                task = self.model_task
                self.models = self.model_task = None
                if not task.cancelled() and task.exception() is None:
                    task.result().turn.close()

    async def handle(self, request):
        if self.current or self.closing or self.gateway.config_lock.locked():
            raise Problem(409, "session_in_use")
        ws = web.WebSocketResponse(
            protocols=socket_protocol(request),
            max_msg_size=32768,
            compress=False,
            heartbeat=20,
            receive_timeout=150,
        )
        session = Session(self, ws)
        self.current = session
        try:
            await ws.prepare(request)
            await session.run()
        finally:
            try:
                await session.close()
            finally:
                self.llm.last_use = self.gateway.broker.engine.last_use = monotonic()
                self.current = None
        return ws

    async def close(self):
        self.closing = True
        if self.current:
            await self.current.close()
        await self.llm.stop()
        if self.model_task:
            with suppress(Exception, asyncio.CancelledError):
                model = await self.model_task
                model.turn.close()
        self.model_task = self.models = None


class Session:
    def __init__(self, front, ws):
        self.front = front
        self.gateway = front.gateway
        self.ws = ws
        self.ident = secrets.token_hex(12)
        self.turn = 0
        self.seq = 0
        self.events = asyncio.Queue(320)
        self.jobs = Ledger(self.ident, lambda: self.turn, self.emit)
        self.outstanding = set()
        self.peer = BrowserPeer(self.receive)
        self.listener = None
        self.history = []
        self.reply = None
        self.sending = None
        self.startup = None
        self.ready = False
        self.closing = False
        self.closed = asyncio.Event()
        self.on_hold = False
        self.cancel_at = {}
        self.accepted_offer = False
        self.voice = VOICE
        self.style = DEFAULT_STYLE

    def _allowed_voices(self):
        return self.gateway.allowed_voices()

    def _voice_name(self):
        for item in self.gateway.voice_catalog():
            if item["voice_id"] == self.voice:
                return item["name"]
        return "清禾" if self.voice == VOICE else self.voice

    @property
    def in_reply(self):
        return self.reply is not None and not self.reply.done() and not self.reply.cancelling()

    def emit(self, kind, **data):
        if self.closing:
            return
        self.seq += 1
        event = {
            "type": kind,
            "session_id": self.ident,
            "turn_id": self.turn,
            "sequence": self.seq,
            "server_ms": round(now() * 1000, 1),
        }
        event.update(data)
        try:
            self.events.put_nowait(event)
        except asyncio.QueueFull:
            self.peer.end.set()

    def internal_error(self, error):
        self.gateway.note("dialogue", error)
        self.emit("error", error="dialogue_error")

    async def send_events(self):
        try:
            while True:
                msg = await self.events.get()
                await self.ws.send_json(msg)
        except Exception:  # noqa: BLE001 - close the input side on a failed output channel
            self.peer.end.set()

    def receive(self, pcm):
        if self.listener:
            self.listener.receive(pcm)

    def activity(self, s):
        self.emit("activity", overlap=s.overlap)

    def hold(self, s):
        self.on_hold = True
        self.peer.out.hold = True
        self.emit("hold")

    def resume(self, s, reason, text):
        self.peer.out.hold = False
        self.on_hold = False
        self.emit("resume", reason=reason, text=text, held_ms=even_ms(now() - s.hold_at))

    def interrupt(self, s, reason):
        self.cancel(reason, elapsed=even_ms(now() - s.start))

    def cancel(self, reason="manual", elapsed=0):
        if self.in_reply:
            self.cancel_at[self.reply] = now()
            self.peer.out.clear()
            self.reply.cancel()
            self.emit("interrupted", reason=reason, confirmation_ms=elapsed)
        self.on_hold = False
        self.peer.out.hold = False

    def heard(self, text, last_voice, metrics):
        if not self.ready:
            return
        if self.in_reply:
            self.cancel("new_turn")
        self.turn += 1
        self.emit("final", text=text, metrics=metrics)
        short = compact(text)
        if stop_request(short, metrics.get("overlap", False)) or (
            metrics.get("overlap") and metrics.get("stop_evidence") in ("stream", "preview")
        ):
            self.emit("done", reason="stop_command", metrics=metrics)
            return
        if re.fullmatch(r"(请|帮我)?(检查|核对|校验)(本地|本机)?模型", short):
            try:
                self.jobs.submit(secrets.token_hex(12), "models")
            except Problem as e:
                self.emit("error", error=e.code)
            self.emit("done", reason="background_job", metrics=metrics)
            return
        current = self.turn
        self.reply = asyncio.create_task(self.answer(text, current, last_voice))
        self.outstanding.add(self.reply)
        self.reply.add_done_callback(self.outstanding.discard)
        self.reply.add_done_callback(lambda t: self.cancel_at.pop(t, None))

    async def answer(self, text, turn, origin):
        gen = self.peer.out.begin()
        if self.on_hold:
            self.peer.out.hold = True
        ended = self.peer.out.finished
        ticket = secrets.token_hex(16)
        timeline = Timeline(origin)
        timeline.mark("accepted")
        llm = self.front.llm
        llm.busy += 1
        self.emit("thinking", request_id=ticket)

        def current():
            return not self.closing and turn == self.turn and gen == self.peer.out.generation

        async def delta(chunk):
            if current():
                self.emit("delta", text=chunk)

        async def mark(kind):
            if current():
                self.emit(kind, metrics=dict(timeline.marks))

        try:
            await llm.start(self.gateway.http)
            spec = style_spec(self.style)
            speak_kwargs = {}
            if self.voice != VOICE or spec.id != DEFAULT_STYLE:
                speak_kwargs = {
                    "voice": self.voice,
                    "instruction": spec.instruction if spec.id != DEFAULT_STYLE else None,
                    "cfg": cfg_value(spec),
                }
            tokens = stream_answer(
                self.gateway.http, llm, text, self.history, getattr(llm, "max_tokens", 160)
            )
            answer, count = await speak_answer(
                self.gateway.broker,
                "duplex",
                ticket,
                self.peer.out,
                gen,
                tokens,
                timeline,
                delta,
                mark,
                **speak_kwargs,
            )
            if not current():
                raise asyncio.CancelledError
            if self.peer.out.sent_at is not None:
                timeline.mark("rtp_first", self.peer.out.sent_at)
            self.emit("generated", request_id=ticket, metrics=dict(timeline.marks), tokens=count)
            async with asyncio.timeout(100):
                await ended.wait()
                await asyncio.sleep(0.12)
            if self.peer.out.sent_at is not None:
                timeline.mark("rtp_first", self.peer.out.sent_at)
            if not current():
                raise asyncio.CancelledError
            timeline.mark("playout_end")
            self.history.extend(
                [{"role": "user", "content": text}, {"role": "assistant", "content": answer}]
            )
            self.history = self.history[-6:]
            self.emit("done", request_id=ticket, metrics=timeline.marks)
        except Exception as exc:  # noqa: BLE001 - isolate every failed answer from the next turn
            if not current():
                return
            self.peer.out.clear()
            self.gateway.note("answer", exc)
            self.emit("error", error="answer_unavailable", turn_id=turn)
        finally:
            # An adapter may replace cancellation with a transport exception.
            # The caller still needs exactly one release for the original turn.
            cancelled = self.cancel_at.get(asyncio.current_task())
            if cancelled is not None:
                self.emit(
                    "released",
                    turn_id=turn,
                    request_id=ticket,
                    metrics=timeline.marks,
                    release_ms=even_ms(now() - cancelled),
                )
            llm.busy -= 1
            llm.last_use = monotonic()

    async def initialize(self, mode):
        try:
            async with asyncio.timeout(115):
                await self.front.warm()
                voice_id(self.voice, self._allowed_voices())
                await asyncio.wait_for(self.peer.connected.wait(), 15)
            self.listener = Listener(self, self.front.models, mode)
            self.ready = True
            self.emit(
                "ready",
                mode=mode,
                local=getattr(self.front.llm, "is_local", True),
                model=getattr(self.front.llm, "display_name", "Qwen2.5 1.5B"),
                voice=self._voice_name(),
                voice_id=self.voice,
                style=self.style,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - all model initializers share a safe fallback
            self.gateway.note("warmup", e)
            self.emit("error", error="warmup_failed")

    async def handle(self, data):
        if not isinstance(data, dict):
            raise Problem(400, "bad_message")
        cmd = data.get("type")
        if cmd == "offer":
            exact(data, ["type", "sdp", "mode", "voice_id", "style"])
            mode = data.get("mode", "headset")
            if self.accepted_offer or mode not in ("headset", "speaker"):
                raise Problem(400, "invalid_offer")
            new_voice = voice_id(data.get("voice_id", self.voice), self._allowed_voices())
            new_style = (
                style_spec(data["style"]).id
                if "style" in data and data["style"] is not None
                else self.style
            )
            self.voice = new_voice
            self.style = new_style
            self.accepted_offer = True
            answer = await self.peer.answer(data.get("sdp"))
            self.emit("answer", sdp=answer)
            self.startup = asyncio.create_task(self.initialize(mode))
        elif cmd == "ping":
            self.emit("pong")
        elif cmd == "hangup":
            await self.ws.close()
        elif not self.ready:
            raise Problem(409, "not_ready")
        elif cmd == "voice":
            exact(data, ["type", "voice_id", "style"])
            new_voice = voice_id(data.get("voice_id", self.voice), self._allowed_voices())
            new_style = (
                style_spec(data["style"]).id
                if "style" in data and data["style"] is not None
                else self.style
            )
            self.voice = new_voice
            self.style = new_style
            self.emit("voice", voice_id=self.voice, style=self.style)
        elif cmd == "stop":
            self.cancel()
            self.listener.reset()
            self.emit("idle")
        elif cmd == "clear":
            self.cancel("cleared")
            self.listener.reset()
            self.history.clear()
            self.turn += 1
            self.emit("idle")
        elif cmd == "mute":
            if not isinstance(data.get("value"), bool):
                raise Problem(422, "invalid_mute")
            self.listener.mute(data["value"])
            self.emit("muted", value=data["value"])
        elif cmd == "prompt":
            exact(data, ["type", "text"])
            text = plain_text(data.get("text"))
            if not text or len(text) > 180:
                raise Problem(422, "bad_prompt")
            self.listener.reset()
            self.heard(text, now(), {"typed": True})
        elif cmd == "submit":
            exact(data, ["type", "job_id", "job", "timeout"])
            self.jobs.submit(data.get("job_id"), data.get("job"), data.get("timeout", 60))
        elif cmd == "status":
            self.emit("job", **self.jobs.snapshot(self.jobs.get(data.get("job_id"))))
        elif cmd == "cancel_job":
            self.jobs.cancel(data.get("job_id"))
        elif cmd == "stats":
            self.emit("stats", rtc=await self.peer.stats(), echo=self.listener.echo.stats())
        else:
            raise Problem(400, "unknown_action")

    async def run(self):
        self.sending = asyncio.create_task(self.send_events())

        async def watch():
            await self.peer.end.wait()
            if not self.ws.closed:
                await self.ws.close(code=1001)

        waiter = asyncio.create_task(watch())
        self.emit("hello")
        try:
            while not self.ws.closed:
                try:
                    msg = await self.ws.receive(timeout=145 if self.accepted_offer else 12)
                except TimeoutError:
                    break
                if msg.type != aiohttp.WSMsgType.TEXT:
                    break
                try:
                    await self.handle(json.loads(msg.data))
                except Problem as e:
                    self.emit("error", error=e.code)
                except (ValueError, TypeError, KeyError):
                    self.emit("error", error="invalid_message")
                except Exception as e:  # noqa: BLE001 - close only the failing session
                    self.internal_error(e)
                    break
        finally:
            waiter.cancel()
            with suppress(Exception, asyncio.CancelledError):
                await waiter

    async def close(self):
        if self.closing:
            await self.closed.wait()
            return
        self.closing = True
        self.ready = False
        try:
            if self.startup:
                self.startup.cancel()
            if self.sending:
                self.sending.cancel()
            tasks = [t for t in (self.startup, self.sending, *self.outstanding) if t]
            for job in self.outstanding:
                job.cancel()
            self.peer.out.clear()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await self.jobs.close()
            if self.listener:
                await self.listener.close()
            await self.peer.close()
            if not self.ws.closed:
                await self.ws.close()
        finally:
            self.closed.set()
