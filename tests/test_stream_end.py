"""Offline response termination checks. Run python -m pytest tests/test_stream_end.py."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from aisounds.brain import Timeline, feed_tokens, stream_answer
from aisounds.upstream import EngineError


def fragments(reason="stop", done=True, *, warmup=False):
    async def body():
        for piece, end in [("从前有一座山，", None), ("小鹿回家了。", None), ("", reason)]:
            packet = {"choices": [{"delta": {"content": piece}, "finish_reason": end}]}
            yield b"data: " + json.dumps(packet).encode()
        if done:
            yield b"data: [DONE]"

    @asynccontextmanager
    async def post(url, **kwargs):
        assert kwargs["json"]["stream"]
        assert kwargs["json"]["max_tokens"] == (12 if warmup else 160)
        assert not kwargs["allow_redirects"]
        yield SimpleNamespace(status=200, content=body())

    return stream_answer(
        SimpleNamespace(post=post),
        SimpleNamespace(http="http://127.0.0.1", headers={}),
        "讲个故事。",
        **({"warmup": True, "maximum": 12} if warmup else {}),
    )


async def test_delivers_progress_before_normal_end():
    parts = fragments()
    assert await anext(parts) == "从前有一座山，"
    assert [item async for item in parts] == ["小鹿回家了。"]


@pytest.mark.parametrize("reason", ["length", "error", "content_filter", "tool_calls"])
async def test_done_does_not_prove_normal_completion(reason):
    ws, delta = AsyncMock(), AsyncMock()
    with pytest.raises(EngineError, match="llm_incomplete_answer"):
        await feed_tokens(ws, fragments(reason), Timeline(0), delta)
    assert delta.await_count == 2
    assert all(call.args[0]["type"] != "end" for call in ws.send_json.await_args_list)


async def test_explicitly_silent_warmup_may_finish_at_cap():
    assert len([part async for part in fragments("length", warmup=True)]) == 2
    with pytest.raises(EngineError, match="llm_incomplete_answer"):
        [part async for part in fragments("content_filter", warmup=True)]


async def test_missing_completion_frame_rejects_partial_response():
    with pytest.raises(EngineError, match="llm_stream_ended"):
        [part async for part in fragments(done=False)]


async def test_long_text_never_has_a_false_end():
    async def oversized():
        yield "第一句说完了。"
        yield "汉" * 444

    ws = AsyncMock()
    with pytest.raises(EngineError, match="answer_text_limit"):
        await feed_tokens(ws, oversized(), Timeline(0), AsyncMock())
    assert all(call.args[0]["type"] != "end" for call in ws.send_json.await_args_list)


@pytest.mark.parametrize("drops,expected", [(0, 1), (1, 2), (2, 2)])
async def test_local_disconnect_before_headers_is_retried_once(drops, expected):
    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    calls = []

    async def endpoint(request):
        calls.append((await request.json(), request.headers["Connection"], request.transport))
        if len(calls) <= drops:
            request.transport.close()
            return web.Response()
        body = 'data: {"choices":[{"delta":{"content":"好"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        return web.Response(text=body, content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", endpoint)
    async with (
        TestServer(app, host="127.0.0.1") as server,
        aiohttp.ClientSession(trust_env=False) as client,
    ):
        engine = SimpleNamespace(http=str(server.make_url("/")).rstrip("/"), headers={"X-Local": "test"})
        parts = stream_answer(client, engine, "你好")
        if drops == 2:
            with pytest.raises((aiohttp.ServerDisconnectedError, aiohttp.ClientConnectionResetError)):
                await anext(parts)
        else:
            assert [piece async for piece in parts] == ["好"]
        assert engine.headers == {"X-Local": "test"}
    assert len(calls) == expected
    assert all(body == calls[0][0] and connection == "close" for body, connection, _ in calls)
    assert len({t for _, _, t in calls}) == len(calls)


async def test_disconnect_after_first_delta_never_repeats_text():
    import aiohttp

    async def body():
        yield b'data: {"choices":[{"delta":{"content":"one"}}]}'
        raise aiohttp.ServerDisconnectedError()

    calls = 0

    @asynccontextmanager
    async def post(*args, **kwargs):
        nonlocal calls
        calls += 1
        yield SimpleNamespace(status=200, content=body())

    parts = stream_answer(
        SimpleNamespace(post=post), SimpleNamespace(http="http://127.0.0.1", headers={}), "hi"
    )
    assert await anext(parts) == "one"
    with pytest.raises(aiohttp.ServerDisconnectedError):
        await anext(parts)
    assert calls == 1


@pytest.mark.parametrize("status", [400, 403, 429, 500, 503])
async def test_explicit_http_errors_are_never_retried(status):
    calls = 0

    @asynccontextmanager
    async def post(*args, **kwargs):
        nonlocal calls
        calls += 1
        yield SimpleNamespace(status=status)

    parts = stream_answer(
        SimpleNamespace(post=post), SimpleNamespace(http="http://127.0.0.1", headers={}), "hi"
    )
    with pytest.raises(EngineError, match="llm_request_failed"):
        await anext(parts)
    assert calls == 1


async def test_cancellation_cannot_start_a_second_request(monkeypatch):
    import asyncio

    import aiohttp

    from aisounds import brain

    calls = 0
    waiting = asyncio.Event()

    @asynccontextmanager
    async def post(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise aiohttp.ServerDisconnectedError()
        yield

    async def backoff(seconds):
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(brain.asyncio, "sleep", backoff)
    parts = stream_answer(
        SimpleNamespace(post=post), SimpleNamespace(http="http://127.0.0.1", headers={}), "hi"
    )
    task = asyncio.create_task(anext(parts))
    await asyncio.wait_for(waiting.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == 1
