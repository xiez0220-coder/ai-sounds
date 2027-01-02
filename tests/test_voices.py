"""Unit and integration tests for multi-voice discovery and style presets (P2-2)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from aisounds import brain, broker, client, dialogue, gateway, mcp_server, security, upstream, voices
from aisounds.paths import VOICE, save_bytes, save_json
from aisounds.rtc import Playout
from aisounds.security import Problem


def _write_verified_voice(voices_dir, licenses_dir, vid, blob=b"fake-breeze-voice", **extra):
    save_bytes(voices_dir / f"{vid}.breeze", blob)
    meta = {
        "voice_id": vid,
        "voice_sha256": hashlib.sha256(blob).hexdigest(),
        "language": "zh-CN",
        "real_person": False,
        **extra,
    }
    save_json(licenses_dir / f"{vid}.json", meta)
    return blob


def test_styles_catalog_and_validation():
    assert list(voices.STYLES) == ["natural", "gentle", "brisk", "calm", "cheerful", "serious"]
    assert voices.style_spec(None).id == "natural"
    assert voices.style_spec("cheerful").cfg_scale == 1.5
    assert voices.style_spec("serious").cfg_scale == 1.5
    assert voices.style_spec("calm").cfg_scale == 1.0
    assert voices.cfg_value(voices.style_spec("natural")) == 1
    assert voices.cfg_value(voices.style_spec("cheerful")) == 1.5

    catalog = voices.style_catalog()
    assert len(catalog) == 6
    assert catalog[0] == {"id": "natural", "label": "自然", "cfg_scale": 1.0}
    assert catalog[4] == {"id": "cheerful", "label": "轻快愉悦", "cfg_scale": 1.5}

    for bad in ("angry", "", 123, None):
        if bad is None:
            assert voices.style_spec(bad).id == "natural"
        else:
            with pytest.raises(Problem, match="invalid_style"):
                voices.style_spec(bad)


def test_discover_voices_ordering_integrity_and_fallback(tmp_path):
    vdir = tmp_path / "voices"
    ldir = tmp_path / "licenses"
    vdir.mkdir()
    ldir.mkdir()

    # Empty dir: fail-closed unless fallback=True.
    assert voices.discover_voices(vdir, ldir) == []
    fb = voices.discover_voices(vdir, ldir, fallback=True)
    assert len(fb) == 1 and fb[0]["voice_id"] == VOICE and fb[0]["name"] == "清禾"

    # Verified voices: qinghe always first, others sorted alphabetically.
    _write_verified_voice(vdir, ldir, "zeta", b"zeta-data", name="泽塔")
    _write_verified_voice(vdir, ldir, VOICE, b"qinghe-data")
    _write_verified_voice(vdir, ldir, "alpha", b"alpha-data", name="阿尔法", language="en-US")

    # Unlicensed voice -> skipped.
    save_bytes(vdir / "unlicensed.breeze", b"no-license")
    # Tampered voice -> skipped.
    _write_verified_voice(vdir, ldir, "tampered", b"good-bytes")
    save_bytes(vdir / "tampered.breeze", b"evil-bytes")
    # Bad voice_id in license -> skipped.
    _write_verified_voice(vdir, ldir, "mismatch", b"mismatch-bytes", voice_id="other")
    # Invalid filename -> skipped.
    save_bytes(vdir / "bad name.breeze", b"bad-name")
    # Corrupt license JSON -> skipped.
    save_bytes(vdir / "corrupt.breeze", b"corrupt-bytes")
    (ldir / "corrupt.json").write_text("{broken", encoding="utf8")

    found = voices.discover_voices(vdir, ldir)
    assert [v["voice_id"] for v in found] == [VOICE, "alpha", "zeta"]
    assert found[0]["name"] == "清禾"
    assert found[1]["name"] == "阿尔法" and found[1]["language"] == "en-US"
    assert found[2]["name"] == "泽塔" and found[2]["styles"] == list(voices.STYLES)


def test_stage_voices_verifies_all_and_fails_closed(tmp_path):
    vdir = tmp_path / "voices"
    ldir = tmp_path / "licenses"
    stage = tmp_path / "stage"
    vdir.mkdir()
    ldir.mkdir()
    stage.mkdir()

    # Missing default voice fails closed.
    _write_verified_voice(vdir, ldir, "alpha", b"alpha-data")
    with pytest.raises(RuntimeError, match="Voice integrity check failed"):
        voices.stage_voices(stage, vdir, ldir)

    # With qinghe + alpha + tampered, stages only verified ones.
    _write_verified_voice(vdir, ldir, VOICE, b"qinghe-data")
    save_bytes(vdir / "unverified.breeze", b"nope")
    staged = voices.stage_voices(stage, vdir, ldir)
    assert staged == [VOICE, "alpha"]
    assert (stage / f"{VOICE}.breeze").read_bytes() == b"qinghe-data"
    assert (stage / "alpha.breeze").read_bytes() == b"alpha-data"
    assert not (stage / "unverified.breeze").exists()


def test_security_voice_id_with_allowed_set():
    assert security.voice_id(VOICE) == VOICE
    with pytest.raises(Problem, match="voice_denied"):
        security.voice_id("alpha")
    assert security.voice_id("alpha", allowed={VOICE, "alpha"}) == "alpha"
    with pytest.raises(Problem, match="voice_denied"):
        security.voice_id("beta", allowed={VOICE, "alpha"})
    with pytest.raises(Problem, match="voice_denied"):
        security.voice_id(123, allowed={VOICE})


async def test_upstream_broker_and_brain_thread_voice_and_style(monkeypatch):
    assert upstream.parameters() == {"voice_id": VOICE, "seed": upstream.SEED, "cfg_scale": upstream.CFG}
    assert upstream.parameters(cfg=1.5, voice="alpha", instruction="Speak cheerfully.") == {
        "voice_id": "alpha",
        "seed": upstream.SEED,
        "cfg_scale": 1.5,
        "instruction": "Speak cheerfully.",
    }

    # upstream.connect checks voice_id match and sends instruction frame when provided.
    sent = []
    replies = iter(
        [
            {"type": "ready", "sample_rate": 24000},
            {"type": "started", "voice_id": "alpha"},
            {"type": "instruction_set"},
        ]
    )

    ws = SimpleNamespace(
        send_json=AsyncMock(side_effect=lambda payload: sent.append(payload)),
        close=AsyncMock(),
    )
    monkeypatch.setattr(upstream, "recv", AsyncMock(side_effect=lambda *_a, **_kw: next(replies)))
    session = SimpleNamespace(ws_connect=AsyncMock(return_value=ws))
    engine = SimpleNamespace(ws="ws://127.0.0.1:19999")
    conn = await upstream.connect(session, engine, cfg=1.5, voice="alpha", instruction="Speak cheerfully.")
    assert conn is ws
    assert sent == [
        {"type": "start", "voice_id": "alpha", "seed": upstream.SEED, "cfg_scale": 1.5},
        {"type": "instruction", "instruction": "Speak cheerfully."},
    ]

    # Broker.speech forwards voice, instruction, cfg.
    req_mock = AsyncMock(return_value="ok")
    monkeypatch.setattr(upstream, "request", req_mock)
    b = broker.Broker(object(), engine=SimpleNamespace())
    assert await b.speech("你好", voice="alpha", instruction="Speak gently.", cfg=1) == "ok"
    req_mock.assert_awaited_once_with(
        b.http, b.engine, "你好", cfg=1, voice="alpha", instruction="Speak gently."
    )

    # brain.speak_answer forwards voice, instruction, cfg to up.connect.
    connect_mock = AsyncMock()
    monkeypatch.setattr(brain.up, "connect", connect_mock)

    class FakeNative:
        closed = False

        async def send_json(self, part):
            pass

        async def close(self):
            self.closed = True

    native = FakeNative()
    connect_mock.return_value = native
    frames = iter([b"\x01\x02" * 100, {"type": "done"}])
    monkeypatch.setattr(brain.up, "recv", AsyncMock(side_effect=lambda *_a, **_kw: next(frames)))

    @asynccontextmanager
    async def lease(owner, ticket):
        yield

    fake_broker = SimpleNamespace(lease=lease, http="H", engine="E")
    playout = Playout()
    gen = playout.begin()

    async def tokens():
        yield "你好。"

    reply, n = await brain.speak_answer(
        fake_broker,
        "duplex",
        "t1",
        playout,
        gen,
        tokens(),
        brain.Timeline(0),
        AsyncMock(),
        AsyncMock(),
        voice="alpha",
        instruction="Speak gently.",
        cfg=1.5,
    )
    assert reply == "你好。" and n == 1
    connect_mock.assert_awaited_once_with("H", "E", cfg=1.5, voice="alpha", instruction="Speak gently.")


@pytest.mark.parametrize(("start_style", "next_style"), [("serious", "calm"), ("natural", "cheerful")])
async def test_gateway_voices_speak_and_stream_endpoints(tmp_path, monkeypatch, start_style, next_style):
    cfg_dir = tmp_path / "config"
    log_dir = tmp_path / "logs"
    vdir = tmp_path / "voices"
    ldir = tmp_path / "licenses"
    for d in (cfg_dir, log_dir, vdir, ldir):
        d.mkdir()
    _write_verified_voice(vdir, ldir, VOICE, b"qinghe-bytes")
    _write_verified_voice(vdir, ldir, "xiaoyu", b"xiaoyu-bytes", name="小雨")

    monkeypatch.setattr(security, "CONFIG", cfg_dir)
    monkeypatch.setattr(gateway, "LOGS", log_dir)
    monkeypatch.setattr(voices, "VOICES", vdir)
    monkeypatch.setattr(voices, "PRIVATE", tmp_path)

    gw = gateway.Gateway(port=17860, phase=1, idle=60, tag="test")
    app = gw.app()

    speech_calls = []

    async def fake_speech(text, voice=VOICE, instruction=None, cfg=1):
        speech_calls.append((text, voice, instruction, cfg))

        class Resp:
            class Content:
                async def iter_any(self):
                    yield b"\x00\x01" * 200

            content = Content()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

        return Resp()

    @asynccontextmanager
    async def fake_lease(owner, ident):
        yield SimpleNamespace(started=1.0, enqueued=1.0)

    async with TestClient(TestServer(app, host="127.0.0.1")) as http_client:
        host_header = f"127.0.0.1:{http_client.server.port}"
        gw.origin = f"http://{host_header}"
        gw.broker.lease = fake_lease
        gw.broker.speech = fake_speech
        hdrs = {"Authorization": "Bearer " + gw.access.keys["codex"], "Host": host_header}

        # GET /v1/voices returns voices, styles, defaults; POST 405; /v1/voices/{id} 404.
        r = await http_client.get("/v1/voices", headers=hdrs)
        assert r.status == 200
        body = await r.json()
        assert [v["voice_id"] for v in body["voices"]] == [VOICE, "xiaoyu"]
        assert body["default_voice"] == VOICE
        assert body["default_style"] == "natural"
        assert [s["id"] for s in body["styles"]] == list(voices.STYLES)
        assert (await http_client.post("/v1/voices", headers=hdrs)).status == 405
        assert (await http_client.get("/v1/voices/qinghe", headers=hdrs)).status == 404
        assert (await http_client.delete("/v1/voices/qinghe", headers=hdrs)).status == 404
        bad = await http_client.post("/v1/speak", headers=hdrs, json={"text": "测试", "other": 1})
        assert bad.status == 400 and (await bad.json())["error"] == "invalid_fields"

        # POST /v1/speak accepts multi-voice + style and rejects invalid ones.
        r_ok = await http_client.post(
            "/v1/speak",
            headers=hdrs,
            json={"text": "你好", "voice_id": "xiaoyu", "style": "cheerful", "format": "wav"},
        )
        assert r_ok.status == 200
        assert speech_calls[-1] == (
            "你好",
            "xiaoyu",
            voices.STYLES["cheerful"].instruction,
            1.5,
        )

        r_bad_style = await http_client.post(
            "/v1/speak", headers=hdrs, json={"text": "你好", "style": "unknown"}
        )
        assert r_bad_style.status == 422 and (await r_bad_style.json())["error"] == "invalid_style"

        r_bad_voice = await http_client.post(
            "/v1/speak", headers=hdrs, json={"text": "你好", "voice_id": "unlicensed"}
        )
        assert r_bad_voice.status == 403 and (await r_bad_voice.json())["error"] == "voice_denied"

        # GET /v1/stream supports style in start and instruction frames.
        connect_calls = []
        forwarded = []

        async def fake_connect(http, engine, *, cfg=1, voice=VOICE, instruction=None):
            connect_calls.append((voice, instruction, cfg))
            done = asyncio.Event()

            class FakeNative:
                closed = False

                async def send_json(self, part):
                    forwarded.append(part)
                    if part["type"] == "end":
                        done.set()

                async def close(self):
                    self.closed = True

            fake_native = FakeNative()
            fake_native.done = done
            return fake_native

        async def fake_recv(native, timeout=60):
            await native.done.wait()
            return {"type": "done"}

        monkeypatch.setattr(gateway.up, "connect", fake_connect)
        monkeypatch.setattr(gateway.up, "recv", fake_recv)

        async with http_client.ws_connect("/v1/stream", headers=hdrs) as ws:
            assert (await ws.receive_json())["type"] == "ready"
            await ws.send_json(
                {"type": "start", "voice_id": "xiaoyu", "style": start_style, "request_id": "req1"}
            )
            started = await ws.receive_json()
            assert started["type"] == "started" and started["voice_id"] == "xiaoyu"
            assert started["style"] == start_style
            await ws.send_json({"type": "instruction", "style": next_style})
            assert (await ws.receive_json())["type"] == "style_requires_restart"
            await ws.send_json({"type": "end", "text": "你好"})
            assert (await ws.receive_json())["type"] == "done"

        spec = voices.STYLES[start_style]
        assert connect_calls == [
            ("xiaoyu", spec.instruction if start_style != "natural" else None, spec.cfg_scale)
        ]
        assert [p["type"] for p in forwarded] == ["end"]


async def test_dialogue_offer_voice_command_and_answer(monkeypatch):
    peer = SimpleNamespace(
        out=Playout(),
        end=asyncio.Event(),
        connected=asyncio.Event(),
        answer=AsyncMock(return_value="v=0\r\n"),
        close=AsyncMock(),
    )
    peer.connected.set()
    llm_stub = SimpleNamespace(
        busy=0,
        last_use=0,
        start=AsyncMock(),
        is_local=False,
        display_name="gpt-4o-mini",
        max_tokens=160,
    )
    gw_stub = SimpleNamespace(
        http=None,
        broker=None,
        note=Mock(),
        allowed_voices=lambda: {VOICE, "xiaoyu"},
    )
    front_stub = SimpleNamespace(
        gateway=gw_stub,
        llm=llm_stub,
        models=Mock(),
        warm=AsyncMock(),
    )
    monkeypatch.setattr(dialogue, "BrowserPeer", lambda receive: peer)
    monkeypatch.setattr(dialogue, "Listener", lambda *a: SimpleNamespace(reset=Mock(), close=AsyncMock()))
    monkeypatch.setattr(
        gw_stub,
        "voice_catalog",
        lambda **kw: [
            {"voice_id": VOICE, "name": "清禾"},
            {"voice_id": "xiaoyu", "name": "小雨"},
        ],
        raising=False,
    )

    ws = SimpleNamespace(closed=False, send_json=AsyncMock(), close=AsyncMock())
    session = dialogue.Session(front_stub, ws)
    try:
        # Invalid voice in offer fails before accepting offer.
        with pytest.raises(Problem, match="voice_denied"):
            await session.handle({"type": "offer", "sdp": "v=0", "mode": "headset", "voice_id": "bad"})
        assert not session.accepted_offer

        # Valid offer with voice_id + style sets session state and emits them in ready.
        await session.handle(
            {"type": "offer", "sdp": "v=0", "mode": "headset", "voice_id": "xiaoyu", "style": "gentle"}
        )
        await session.startup
        events = []
        while not session.events.empty():
            events.append(session.events.get_nowait())
        ready = next(e for e in events if e["type"] == "ready")
        assert ready["voice_id"] == "xiaoyu"
        assert ready["voice"] == "小雨"
        assert ready["style"] == "gentle"
        assert ready["local"] is False
        assert ready["model"] == "gpt-4o-mini"

        # Live voice command updates atomically; invalid style does not mutate voice.
        with pytest.raises(Problem, match="invalid_style"):
            await session.handle({"type": "voice", "voice_id": VOICE, "style": "nope"})
        assert session.voice == "xiaoyu" and session.style == "gentle"

        await session.handle({"type": "voice", "voice_id": VOICE, "style": "cheerful"})
        ev = session.events.get_nowait()
        assert ev["type"] == "voice" and ev["voice_id"] == VOICE and ev["style"] == "cheerful"

        # Answer forwards voice/instruction/cfg to speak_answer.
        captured = {}

        async def fake_speak_answer(
            broker_arg, owner, ticket, playout, gen, tokens, timeline, delta, mark, **kwargs
        ):
            captured.update(kwargs)
            playout.finish(gen)
            return "好的。", 1

        monkeypatch.setattr(dialogue, "speak_answer", fake_speak_answer)
        monkeypatch.setattr(dialogue, "stream_answer", lambda *a, **k: iter(()))
        await session.answer("你好", session.turn, 0.0)
        assert captured == {
            "voice": VOICE,
            "instruction": voices.STYLES["cheerful"].instruction,
            "cfg": 1.5,
        }
    finally:
        await session.close()


def test_client_cli_style_flag(monkeypatch):
    class Out(io.StringIO):
        def reconfigure(self, **kwargs):
            pass

    monkeypatch.setattr(sys, "argv", ["client", "speak", "--stdin", "--style", "cheerful"])
    run_mock = AsyncMock(return_value={"status": "skipped"})
    monkeypatch.setattr(client, "run", run_mock)
    monkeypatch.setattr(sys, "stdout", Out())
    assert client.main() == 0
    assert run_mock.await_args.args[0].style == "cheerful"


async def test_client_and_mcp_forward_voice_and_style(monkeypatch):
    # client.speak helper.
    called = []

    async def fake_call(http, owner, method, prefix, data=None, *, url=client.URL):
        called.append((owner, method, prefix, data))
        return {"status": "skipped"}

    monkeypatch.setattr(client, "call", fake_call)
    await client.speak(None, "codex", "你好", voice_id="xiaoyu", style="calm", request_id="r1")
    assert called[-1] == (
        "codex",
        "POST",
        "speak",
        {"request_id": "r1", "text": "你好", "voice_id": "xiaoyu", "format": "wav", "style": "calm"},
    )
    with pytest.raises(Problem, match="invalid_style"):
        await client.speak(None, "codex", "你好", style="bad")

    # MCP tool schema & dispatch forwarding.
    speak_tool = next(t for t in mcp_server.TOOLS if t["name"] == "ai_sounds_speak")
    props = speak_tool["inputSchema"]["properties"]
    assert "voice_id" in props and "style" in props
    assert props["style"]["enum"] == list(voices.STYLES)

    bridge = mcp_server.McpBridge()
    bridge.speak = AsyncMock(return_value={"status": "played", "voice_id": "xiaoyu", "style": "gentle"})
    res = await mcp_server.dispatch(
        bridge,
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "ai_sounds_speak",
                "arguments": {"text": "你好", "voice_id": "xiaoyu", "style": "gentle", "play": False},
            },
        },
    )
    assert res["result"]["isError"] is False
    bridge.speak.assert_awaited_once_with(
        "你好", do_play=False, auto_start=True, voice_id="xiaoyu", style="gentle"
    )


@asynccontextmanager
async def voice_api(monkeypatch, tmp_path):
    monkeypatch.setattr(gateway, "LOGS", tmp_path)
    gw = gateway.Gateway(17860)
    async with TestClient(TestServer(gw.app())) as http:
        gw.origin = str(http.make_url("/")).rstrip("/")
        headers = {"Authorization": "Bearer " + gw.access.keys["codex"]}
        yield gw, http, headers


@pytest.mark.parametrize("other", [False, True])
async def test_invalid_default_fails_closed(monkeypatch, tmp_path, other):
    (voices.VOICES / f"{VOICE}.breeze").write_bytes(b"changed")
    if other:
        _write_verified_voice(voices.VOICES, voices.PRIVATE / "licenses", "other")
    async with voice_api(monkeypatch, tmp_path) as (gw, http, headers):
        for response in (
            await http.get("/v1/voices", headers=headers),
            await http.post("/v1/speak", json={"text": "你好"}, headers=headers),
        ):
            assert response.status == 503
            assert await response.json() == {"error": "voice_integrity_failed"}
        assert gw.broker.engine.starts == 0


async def test_mounted_snapshot_until_idle_and_reload(monkeypatch, tmp_path):
    from aisounds.engines import Engine

    vdir, ldir = voices.VOICES, voices.PRIVATE / "licenses"
    _write_verified_voice(vdir, ldir, "extra", name="旧音色")
    async with voice_api(monkeypatch, tmp_path) as (gw, http, headers):
        engine = gw.broker.engine
        engine.ports = [10001, 10002]
        await asyncio.to_thread(engine.args)
        mounted = engine.voices

        async def catalog():
            return await (await http.get("/v1/voices", headers=headers)).json()

        with monkeypatch.context() as patch:
            patch.setattr(Engine, "running", property(lambda self: True))
            assert not (await catalog())["pending_restart"]
            _write_verified_voice(vdir, ldir, "new", b"new")
            assert (await catalog())["pending_restart"]
            assert gw.allowed_voices() == {VOICE, "extra"}
            _write_verified_voice(vdir, ldir, "extra", b"replacement", name="新音色")
            assert (await catalog())["voices"][1]["name"] == "旧音色"
            assert engine.voices == mounted
            (vdir / "extra.breeze").unlink()
            (vdir / "new.breeze").write_bytes(b"invalid")
            assert (await catalog())["pending_restart"]
            assert gw.allowed_voices() == {VOICE, "extra"}
            assert (Path(engine.stage.name) / "extra.breeze").is_file()
        await engine.stop()
        assert [v["voice_id"] for v in (await catalog())["voices"]] == [VOICE]
        _write_verified_voice(vdir, ldir, "new", b"fixed")
        assert not (await catalog())["pending_restart"]
        assert gw.allowed_voices() == {VOICE, "new"}


@pytest.mark.parametrize("failure", ["wrong_voice", "bad_ack", "binary", "timeout", "cancel"])
async def test_native_handshake_failure_closes_socket(monkeypatch, failure):
    ws = SimpleNamespace(send_json=AsyncMock(), close=AsyncMock())
    replies = [{"type": "ready", "sample_rate": 24000}, {"type": "started", "voice_id": VOICE}]
    error = upstream.EngineError
    if failure == "wrong_voice":
        replies[1]["voice_id"] = "wrong"
    elif failure == "bad_ack":
        replies.append({"type": "done"})
    elif failure == "binary":
        replies.append(b"pcm")
    else:
        error = TimeoutError if failure == "timeout" else asyncio.CancelledError
        replies.append(error())
    monkeypatch.setattr(upstream, "recv", AsyncMock(side_effect=replies))
    session = SimpleNamespace(ws_connect=AsyncMock(return_value=ws))
    with pytest.raises(error):
        await upstream.connect(session, SimpleNamespace(ws="local"), instruction="test")
    ws.close.assert_awaited_once()


async def test_tts_receive_deadline_follows_first_send(monkeypatch):
    started = asyncio.Event()
    ws = SimpleNamespace(send_json=AsyncMock(), close=AsyncMock())

    async def tokens():
        started.set()
        await asyncio.sleep(0.01)
        yield "第一句。"

    async def read(native, timeout):
        assert started.is_set() and ws.send_json.await_count >= 1 and timeout == 25
        return b"\0\0" if not playout.pcm else {"type": "done"}

    @asynccontextmanager
    async def lease(*args):
        yield

    monkeypatch.setattr(upstream, "connect", AsyncMock(return_value=ws))
    monkeypatch.setattr(upstream, "recv", read)
    playout = Playout()
    await brain.speak_answer(
        SimpleNamespace(lease=lease, http=None, engine=None),
        "duplex",
        "test",
        playout,
        playout.begin(),
        tokens(),
        brain.Timeline(0),
        AsyncMock(),
        AsyncMock(),
    )
