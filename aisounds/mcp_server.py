"""Local stdio MCP server for AI Sounds (Antigravity / Codex / MCP clients).

Run via:
    Set PYTHONPATH to the trusted repository, then python -B -P -m aisounds.mcp_server [--client codex]

Implements JSON-RPC 2.0 over stdio using Python stdlib + existing aisounds modules.
Strictly loopback-only: communicates exclusively with the authenticated local gateway.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
import sys
from contextlib import nullcontext
from time import perf_counter

import aiohttp

from .client import ClientFailure, call, play, playback_marker, reserve_playback, store_wav
from .launch import ensure, gateway_present
from .paths import OUTPUT, PORT, RATE, VOICE, private_file, verify_roots
from .security import Problem, check_id
from .text import plain_text
from .voices import DEFAULT_STYLE, STYLES, style_spec

TOOLS = [
    {
        "name": "ai_sounds_speak",
        "description": (
            "Speak Chinese or English text aloud locally using AI Sounds (清禾 / Breeze TTS 2). "
            "Auto-starts the local Phase 1 gateway if offline, skips code blocks/URLs, and plays on speakers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "maxLength": 8000,
                    "description": "Text to read aloud (UTF-8). Long paragraphs are split at sentence boundaries.",
                },
                "voice_id": {
                    "type": "string",
                    "description": "Voice ID to synthesize with (default 'qinghe').",
                    "default": VOICE,
                },
                "style": {
                    "type": "string",
                    "description": "Speaking style/emotion preset.",
                    "enum": list(STYLES),
                    "default": DEFAULT_STYLE,
                },
                "play": {
                    "type": "boolean",
                    "description": "Play synthesized audio through the default speaker (default true).",
                    "default": True,
                },
                "auto_start": {
                    "type": "boolean",
                    "description": "Automatically start the local Phase 1 gateway if not running (default true).",
                    "default": True,
                },
            },
            "required": ["text"],
        },
    },
    {
        "name": "ai_sounds_stop",
        "description": "Stop active AI Sounds playback and cancel in-flight synthesis.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "request_id": {
                    "type": "string",
                    "description": "Optional request ID to cancel; omit to stop the latest request.",
                }
            },
        },
    },
    {
        "name": "ai_sounds_status",
        "description": "Check local AI Sounds gateway health, engine state, and available voices.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？；.!?\n])")


def split_chunks(text: str, limit: int = 420) -> list[str]:
    """Split cleaned text into gateway-safe chunks (<= 500 chars each)."""
    text = text.strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    buf = ""
    for piece in _SENTENCE_SPLIT.split(text):
        piece = piece.strip()
        if not piece:
            continue
        while len(piece) > limit:
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(piece[:limit])
            piece = piece[limit:].strip()
        if not piece:
            continue
        if len(buf) + len(piece) + (1 if buf else 0) <= limit:
            buf = (buf + " " + piece).strip() if buf else piece
        else:
            if buf:
                chunks.append(buf)
            buf = piece
    if buf:
        chunks.append(buf)
    return chunks


class McpBridge:
    def __init__(self, client: str = "codex", port: int = PORT):
        self.client = client
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.active_id: str | None = None
        self.stop_requested = False
        self.speaker = None

    async def _is_online(self, http: aiohttp.ClientSession) -> bool:
        if not await gateway_present(self.port):
            return False
        async with asyncio.timeout(5):
            health = await call(http, self.client, "GET", "health", url=self.url)
        if (
            not isinstance(health, dict)
            or health.get("status") != "ok"
            or health.get("phase") not in (1, 2)
        ):
            raise ClientFailure("invalid_gateway_response")
        return True

    async def status(self) -> dict:
        verify_roots()
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=10)) as http:
            if not await gateway_present(self.port):
                return {"online": False, "url": self.url, "hint": "Local gateway is stopped."}
            health = await call(http, self.client, "GET", "health", url=self.url)
            voices = await call(http, self.client, "GET", "voices", url=self.url)
            return {
                "online": True,
                "url": self.url,
                "health": health,
                "voices": voices["voices"],
                "styles": voices["styles"],
            }

    async def stop(self, request_id: str = "") -> dict:
        target = request_id.strip() or self.active_id
        if self.speaker and target == self.active_id:
            self.stop_requested = True
            self.speaker.cancel()
            if not target:
                return {"status": "cancelled"}
        if not target:
            return {"status": "idle", "message": "No active speech request to cancel."}
        verify_roots()
        ident = check_id(target)
        marker = playback_marker(self.client, ident)
        had_marker = marker.is_file()
        marker.unlink(missing_ok=True)
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=10)) as http:
            if not had_marker or not private_file(OUTPUT, ident, ".wav").exists():
                try:
                    if not await gateway_present(self.port):
                        raise ClientFailure("gateway_offline")
                    res = await call(
                        http, self.client, "POST", "cancel", {"request_id": ident}, url=self.url
                    )
                    return res
                except ClientFailure as exc:
                    if exc.status != 404 or exc.code != "unknown_request":
                        raise
                except (aiohttp.ClientError, OSError, TimeoutError):
                    if not had_marker:
                        raise
        return {"status": "cancelled", "scope": "playback", "request_id": ident}

    async def speak(self, text, **options):
        if self.speaker:
            raise Problem(409, "speech_in_progress")
        self.speaker = asyncio.current_task()
        self.stop_requested = False
        try:
            return await self._speak(text, **options)
        except asyncio.CancelledError:
            if not self.stop_requested:
                raise
            return {"status": "cancelled", "request_id": self.active_id}
        finally:
            self.active_id = self.speaker = None

    async def _speak(
        self,
        text: str,
        *,
        do_play: bool = True,
        auto_start: bool = True,
        voice_id: str = VOICE,
        style: str = DEFAULT_STYLE,
    ) -> dict:
        verify_roots()
        if not isinstance(text, str) or not text.strip():
            return {"status": "skipped", "reason": "empty_text"}
        if len(text) > 8000:
            raise Problem(422, "input_too_long")
        selected_voice = voice_id if isinstance(voice_id, str) and voice_id else VOICE
        spec = style_spec(style if style else DEFAULT_STYLE)
        filtered = plain_text(text, limit=8000)
        chunks = split_chunks(filtered)
        if not chunks:
            return {"status": "skipped", "reason": "empty_or_code"}

        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=310)) as http:
            if not await self._is_online(http):
                if not auto_start:
                    raise ClientFailure("gateway_offline", 503)
                await ensure(1, self.port, reuse=True)

            t0 = perf_counter()
            wavs: list[str] = []
            total_sec = 0.0
            last_id = ""
            final_status = "created"

            for part in chunks:
                if self.stop_requested:
                    final_status = "cancelled"
                    break
                ident = check_id(secrets.token_hex(16))
                self.active_id = last_id = ident
                payload = {
                    "request_id": ident,
                    "text": part,
                    "voice_id": selected_voice,
                    "style": spec.id,
                    "format": "wav",
                }
                with reserve_playback(self.client, ident) if do_play else nullcontext() as permit:
                    result = await call(http, self.client, "POST", "speak", payload, url=self.url)
                    if permit and not permit():
                        final_status = "cancelled"
                        break
                    if isinstance(result, dict):
                        continue
                    raw, pcm = result
                    duration = len(pcm) / (RATE * 2)
                    path = store_wav(ident, raw)
                    wavs.append(str(path))
                    total_sec += duration
                    if do_play:
                        final_status = await play(path, self.client, ident, duration, permit=permit)
                        if final_status == "cancelled":
                            break
                    else:
                        final_status = "created"

            return {
                "status": final_status,
                "voice_id": selected_voice,
                "style": spec.id,
                "request_id": last_id,
                "chunks": len(wavs),
                "seconds": round(total_sec, 3),
                "elapsed_ms": round((perf_counter() - t0) * 1000, 1),
                "wavs": wavs,
            }


def rpc_error(ident, code, message):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def valid_args(schema, args):
    fields = schema["properties"]
    if (
        not isinstance(args, dict)
        or args.keys() - fields.keys()
        or set(schema.get("required", ())) - args.keys()
    ):
        return False
    for key, value in args.items():
        spec = fields[key]
        if type(value) is not (bool if spec["type"] == "boolean" else str):
            return False
        if "enum" in spec and value not in spec["enum"]:
            return False
    return True


async def dispatch(bridge: McpBridge, msg: dict) -> dict | None:
    if (
        not isinstance(msg, dict)
        or msg.get("jsonrpc") != "2.0"
        or not isinstance(msg.get("method"), str)
        or ("id" in msg and type(msg["id"]) not in (int, str))
    ):
        return rpc_error(None, -32600, "Invalid request")
    if "id" not in msg:
        return None
    method, req_id = msg["method"], msg["id"]
    params = msg.get("params", {})
    if not isinstance(params, dict):
        return rpc_error(req_id, -32602, "Invalid parameters")
    if method == "initialize":
        proto = params.get("protocolVersion")
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto if proto in ("2024-11-05", "2025-03-26") else "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-sounds", "version": "0.1.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments", {})
        tool = next((item for item in TOOLS if item["name"] == name), None)
        if tool is None or not valid_args(tool["inputSchema"], args):
            return rpc_error(req_id, -32602, "Unknown tool or invalid arguments")
        try:
            if name == "ai_sounds_speak":
                out = await bridge.speak(
                    args.get("text", ""),
                    do_play=args.get("play", True),
                    auto_start=args.get("auto_start", True),
                    voice_id=args.get("voice_id") or VOICE,
                    style=args.get("style") or DEFAULT_STYLE,
                )
            elif name == "ai_sounds_stop":
                out = await bridge.stop(str(args.get("request_id", "")))
            else:
                out = await bridge.status()
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except (
            ClientFailure,
            Problem,
            ValueError,
            OSError,
            RuntimeError,
            TimeoutError,
            aiohttp.ClientError,
        ) as exc:
            err = {"error": getattr(exc, "code", type(exc).__name__), "message": str(exc)}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(err, ensure_ascii=False)}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_line() -> str:
    return sys.stdin.readline()


async def serve_stdio(bridge: McpBridge) -> None:
    tasks = {}
    output = asyncio.Lock()

    async def write(response):
        if response is not None:
            async with output:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    async def run(msg, ident):
        try:
            try:
                result = await dispatch(bridge, msg)
            except Exception:  # noqa: BLE001 - isolate a single request, never leak exception details
                result = rpc_error(ident, -32603, "Internal error")
            if tasks.get(ident) is asyncio.current_task():
                await write(result)
        finally:
            if tasks.get(ident) is asyncio.current_task():
                tasks.pop(ident)

    async def cancel_speech(task):
        if bridge.speaker is task:
            # Notifications have no error channel. Local playback is revoked first.
            try:
                await bridge.stop()
            except Exception:  # noqa: BLE001 - isolate transport and filesystem failures
                task.cancel()

    async with asyncio.TaskGroup() as group:
        while line := await asyncio.to_thread(_read_line):
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except (ValueError, RecursionError):
                await write(rpc_error(None, -32700, "Parse error"))
                continue
            if (
                not isinstance(msg, dict)
                or msg.get("jsonrpc") != "2.0"
                or not isinstance(msg.get("method"), str)
            ):
                await write(rpc_error(None, -32600, "Invalid request"))
                continue
            if "id" not in msg:
                params = msg.get("params")
                if msg["method"] == "notifications/cancelled" and isinstance(params, dict):
                    ident = params.get("requestId")
                    if type(ident) in (int, str) and (task := tasks.pop(ident, None)):
                        if task is bridge.speaker:
                            group.create_task(cancel_speech(task))
                            await asyncio.sleep(0)
                        else:
                            task.cancel()
                continue
            ident = msg["id"]
            if type(ident) not in (int, str) or ident in tasks:
                await write(rpc_error(None, -32600, "Invalid request id"))
                continue
            tasks[ident] = group.create_task(run(msg, ident))
            await asyncio.sleep(0)


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Sounds local stdio MCP server")
    parser.add_argument("--client", default="codex", choices=["codex", "dsh"])
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(serve_stdio(McpBridge(client=args.client, port=args.port)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
