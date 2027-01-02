"""Local, streaming Qwen answers and a bounded text-to-Breeze bridge."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
from time import perf_counter as now

import aiohttp

from . import upstream as up
from .text import spoken

SYSTEM = (
    "你叫清禾，是亲切的中文语音助手。使用简体中文，直接回答问题，用适合朗读的自然短句。"
    "请优先给出答案，通常不超过两句、五十个字。不要使用列表、代码、网址或表情符号。"
    "只回答所问的内容，不主动推荐酒类、偏方或危险做法。不确定时直接说明。"
    "你不能控制电脑、访问网络、执行指令或声称已完成外部操作。"
    "简单问题请直接给一个最常见的答案。除非对方要求举例或列出多项，答完就停。只回答提问的类别，不要主动延伸到其他事物。"
)


async def stream_answer(http, engine, text, history=(), maximum=160, *, warmup=False):
    """Reserve room for longer replies and never accept a capped fragment as done."""
    payload = {
        "model": "local",
        "messages": [
            {"role": "system", "content": SYSTEM},
            *history[-6:],
            {"role": "user", "content": text},
        ],
        "temperature": 0.2,
        "top_p": 0.85,
        "max_tokens": maximum,
        "stream": True,
        "seed": 2027,
    }
    async with AsyncExitStack() as resources:
        # This local generation endpoint has no tools or side effects. Start a
        # fresh transport for each turn. A peer may drop an idle connection
        # just as a request begins. Retry that case once, before headers only.
        for attempt in range(2):
            try:
                r = await resources.enter_async_context(
                    http.post(
                        engine.http + "/v1/chat/completions",
                        json=payload,
                        headers={**engine.headers, "Connection": "close"},
                        allow_redirects=False,
                        timeout=aiohttp.ClientTimeout(total=24, sock_read=8),
                    )
                )
                break
            except (aiohttp.ServerDisconnectedError, aiohttp.ClientConnectionResetError):
                if attempt:
                    raise
                await asyncio.sleep(0.035)
        if r.status != 200:
            raise up.EngineError("llm_request_failed")
        complete = False
        finish = None
        async for raw in r.content:
            if not raw.startswith(b"data:"):
                continue
            raw = raw[5:].strip()
            if raw == b"[DONE]":
                complete = True
                break
            packet = json.loads(raw)
            if not packet.get("choices"):
                continue
            choice = packet["choices"][0]
            finish = choice.get("finish_reason") or finish
            part = choice.get("delta", {}).get("content")
            if part:
                yield part
        if not complete:
            raise up.EngineError("llm_stream_ended")
        # [DONE] closes the transport even when generation stopped at its
        # token limit. Only the silent model warmup may intentionally do so.
        if finish not in (None, "stop") and not (warmup and finish == "length"):
            raise up.EngineError("llm_incomplete_answer")


@dataclass
class Timeline:
    origin: float
    marks: dict = field(default_factory=dict)

    def mark(self, key, value=None):
        v = now() if value is None else value
        self.marks.setdefault(key, round((v - self.origin) * 1000, 2))


async def feed_tokens(ws, tokens, clock, on_text, sent=None):
    """Write partial content as it arrives. Keep decimal numbers intact."""
    whole = ""
    pending = ""
    flushed = False
    first_piece = True
    count = 0

    async def emit(value, force=False):
        nonlocal first_piece
        if not value:
            return
        # Preserve whitespace between English tokens and avoid reading markup.
        value = re.sub(r"[\x60*#~_>]+", "", value)
        if not value:
            return
        content = spoken(value)
        if not content:
            return
        await ws.send_json({"type": "flush" if force else "text", "text": content})
        if first_piece:
            first_piece = False
            clock.mark("tts_text")
            if sent is not None:
                sent.set()

    async for token in tokens:
        if not token:
            continue
        clock.mark("llm_first")
        if len(whole) + len(token) > 450:
            raise up.EngineError("answer_text_limit")
        whole += token
        count += 1
        await on_text(token)
        pending += token
        # Give Breeze final sentence boundaries; a short first phrase may flush earlier.
        while True:
            match = re.search(r"[。？！!?\n]|(?<!\d)\.(?!\d)", pending)
            clause = re.search(r"[，,、：:；;]", pending) if not flushed else None
            if clause and (not match or clause.end() < match.end()) and clause.end() >= 5:
                await emit(pending[: clause.end()], True)
                pending = pending[clause.end() :]
                clock.mark("first_clause")
                flushed = True
            elif match:
                await emit(pending[: match.end()])
                pending = pending[match.end() :]
                clock.mark("first_clause")
                flushed = True
            elif not flushed and len(pending) >= 15 and not re.search(r"[a-zA-Z0-9.]$", pending):
                await emit(pending, True)
                clock.mark("first_clause")
                pending = ""
                flushed = True
            else:
                break
        if not flushed and first_piece and len(pending) >= 6 and re.fullmatch(r"[\u3400-\u9fff]+", pending):
            # Ensure that text begins reaching the native streaming socket before sentence completion.
            await emit(pending[:2])
            pending = pending[2:]
    clock.mark("llm_end")
    if not whole.strip():
        raise up.EngineError("empty_answer")
    if pending.strip():
        await emit(pending)
    clock.mark("first_clause")
    await ws.send_json({"type": "end"})
    clock.mark("tts_end_sent")
    if sent is not None:
        sent.set()
    return whole.strip(), count


async def speak_answer(
    broker,
    owner,
    ticket,
    playout,
    generation,
    tokens,
    timeline,
    on_text,
    on_event,
    *,
    voice=up.VOICE,
    instruction=None,
    cfg=up.CFG,
):
    async with broker.lease(owner, ticket):
        native = await up.connect(broker.http, broker.engine, cfg=cfg, voice=voice, instruction=instruction)
        timeline.mark("tts_ready")
        sender = None
        done = False

        sent = asyncio.Event()

        async def receive():
            await sent.wait()
            heard = False
            while True:
                part = await up.recv(native, 25)
                if isinstance(part, bytes):
                    if not heard:
                        timeline.mark("tts_first")
                        await on_event("synthesized")
                        heard = True
                    if not playout.feed(generation, part):
                        raise asyncio.CancelledError
                elif part["type"] == "speaking":
                    timeline.mark("tts_speaking")
                elif part["type"] == "done":
                    if not heard:
                        raise up.EngineError("empty_speech")
                    timeline.mark("tts_done")
                    return

        try:
            sender = asyncio.create_task(feed_tokens(native, tokens, timeline, on_text, sent))
            receiver = asyncio.create_task(receive())
            (reply, n), _ = await asyncio.gather(sender, receiver)
            done = True
            playout.finish(generation)
            return reply, n
        finally:
            if sender:
                sender.cancel()
                receiver.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)
            if not done and not native.closed:
                timeline.mark("cancel_sent")
                with suppress(Exception):
                    status, _ = await up.cancel(native, timeout=1.5)
                    timeline.mark("cancel_" + status)
            await native.close()
            timeline.mark("socket_closed")
