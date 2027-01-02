"""Local engine wire formats only. No client credentials or arbitrary URLs."""

from __future__ import annotations

import asyncio
import json

import aiohttp

from .paths import RATE, VOICE
from .text import spoken

CFG = 1
SEED = 42
PREBUFFER_MS = 240


class EngineError(RuntimeError):
    pass


class Busy(EngineError):
    pass


def parameters(seed=SEED, cfg=CFG, voice=VOICE, instruction=None):
    params = {"voice_id": voice, "seed": seed, "cfg_scale": cfg}
    if instruction:
        params["instruction"] = instruction
    return params


async def request(
    session,
    engine,
    text,
    seed=SEED,
    cfg=CFG,
    normalize=True,
    voice=VOICE,
    instruction=None,
):
    data = {k: str(v) for k, v in parameters(seed, cfg, voice=voice, instruction=instruction).items()}
    data.update(text=spoken(text) if normalize else text)
    r = await session.post(
        engine.http + "/v1/audio/speech",
        data=data,
        allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=300, sock_read=30, connect=3),
    )
    if r.status == 409:
        r.close()
        raise Busy("engine_busy")
    if (
        r.status != 200
        or r.headers.get("X-Sample-Rate", str(RATE)) != str(RATE)
        or r.content_type not in ("audio/pcm", "application/octet-stream", "audio/L16", "audio/l16")
    ):
        r.close()
        raise EngineError(f"engine_status_{r.status}_{r.content_type}")
    return r


async def recv(ws, timeout=30):
    async with asyncio.timeout(timeout):
        m = await ws.receive()
    if m.type == aiohttp.WSMsgType.BINARY:
        if not m.data or len(m.data) % 2:
            raise EngineError("incomplete_pcm")
        return m.data
    if m.type == aiohttp.WSMsgType.TEXT:
        val = json.loads(m.data)
        if not isinstance(val, dict) or not isinstance(val.get("type"), str):
            raise EngineError("protocol_mismatch")
        if val.get("type") == "error":
            raise EngineError("engine_ws_error")
        return val
    raise EngineError("engine_closed")


async def connect(session, engine, seed=SEED, cfg=CFG, voice=VOICE, instruction=None):
    ws = await session.ws_connect(
        engine.ws, timeout=aiohttp.ClientWSTimeout(ws_close=1), max_msg_size=4 * 1024**2, compress=0
    )
    try:
        ready = await recv(ws, 4)
        if not isinstance(ready, dict) or ready.get("type") != "ready" or ready.get("sample_rate") != RATE:
            raise EngineError("protocol_mismatch")
        await ws.send_json(dict(type="start", **parameters(seed, cfg, voice=voice)))
        reply = await recv(ws, 8)
        if not isinstance(reply, dict) or reply.get("type") != "started" or reply.get("voice_id") != voice:
            raise EngineError("unexpected_voice")
        if instruction:
            await ws.send_json({"type": "instruction", "instruction": instruction})
            ack = await recv(ws, 8)
            if not isinstance(ack, dict) or ack.get("type") != "instruction_set":
                raise EngineError("protocol_mismatch")
        return ws
    except BaseException:
        await ws.close()
        raise


async def cancel(ws, timeout=2):
    """Stop one synthesis and drain in-flight frames through the acknowledgement."""
    tail = 0
    async with asyncio.timeout(timeout):
        # A stalled write must not consume the entire broker lease before
        # the acknowledgement's deadline even starts.
        await ws.send_json({"type": "cancel"})
        while True:
            frame = await recv(ws)
            if isinstance(frame, bytes):
                tail += len(frame)
            elif frame["type"] in ("cancelled", "done"):
                return frame["type"], tail
