"""Authenticated local API. Only explicitly mapped routes reach the inference engine."""

from __future__ import annotations

import asyncio
import json
import secrets
from contextlib import suppress

import aiohttp
from aiohttp import web

from . import __version__
from . import llm as llm_mod
from . import upstream as up
from .broker import Broker
from .engines import Engine
from .paths import HOST, LOGS, RATE, REPO, VOICE
from .security import Access, Problem, check_id, exact, voice_id
from .sound import wav
from .text import plain_text, spoken
from .voices import DEFAULT_STYLE, cfg_value, snapshot, style_catalog, style_spec

CLIENT = web.RequestKey("client", str)
STATIC = {
    "/": "index.html",
    "/app.js": "app.js",
    "/style.css": "style.css",
    "/meter.js": "meter.js",
    "/echo.js": "echo.js",
    "/verify.js": "verify.js",
    "/mark.svg": "mark.svg",
}
LLM_FIELDS = (
    "provider",
    "base_url",
    "model",
    "api_key",
    "system_prompt",
    "temperature",
    "max_tokens",
    "timeout_s",
)
# A whole 500-character request can arrive one character at a time, even
# with a flush after each fragment. Bound extra instructions and empty frames.
STREAM_CHARS = 500
STREAM_PENDING = 2 * STREAM_CHARS + 64


async def body(request, allowed):
    if request.content_type != "application/json":
        raise Problem(415, "json_required")
    try:
        value = await request.json()
    except (ValueError, UnicodeError, RecursionError):
        raise Problem(400, "bad_json")
    exact(value, allowed)
    return value


def sanitise(text):
    try:
        return plain_text(text)
    except (ValueError, TypeError) as e:
        raise Problem(422, str(e)) from None


def api_response(code, status, **fields):
    return web.json_response(dict(error=code, **fields), status=status)


def socket_protocol(request):
    return (
        ("aisounds-v1",)
        if request.headers.get("Sec-WebSocket-Protocol", "").startswith("aisounds-v1")
        else ()
    )


class Gateway:
    def __init__(self, port, phase=1, idle=180, tag="service"):
        self.origin = f"http://{HOST}:{port}"
        self.port = port
        self.access = Access()
        self.idle = idle
        self.tag = tag
        self.phase = phase
        self.loop_task = None
        self.http = self.broker = self.front = None
        self.llm_config = None
        self.config_lock = asyncio.Lock()
        self.config_version = 0
        self.sockets = set()
        self.errors = LOGS / (tag + "-errors.jsonl")

    def _require_studio_or_web(self, request):
        client = request[CLIENT]
        if client != "studio" and not client.startswith("web-"):
            raise Problem(403, "forbidden")

    def _llm_config(self):
        cfg = getattr(self, "llm_config", None)
        if cfg is None:
            cfg = llm_mod.load_config()
            self.llm_config = cfg
        return cfg

    def _voice_snapshot(self):
        catalog = self.broker.engine.voices
        if not catalog:
            raise Problem(503, "voice_integrity_failed")
        return catalog

    def voice_catalog(self):
        return [v.public() for v in self._voice_snapshot()]

    def allowed_voices(self):
        return {v.voice_id for v in self._voice_snapshot()}

    def note(self, event, exc):
        # Never serialize request bodies, headers, tokens, exception messages, or paths.
        import time

        with self.errors.open("a", encoding="utf8") as dest:
            print(
                json.dumps({"epoch": time.time(), "event": event, "error": type(exc).__name__}), file=dest
            )

    @web.middleware
    async def guard(self, request, handler):
        try:
            if request.remote != HOST or request.headers.getall("Host", []) != [self.origin[7:]]:
                raise Problem(403, "wrong_host")
            origins = request.headers.getall("Origin", [])
            if origins and origins != [self.origin]:
                raise Problem(403, "wrong_origin")
            if request.method == "OPTIONS":
                raise Problem(403, "cors_denied")
            if request.query_string:
                raise Problem(400, "no_query")
            if request.path not in STATIC and request.path != "/v1/exchange":
                request[CLIENT] = self.access.client(request)
            return await handler(request)
        except Problem as e:
            return api_response(e.code, e.status)
        except web.HTTPException as e:
            return api_response("route_denied" if e.status in (404, 405) else "invalid_request", e.status)
        except TimeoutError:
            return api_response("timeout", 504)
        except (aiohttp.ClientError, up.EngineError, ConnectionError) as e:
            self.note("engine", e)
            return api_response("engine_error", 502)
        except Exception as e:  # noqa: BLE001 - never expose backend exceptions to a client
            self.note("request", e)
            return api_response("unavailable", 503)

    async def prepare(self, request, response):
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self' data:; connect-src 'self' ws://127.0.0.1:"
                + str(self.port)
                + "; media-src 'self' blob:; worker-src 'self' blob:; object-src 'none'; form-action 'none'; "
                "frame-ancestors 'none'; base-uri 'none'",
            }
        )

    async def static(self, request):
        path = REPO / "web" / STATIC[request.path]
        if not path.is_file():
            raise Problem(404, "studio_unavailable")
        return web.FileResponse(path)

    async def assessment(self, request):
        if self.phase != 2:
            raise Problem(404, "dialogue_unavailable")
        return web.FileResponse(REPO / "templates" / "duplex-cases.json")

    async def invite(self, request):
        if request[CLIENT] != "studio":
            raise Problem(403, "forbidden")
        return web.json_response({"code": self.access.invite(), "expires_in": 90})

    async def exchange(self, request):
        if request.headers.get("Origin") != self.origin:
            raise Problem(403, "wrong_origin")
        data = await body(request, ["code"])
        return web.json_response({"session": self.access.exchange(data.get("code"))})

    async def health(self, request):
        b = self.broker
        payload = {
            "status": "ok",
            "version": __version__,
            "phase": self.phase,
            "engine": "Breeze-TTS-2.cpp",
            "engine_version": "0.1.7",
            "model": "Q6_K",
            "loaded": b.engine.running,
            "engine_state": b.engine.state_name,
            "sample_rate": RATE,
            "format": "pcm-s16le",
            "channels": 1,
            "active": int(b.active is not None),
            "waiting": max(0, len(b.tickets) - int(b.active is not None)),
            "idle_seconds": self.idle,
            "instance_starts": b.engine.starts,
            "cloud_fallback": False,
        }
        if self.front is not None:
            cfg = self._llm_config()
            payload["llm"] = {
                "provider": cfg.provider,
                "model": getattr(self.front.llm, "display_name", llm_mod.LOCAL_MODEL_NAME),
                "local": bool(getattr(self.front.llm, "is_local", True)),
            }
        return web.json_response(payload)

    async def voices(self, request):
        engine = self.broker.engine
        scanned = await asyncio.to_thread(snapshot)
        if not engine.running and not engine.mutex.locked():
            engine.voices = scanned
        return web.json_response(
            {
                "voices": self.voice_catalog(),
                "pending_restart": engine.voices != scanned,
                "styles": style_catalog(),
                "default_voice": VOICE,
                "default_style": DEFAULT_STYLE,
            }
        )

    def public_llm(self):
        return web.json_response(
            dict(
                llm_mod.public_config(self._llm_config(), self.front.llm if self.front else None),
                version=self.config_version,
                managed_fields=sorted(llm_mod.managed_fields()),
            )
        )

    async def get_llm(self, request):
        self._require_studio_or_web(request)
        return self.public_llm()

    async def set_llm(self, request):
        self._require_studio_or_web(request)
        data = await body(request, (*LLM_FIELDS, "version"))
        async with self.config_lock:
            if data.pop("version", self.config_version) != self.config_version:
                raise Problem(409, "config_changed")
            persisted, cfg = llm_mod.candidate(data)
            if self.front is not None:
                replacement = await self.front.prepare_llm(cfg)
            # No await in the commit. On failure the old engine can be started again.
            llm_mod.save_config(persisted)
            if self.front is not None:
                self.front.llm = replacement
            self.llm_config = cfg
            self.config_version += 1
            return self.public_llm()

    async def test_llm(self, request):
        self._require_studio_or_web(request)
        data = await body(request, LLM_FIELDS)
        async with self.config_lock:
            _, candidate = llm_mod.candidate(data)
        result = await llm_mod.test_llm(self.http, candidate, self.front.llm if self.front else None)
        return web.json_response(result)

    async def cancel(self, request):
        data = await body(request, ["request_id"])
        ident = check_id(data.get("request_id"))
        self.broker.cancel(request[CLIENT], ident)
        return web.json_response({"status": "cancelled", "request_id": ident})

    async def speak(self, request):
        data = await body(request, ["request_id", "voice_id", "text", "format", "style"])
        ident = check_id(data.get("request_id", secrets.token_hex(16)))
        selected_voice = voice_id(data.get("voice_id", VOICE), self.allowed_voices())
        spec = style_spec(data.get("style"))
        fmt = data.get("format", "wav")
        if fmt not in ("wav", "pcm"):
            raise Problem(422, "invalid_format")
        text = sanitise(data.get("text"))
        if not text:
            return web.Response(status=204, headers={"X-Request-ID": ident})
        headers = {
            "X-Request-ID": ident,
            "X-Sample-Rate": str(RATE),
            "X-Sample-Format": "s16le",
            "X-Channels": "1",
        }
        instruction = spec.instruction if spec.id != DEFAULT_STYLE else None
        cfg = cfg_value(spec)
        resp = None
        try:
            async with self.broker.lease(request[CLIENT], ident) as ticket:
                voice_id(selected_voice, self.allowed_voices())
                headers["X-Queue-And-Wake-Ms"] = str(round((ticket.started - ticket.enqueued) * 1000))
                async with await self.broker.speech(
                    text, voice=selected_voice, instruction=instruction, cfg=cfg
                ) as r:
                    buf = bytearray()
                    total = 0
                    async for chunk in r.content.iter_any():
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > RATE * 2 * 270:
                            raise up.EngineError("output_limit")
                        if fmt == "wav":
                            buf.extend(chunk)
                        else:
                            if resp is None:
                                resp = web.StreamResponse(headers=headers)
                                resp.content_type = "audio/pcm"
                                await resp.prepare(request)
                            await resp.write(chunk)
                    if total < 100 or total % 2:
                        raise up.EngineError("invalid_pcm")
                    if fmt == "wav":
                        return web.Response(body=wav(buf), headers=headers, content_type="audio/wav")
                    await resp.write_eof()
                    return resp
        except (Exception, asyncio.CancelledError) as exc:
            if resp is not None and resp.prepared:
                # A truncated transfer must not look like a successful audio response.
                resp.force_close()
                if request.transport:
                    request.transport.close()
                return resp
            if (
                isinstance(exc, asyncio.CancelledError)
                and request.transport
                and not request.transport.is_closing()
            ):
                return api_response("cancelled", 409, request_id=ident)
            raise

    async def stream(self, request):
        client = request[CLIENT]
        ws = web.WebSocketResponse(
            protocols=socket_protocol(request),
            max_msg_size=8192,
            heartbeat=25,
            receive_timeout=90,
            compress=False,
        )
        await ws.prepare(request)
        self.sockets.add(ws)
        worker = None
        pending = None
        failed = False
        ident = None
        consumed = 0

        async def send(x, **fields):
            if not ws.closed:
                await ws.send_json(dict(type=x, request_id=ident, **fields))

        def enqueue(part):
            # The reader must still see cancel while the model is queued or
            # warming up. An absent or stalled native writer cannot drain us.
            try:
                pending.put_nowait(part)
            except asyncio.QueueFull:
                raise Problem(429, "queue_full") from None

        async def bridge(selected_voice, spec):
            native = None
            feed = None
            done = False
            try:
                async with self.broker.lease(client, ident):
                    voice_id(selected_voice, self.allowed_voices())
                    instruction = spec.instruction if spec.id != DEFAULT_STYLE else None
                    native = await up.connect(
                        self.http,
                        self.broker.engine,
                        cfg=cfg_value(spec),
                        voice=selected_voice,
                        instruction=instruction,
                    )
                    try:
                        await send("started", voice_id=selected_voice, style=spec.id)

                        async def writer():
                            while True:
                                part = await pending.get()
                                await native.send_json(part)
                                if part["type"] == "end":
                                    return

                        feed = asyncio.create_task(writer())
                        while True:
                            frame = await up.recv(native, 60)
                            if isinstance(frame, bytes):
                                await ws.send_bytes(frame)
                            elif frame["type"] == "done":
                                done = True
                                await send("done")
                                return
                            elif frame["type"] in ("speaking", "queued", "instruction_set"):
                                await send(frame["type"])
                    finally:
                        if feed:
                            feed.cancel()
                            with suppress(Exception, asyncio.CancelledError):
                                await feed
                        if not done and not native.closed:
                            with suppress(Exception):
                                await up.cancel(native)
                        await native.close()
            except asyncio.CancelledError:
                if not failed:
                    with suppress(Exception):
                        await send("cancelled")
            except Problem as e:
                await send("error", error=e.code)
            except Exception as e:  # noqa: BLE001 - end the failed stream without leaking payloads
                self.note("ws", e)
                with suppress(Exception):
                    await send("error", error="engine_error")

        async def stop():
            if worker and not worker.done():
                worker.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await worker

        try:
            await send("ready", sample_rate=RATE, format="pcm-s16le", channels=1)
            ended = False
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    raise Problem(400, "text_frames_only")
                data = json.loads(msg.data)
                if not isinstance(data, dict):
                    raise Problem(400, "bad_json")
                kind = data.get("type")
                if kind == "start":
                    if worker and not worker.done():
                        raise Problem(409, "already_active")
                    exact(data, ["type", "voice_id", "request_id", "style"])
                    selected_voice = voice_id(data.get("voice_id", VOICE), self.allowed_voices())
                    spec = style_spec(data.get("style"))
                    ident = check_id(data.get("request_id", secrets.token_hex(16)))
                    self.broker.check(client, ident)
                    pending = asyncio.Queue(STREAM_PENDING)
                    consumed = 0
                    ended = False
                    stream_cfg = spec.cfg_scale
                    worker = asyncio.create_task(bridge(selected_voice, spec))
                    await asyncio.sleep(0)
                elif not worker or worker.done():
                    raise Problem(400, "not_started")
                elif kind == "cancel":
                    exact(data, ["type"])
                    await stop()
                elif ended:
                    raise Problem(400, "already_ended")
                elif kind in ("text", "flush", "end"):
                    exact(data, ["type", "text"])
                    part = data.get("text", "")
                    if not isinstance(part, str):
                        raise Problem(422, "invalid_text")
                    consumed += len(part)
                    if consumed > STREAM_CHARS:
                        raise Problem(422, "text_too_long")
                    if kind == "end":
                        ended = True
                    enqueue({"type": kind, "text": spoken(part) if part else ""})
                elif kind == "instruction":
                    exact(data, ["type", "style"])
                    spec = style_spec(data.get("style"))
                    if spec.cfg_scale != stream_cfg:
                        await send("style_requires_restart", style=spec.id)
                        continue
                    enqueue({"type": kind, "instruction": spec.instruction})
                else:
                    raise Problem(400, "not_supported")
        except (TimeoutError, ValueError, Problem) as exc:
            failed = True
            await stop()
            with suppress(Exception):
                await send("error", error=exc.code if isinstance(exc, Problem) else "bad_message")
        finally:
            await stop()
            self.sockets.discard(ws)
            await ws.close()
        return ws

    async def dialogue(self, request):
        if self.phase != 2 or self.front is None:
            raise Problem(404, "dialogue_disabled")
        self._require_studio_or_web(request)
        return await self.front.handle(request)

    async def ready(self, app):
        self.http = aiohttp.ClientSession(trust_env=False)
        self.llm_config = llm_mod.load_config()
        self.broker = Broker(self.http, Engine(log_tag=self.tag, idle_seconds=self.idle))
        self.broker.engine.voices = await asyncio.to_thread(snapshot)
        if self.phase == 2:
            from .dialogue import Front

            self.front = Front(self)

        async def maintain():
            while True:
                await asyncio.sleep(min(max(self.idle / 4, 0.2), 2))
                try:
                    await self.broker.engine.idle()
                    if self.front:
                        await self.front.idle()
                except Exception as e:  # noqa: BLE001 - retain the next idle-release attempt
                    self.note("idle", e)

        self.loop_task = asyncio.create_task(maintain())

    async def shutdown(self, app):
        if self.loop_task:
            self.loop_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.loop_task
        if self.front:
            await self.front.close()
        for ws in list(self.sockets):
            await ws.close(code=1001)
        if self.broker:
            await self.broker.close()
        if self.http:
            await self.http.close()

    def app(self):
        app = web.Application(middlewares=[self.guard], client_max_size=16 * 1024)
        app.on_response_prepare.append(self.prepare)
        app.on_startup.append(self.ready)
        app.on_shutdown.append(self.shutdown)
        for path in STATIC:
            app.router.add_get(path, self.static)
        for route in ("health", "voices", "stream", "dialogue", "assessment"):
            app.router.add_get("/v1/" + route, getattr(self, route))
        for route in ("speak", "cancel", "invite", "exchange"):
            app.router.add_post("/v1/" + route, getattr(self, route))
        app.router.add_get("/v1/llm", self.get_llm)
        app.router.add_post("/v1/llm", self.set_llm)
        app.router.add_post("/v1/llm/test", self.test_llm)
        return app
