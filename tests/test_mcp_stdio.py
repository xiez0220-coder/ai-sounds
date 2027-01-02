"""Run the real UTF-8 stdio reader/dispatcher with isolated I/O and synthetic PCM."""

import asyncio
import io
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from aisounds import client, launch
from aisounds import mcp_server as mcp


def tool(ident, name, **args):
    return {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "id": ident,
        "params": {"name": "ai_sounds_" + name, "arguments": args},
    }


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp, "verify_roots", Mock())
    monkeypatch.setattr(mcp, "gateway_present", AsyncMock(return_value=True))
    monkeypatch.setattr(mcp, "ensure", AsyncMock())
    monkeypatch.setattr(client, "CONFIG", tmp_path)
    monkeypatch.setattr(mcp, "private_file", lambda *args: tmp_path / "speech.wav")
    monkeypatch.setattr(mcp, "store_wav", lambda *args: tmp_path / "speech.wav")

    async def call(http, owner, method, route, data=None, **kw):
        if route == "health":
            return {"status": "ok", "phase": 2}
        if route == "voices":
            return {"voices": [], "styles": []}
        if route == "cancel":
            return {"status": "cancelled"}
        assert route == "speak"
        return b"wav", bytes(100)

    monkeypatch.setattr(mcp, "call", AsyncMock(side_effect=call))
    return mcp.McpBridge()


async def exchange(monkeypatch, bridge, *messages):
    source = io.StringIO("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages))
    sink = io.StringIO()
    monkeypatch.setattr(mcp, "sys", SimpleNamespace(stdin=source, stdout=sink))
    await asyncio.wait_for(mcp.serve_stdio(bridge), 3)
    return {r["id"]: r for line in sink.getvalue().splitlines() if (r := json.loads(line))}


@pytest.mark.parametrize("length", [501, 8000, 8001])
async def test_long_unpunctuated_stdio(monkeypatch, bridge, length):
    text = "清" * length
    result = (await exchange(monkeypatch, bridge, tool(1, "speak", text=text, play=False)))[1]["result"]
    chunks = [c.args[4]["text"] for c in mcp.call.await_args_list if c.args[3] == "speak"]
    if length > 8000:
        assert result["isError"] and "input_too_long" in result["content"][0]["text"]
        assert not chunks
    else:
        assert not result["isError"] and "".join(chunks) == text
        assert all(0 < len(c) <= 420 for c in chunks)
    assert bridge.active_id is None


@pytest.mark.parametrize("notification", [False, True])
async def test_stop_during_playback_over_pipe(monkeypatch, bridge, notification):
    playing, stopped = asyncio.Event(), asyncio.Event()

    async def play(*args, **kw):
        playing.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(mcp, "play", play)
    read, write = os.pipe()
    with os.fdopen(read, encoding="utf8") as source, os.fdopen(write, "w", encoding="utf8") as dest:
        sink = io.StringIO()
        monkeypatch.setattr(mcp, "sys", SimpleNamespace(stdin=source, stdout=sink))

        def send(msg):
            print(json.dumps(msg), file=dest, flush=True)

        task = asyncio.create_task(mcp.serve_stdio(bridge))
        send(tool(1, "speak", text="测" * 501))
        try:
            await asyncio.wait_for(playing.wait(), 2)
            send(tool(2, "status"))
            send(tool(3, "speak", text="冲突"))
            send(
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}}
                if notification
                else tool(4, "stop")
            )
            await asyncio.wait_for(stopped.wait(), 2)
        finally:
            dest.close()
            await asyncio.wait_for(task, 2)
        responses = [json.loads(line) for line in sink.getvalue().splitlines()]
        assert sorted(r["id"] for r in responses) == ([2, 3] if notification else [1, 2, 3, 4])
        by_id = {r["id"]: r["result"] for r in responses}
        assert not by_id[2]["isError"] and "speech_in_progress" in str(by_id[3])
        if not notification:
            assert "cancelled" in str(by_id[1]) and "cancelled" in str(by_id[4])
        assert not bridge.active_id and not bridge.speaker
        assert sum(c.args[3] == "speak" for c in mcp.call.await_args_list) == 1
        assert sum(c.args[3] == "cancel" for c in mcp.call.await_args_list) == 1


async def test_cleanup_after_synthesis_exception(bridge):
    mcp.call.side_effect = [{"phase": 1, "status": "ok"}, RuntimeError("synthesis")]
    with pytest.raises(RuntimeError):
        await bridge.speak("测试")
    assert bridge.active_id is None and bridge.speaker is None
    assert not list(client.CONFIG.glob("play-*.json"))


@pytest.mark.parametrize(
    "failure",
    [
        client.ClientFailure("unauthorized", 401),
        client.ClientFailure("forbidden", 403),
        TimeoutError(),
        {},
        [],
    ],
)
async def test_auth_or_protocol_failure_never_launches(bridge, failure):
    mcp.call.side_effect = [failure]
    with pytest.raises((client.ClientFailure, TimeoutError)):
        await bridge.speak("测试")
    mcp.ensure.assert_not_awaited()


async def test_stdio_notifications_validation_recovery(monkeypatch, bridge):
    responses = await exchange(
        monkeypatch,
        bridge,
        {"jsonrpc": "2.0", "method": "ping"},
        {"jsonrpc": "2.0", "method": "tools/list"},
        dict(tool(1, "status"), params=[]),
        dict(tool(2, "status"), params={"name": "ai_sounds_status", "arguments": []}),
        tool(3, "speak", text="测试", play="false"),
        tool(4, "speak", text="测试", auto_start=0),
        tool(5, "missing"),
        {"jsonrpc": "2.0", "method": "missing", "id": 6},
        {"jsonrpc": "2.0", "method": "initialize", "params": {"protocolVersion": "unsupported"}, "id": 7},
        {"jsonrpc": "2.0", "method": "ping", "id": 8},
    )
    assert sorted(responses) == list(range(1, 9))
    assert [responses[i]["error"]["code"] for i in range(1, 7)] == [-32602] * 5 + [-32601]
    assert responses[7]["result"]["protocolVersion"] == "2025-03-26"
    assert responses[8]["result"] == {}
    mcp.call.assert_not_called()


async def test_auto_start_only_when_offline(bridge):
    mcp.gateway_present.return_value = False
    await bridge.speak("你好", do_play=False)
    mcp.ensure.assert_awaited_once_with(1, bridge.port, reuse=True)


async def test_reuse_does_not_stop_phase_two(monkeypatch):
    from unittest.mock import MagicMock

    for name in ("verify_roots", "verify_port_owner", "headers", "stop_server", "detached"):
        monkeypatch.setattr(launch, name, Mock())
    monkeypatch.setattr(launch, "state", Mock(return_value={"phase": 2, "pid": 12}))
    session = MagicMock()
    monkeypatch.setattr(launch.aiohttp, "ClientSession", session)
    session.return_value.__aenter__.return_value = http = MagicMock()
    response = http.get.return_value.__aenter__.return_value
    response.status = 200
    response.json = AsyncMock(return_value={"phase": 2, "status": "ok"})
    _, code, info = await launch.ensure(1, 17860, reuse=True)
    assert info["phase"] == 2 and code is None
    launch.detached.assert_not_called()
    launch.stop_server.assert_not_called()
    http.post.assert_not_called()
