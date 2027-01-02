"""Unit tests for Windows local RTC address helpers and stdio MCP server."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from aisounds import mcp_server, rtc
from tools import provision


def test_provision_mirror_url_ordering_and_fallback(monkeypatch, tmp_path):
    entry = {
        "file": "models/example.gguf",
        "url": "https://primary.example/file.gguf",
        "mirror_cn": "https://mirror.example/file.gguf",
        "size": 12,
        "sha256": "0" * 64,
    }
    assert provision.candidate_urls(entry, "default") == ["https://primary.example/file.gguf"]
    assert provision.candidate_urls(entry, "cn") == [
        "https://mirror.example/file.gguf",
        "https://primary.example/file.gguf",
    ]
    calls = []

    def fake_fetch(url, dest, size, sha):
        calls.append(url)
        if "mirror" in url:
            raise OSError("mirror down")
        return dest

    monkeypatch.setattr(provision, "fetch", fake_fetch)
    dest = tmp_path / "example.gguf"
    assert provision.fetch_with_fallback(entry, dest, "cn") == dest
    assert calls == ["https://mirror.example/file.gguf", "https://primary.example/file.gguf"]


def test_local_and_host_addresses_include_loopback():
    local = rtc.local_addresses()
    host = rtc.host_addresses()
    assert rtc.HOST in local
    assert rtc.HOST in host
    assert set(local).issubset(host)
    for addr in local:
        assert not addr.startswith("198.18.")
        assert not addr.startswith("198.19.")


def test_split_chunks_preserves_sentences_under_limit():
    long_text = "第一句话说完。" * 80
    chunks = mcp_server.split_chunks(long_text, limit=120)
    assert len(chunks) > 1
    assert all(len(c) <= 120 for c in chunks)
    assert "".join(c.replace(" ", "") for c in chunks) == long_text


def test_mcp_initialize_and_tools_list():
    bridge = mcp_server.McpBridge()
    init = asyncio.run(
        mcp_server.dispatch(
            bridge,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
        )
    )
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["serverInfo"]["name"] == "ai-sounds"

    listed = asyncio.run(mcp_server.dispatch(bridge, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
    names = [t["name"] for t in listed["result"]["tools"]]
    assert names == ["ai_sounds_speak", "ai_sounds_stop", "ai_sounds_status"]


def test_mcp_tool_call_dispatch_and_error_handling():
    bridge = mcp_server.McpBridge()
    bridge.status = AsyncMock(return_value={"online": True})
    res = asyncio.run(
        mcp_server.dispatch(
            bridge,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "ai_sounds_status", "arguments": {}},
            },
        )
    )
    assert res["result"]["isError"] is False
    assert '"online": true' in res["result"]["content"][0]["text"]

    unknown = asyncio.run(
        mcp_server.dispatch(
            bridge,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            },
        )
    )
    assert unknown["error"]["code"] == -32602


def test_adapter_policy_on_fixed_interfaces(monkeypatch):
    first = ["127.0.0.1", "192.168.1.2", "198.18.0.4", "198.19.255.254", "169.254.2.1", ("fe80::1", 0, 1)]
    second = ["192.168.1.2", "10.1.2.3", "172.31.255.254", "172.32.0.1", "203.0.113.42", "0.0.0.0"]
    adapters = [NS(ips=[NS(ip=addr) for addr in group]) for group in (first, second)]
    monkeypatch.setattr(rtc.ifaddr, "get_adapters", lambda: adapters)
    assert rtc.local_addresses() == [rtc.HOST, "192.168.1.2", "10.1.2.3", "172.31.255.254"]
    assert {"fe80::1", "::1", "198.19.255.254", "169.254.2.1"} <= rtc.host_addresses()
    assert "192.168.1.3" not in rtc.host_addresses()


@pytest.mark.parametrize(
    "remote,accept",
    [
        (rtc.HOST, True),
        ("192.168.1.2", True),
        ("192.168.1.3", False),
        ("198.18.0.1", False),
        ("198.19.0.1", False),
        ("169.254.2.1", False),
        ("::1", False),
        (None, False),
    ],
)
async def test_actual_nominated_pair_before_media(monkeypatch, remote, accept):
    pc = NS(connectionState="connected", close=AsyncMock(), getStats=AsyncMock(return_value={}))
    monkeypatch.setattr(rtc, "RTCPeerConnection", lambda config: pc)
    peer = rtc.BrowserPeer(lambda *_: None)
    peer.allowed = {rtc.HOST, "192.168.1.2"}
    pair = NS(
        local_addr=(rtc.HOST, 4000),
        remote_addr=(remote, 4001),
        local_candidate=NS(type="host"),
        remote_candidate=NS(type="prflx"),
    )
    peer.ice = NS(_nominated={1: pair} if remote else {})
    assert not peer.out.authorized.is_set()
    await peer.connection_changed()
    assert peer.connected.is_set() == accept
    assert (await peer.stats())["local_only"] == accept
    if accept:
        pc.close.assert_not_awaited()
    else:
        assert peer.closed and peer.end.is_set() and peer.error == "nonlocal_pair"
        pc.close.assert_awaited_once()
    await peer.close()


@pytest.mark.parametrize("field", ["stun_server", "turn_server"])
def test_external_ice_rejected(field):
    conn = NS(stun_server=None, turn_server=None, get_component_candidates=None)
    setattr(conn, field, ("example.invalid", 3478))
    ice = NS(iceGatherer=NS(_connection=conn))
    with pytest.raises(RuntimeError, match="external ICE"):
        rtc.restrict_local(NS(receiver=NS(transport=NS(transport=ice))))


def test_bad_mirror_parts_not_reused(monkeypatch, tmp_path):
    from tools import fetch

    good = b"good"
    calls = []

    def curl(command, **kw):
        url = command[-1]
        calls.append(url)
        Path(command[command.index("--output") + 1]).write_bytes(b"evil" if "mirror" in url else good)
        return NS(returncode=0, stdout=b"206")

    monkeypatch.setattr(fetch.sp, "run", curl)
    entry = {
        "file": "model",
        "url": "https://example.org/file",
        "mirror_cn": "https://mirror.example.org/file",
        "size": 4,
        "sha256": hashlib.sha256(good).hexdigest(),
    }
    dest = tmp_path / "model"
    assert provision.fetch_with_fallback(entry, dest, "cn") == dest
    assert calls == [entry["mirror_cn"], entry["url"]] and dest.read_bytes() == good
