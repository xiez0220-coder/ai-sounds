"""Unit and gateway tests for configurable OpenAI-compatible LLM backend (P2-1)."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from aisounds import brain, dialogue, gateway, llm, security
from aisounds.engines import Engine
from aisounds.security import Problem


def _make_gateway_app(tmp_path, monkeypatch, phase=2):
    cfg_dir = tmp_path / "config"
    log_dir = tmp_path / "logs"
    cfg_dir.mkdir()
    log_dir.mkdir()
    monkeypatch.setattr(security, "CONFIG", cfg_dir)
    monkeypatch.setattr(llm, "CONFIG", cfg_dir)
    monkeypatch.setattr(gateway, "LOGS", log_dir)
    gw = gateway.Gateway(port=17860, phase=phase, idle=60, tag="test")
    app = gw.app()
    return gw, app, cfg_dir


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://api.openai.com", "https://api.openai.com/v1/chat/completions"),
        ("https://api.openai.com/", "https://api.openai.com/v1/chat/completions"),
        ("https://api.openai.com/v1", "https://api.openai.com/v1/chat/completions"),
        ("https://api.openai.com/v1/", "https://api.openai.com/v1/chat/completions"),
        ("https://api.openai.com/v1/chat/completions", "https://api.openai.com/v1/chat/completions"),
        ("https://api.openai.com/v1/chat/completions/", "https://api.openai.com/v1/chat/completions"),
        ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1/chat/completions"),
        ("http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/v1/chat/completions"),
    ],
)
def test_completions_url_normalization(raw, expected):
    assert llm.normalize_completions_url(raw) == expected


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://example.com/v1",
        "file:///etc/passwd",
        "ws://127.0.0.1:8080/v1",
        "https://user:pass@api.openai.com/v1",
        "https://user@api.openai.com/v1",
        "https://api.openai.com/v1?x=1",
        "https://api.openai.com/v1#frag",
        "https://api.openai.com/v1 ",
        " https://api.openai.com/v1",
        "https://api.openai.com/v1\r\nX: 1",
        "https://api.openai.com/v1\x00",
        "https://",
        "https://api.openai.com:99999/v1",
        "not-a-url",
        123,
    ],
)
def test_invalid_base_url_rejected(bad_url):
    with pytest.raises(Problem, match="invalid_base_url"):
        llm.validate_config({"provider": "openai", "base_url": bad_url, "model": "gpt-4o-mini"})


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"provider": "anthropic"}, "invalid_provider"),
        ({"provider": "openai", "base_url": "https://api.example.com/v1", "model": ""}, "invalid_model"),
        (
            {"provider": "openai", "base_url": "https://api.example.com/v1", "model": "a\nb"},
            "invalid_model",
        ),
        ({"api_key": "sk-bad\r\nkey"}, "invalid_api_key"),
        ({"system_prompt": "字" * 1201}, "invalid_system_prompt"),
        ({"system_prompt": "hi\x00there"}, "invalid_system_prompt"),
        ({"temperature": -0.1}, "invalid_temperature"),
        ({"temperature": 1.6}, "invalid_temperature"),
        ({"temperature": float("nan")}, "invalid_temperature"),
        ({"temperature": True}, "invalid_temperature"),
        ({"max_tokens": 31}, "invalid_max_tokens"),
        ({"max_tokens": 1025}, "invalid_max_tokens"),
        ({"max_tokens": True}, "invalid_max_tokens"),
        ({"max_tokens": 120.5}, "invalid_max_tokens"),
        ({"timeout_s": 4}, "invalid_timeout"),
        ({"timeout_s": 121}, "invalid_timeout"),
        ({"timeout_s": False}, "invalid_timeout"),
    ],
)
def test_schema_validation_errors(patch, code):
    with pytest.raises(Problem, match=code):
        llm.validate_config(patch)


def test_api_key_masking_and_public_config():
    assert llm.mask_api_key("") == ""
    assert llm.mask_api_key("abc") == "***"
    assert llm.mask_api_key("1234567") == "***"
    assert llm.mask_api_key("12345678") == "123...5678"
    assert llm.mask_api_key("sk-supersecretabcd") == "sk-...abcd"

    cfg = llm.validate_config(
        {
            "provider": "openai",
            "base_url": "https://api.example.com/v1",
            "model": "gpt-4o-mini",
            "api_key": "sk-supersecretabcd",
            "system_prompt": "简洁回答。",
            "temperature": 0.4,
            "max_tokens": 256,
            "timeout_s": 30,
        }
    )
    pub = llm.public_config(cfg)
    assert "api_key" not in pub
    assert "sk-supersecretabcd" not in json.dumps(pub)
    assert pub == {
        "provider": "openai",
        "base_url": "https://api.example.com/v1",
        "model": "gpt-4o-mini",
        "has_api_key": True,
        "api_key_hint": "sk-...abcd",
        "system_prompt": "简洁回答。",
        "temperature": 0.4,
        "max_tokens": 256,
        "timeout_s": 30,
        "active_model": "gpt-4o-mini",
        "local": False,
    }


def test_load_save_and_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "CONFIG", tmp_path)
    for var in (llm.ENV_PROVIDER, llm.ENV_BASE_URL, llm.ENV_MODEL, llm.ENV_API_KEY):
        monkeypatch.delenv(var, raising=False)

    assert llm.load_config() == llm.LLMConfig()

    saved = llm.validate_config(
        {
            "provider": "openai",
            "base_url": "http://127.0.0.1:11434/v1/",
            "model": "qwen2.5:7b",
            "api_key": "sk-file-12345678",
            "temperature": 0.3,
            "max_tokens": 200,
            "timeout_s": 40,
        }
    )
    llm.save_config(saved)
    loaded = llm.load_config()
    assert loaded == saved
    assert loaded.base_url == "http://127.0.0.1:11434/v1"

    # Env overrides file config.
    monkeypatch.setenv(llm.ENV_MODEL, "deepseek-chat")
    monkeypatch.setenv(llm.ENV_BASE_URL, "https://api.deepseek.com")
    monkeypatch.setenv(llm.ENV_API_KEY, "sk-env-secret9999")
    overlaid = llm.load_config()
    assert overlaid.model == "deepseek-chat"
    assert overlaid.base_url == "https://api.deepseek.com"
    assert overlaid.api_key == "sk-env-secret9999"

    # Invalid env falls back safely to local.
    monkeypatch.setenv(llm.ENV_BASE_URL, "ftp://bad-url")
    assert llm.load_config().provider == "local"

    # Corrupt file falls back safely to local.
    monkeypatch.delenv(llm.ENV_BASE_URL)
    monkeypatch.delenv(llm.ENV_MODEL)
    monkeypatch.delenv(llm.ENV_API_KEY)
    (tmp_path / "llm.json").write_text("{not-json", encoding="utf8")
    assert llm.load_config().provider == "local"


def test_remote_llm_duck_typing_and_create_llm(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "CONFIG", tmp_path)
    local_engine = llm.create_llm("unit", 60, llm.LLMConfig())
    assert isinstance(local_engine, Engine)
    assert local_engine.kind == "llm"

    for url, expected_local in [
        ("http://127.0.0.1:11434/v1", True),
        ("http://localhost:8000", True),
        ("http://[::1]:8000/v1", True),
        ("https://api.openai.com/v1", False),
    ]:
        cfg = llm.validate_config(
            {"provider": "openai", "base_url": url, "model": "demo-model", "api_key": "sk-12345678"}
        )
        remote = llm.create_llm("unit", 60, cfg)
        assert isinstance(remote, llm.RemoteLLM)
        assert remote.kind == "llm"
        assert remote.running is True
        assert remote.state_name == "ready"
        assert remote.pid is None
        assert remote.starts == 0
        assert remote.needs_warmup is False
        assert remote.send_seed is False
        assert remote.is_local is expected_local
        assert remote.display_name == "demo-model"
        assert remote.headers == {"Authorization": "Bearer sk-12345678"}
        assert remote.timeout.total == 45
        assert remote.timeout.sock_read == cfg.timeout_s


async def test_stream_answer_and_test_llm_with_remote_server(monkeypatch):
    seen = []

    async def completions(request):
        seen.append((request.path, dict(request.headers), await request.json()))
        if request.headers.get("Authorization") != "Bearer sk-remote-secret99":
            return web.json_response({"error": "bad key"}, status=401)
        body = (
            'data: {"choices":[{"delta":{"content":"你好，"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{"content":"很高兴见到你。"},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        )
        return web.Response(text=body, content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", completions)

    async with (
        TestServer(app, host="127.0.0.1") as server,
        aiohttp.ClientSession(trust_env=False) as http,
    ):
        base = str(server.make_url("/")).rstrip("/")
        cfg = llm.validate_config(
            {
                "provider": "openai",
                "base_url": base,
                "model": "gpt-test",
                "api_key": "sk-remote-secret99",
                "system_prompt": "只说一句话。",
                "temperature": 0.5,
                "max_tokens": 220,
                "timeout_s": 15,
            }
        )
        remote = llm.RemoteLLM(cfg)
        await remote.start(http)
        assert remote.last_use > 0
        assert await remote.idle() is False
        await remote.stop()

        parts = [p async for p in brain.stream_answer(http, remote, "打个招呼")]
        assert parts == ["你好，", "很高兴见到你。"]
        path, hdrs, body_json = seen[0]
        assert path == "/v1/chat/completions"
        assert hdrs["Authorization"] == "Bearer sk-remote-secret99"
        assert body_json["model"] == "gpt-test"
        assert body_json["messages"][0] == {"role": "system", "content": "只说一句话。"}
        assert body_json["temperature"] == 0.5
        assert body_json["max_tokens"] == 220
        assert body_json["stream"] is True
        assert "seed" not in body_json

        ok = await llm.test_llm(http, cfg)
        assert ok["ok"] is True and ok["model"] == "gpt-test" and ok["latency_ms"] >= 0

        bad_cfg = llm.validate_config(
            {"provider": "openai", "base_url": base, "model": "gpt-test", "api_key": "sk-wrong-secret00"}
        )
        failed = await llm.test_llm(http, bad_cfg)
        assert failed == {"ok": False, "error": "llm_request_failed"}
        assert "sk-wrong-secret00" not in json.dumps(failed)

    monkeypatch.setattr(llm, "LLM_MODEL", SimpleNamespace(is_file=lambda: True))
    assert await llm.test_llm(None, llm.LLMConfig()) == {
        "ok": True,
        "model": "Qwen2.5 1.5B",
        "local": True,
    }
    monkeypatch.setattr(llm, "LLM_MODEL", SimpleNamespace(is_file=lambda: False))
    missing = await llm.test_llm(None, llm.LLMConfig())
    assert missing["ok"] is False and missing["error"] == "local_model_missing"


async def test_gateway_llm_endpoints_auth_persistence_and_reload(tmp_path, monkeypatch):
    gw, app, cfg_dir = _make_gateway_app(tmp_path, monkeypatch, phase=2)
    monkeypatch.setattr(llm, "LLM_MODEL", SimpleNamespace(is_file=lambda: True))

    async def fake_test(http, cfg, local_engine=None):
        return {"ok": True, "latency_ms": 12.5, "model": cfg.model or "Qwen2.5 1.5B"}

    monkeypatch.setattr(llm, "test_llm", fake_test)

    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        host_header = f"127.0.0.1:{client.server.port}"
        gw.origin = f"http://{host_header}"
        studio = {"Authorization": "Bearer " + gw.access.keys["studio"], "Host": host_header}
        codex = {"Authorization": "Bearer " + gw.access.keys["codex"], "Host": host_header}
        dsh = {"Authorization": "Bearer " + gw.access.keys["dsh"], "Host": host_header}

        # codex and dsh are denied on all /v1/llm* endpoints.
        for hdrs in (codex, dsh):
            assert (await client.get("/v1/llm", headers=hdrs)).status == 403
            assert (await client.post("/v1/llm", headers=hdrs, json={"provider": "local"})).status == 403
            assert (await client.post("/v1/llm/test", headers=hdrs, json={})).status == 403

        # studio and web-* sessions are allowed.
        inv = await client.post("/v1/invite", headers=studio)
        code = (await inv.json())["code"]
        ex = await client.post(
            "/v1/exchange", headers={"Origin": gw.origin, "Host": host_header}, json={"code": code}
        )
        web_hdrs = {"Authorization": "Bearer " + (await ex.json())["session"], "Host": host_header}

        res = await client.get("/v1/llm", headers=web_hdrs)
        assert res.status == 200
        data = await res.json()
        assert data["provider"] == "local" and data["local"] is True and "api_key" not in data

        # Health includes llm info and cloud_fallback=False.
        health = await (await client.get("/v1/health", headers=studio)).json()
        assert health["cloud_fallback"] is False
        assert health["llm"] == {"provider": "local", "model": "Qwen2.5 1.5B", "local": True}

        # Reject unknown field.
        bad = await client.post("/v1/llm", headers=studio, json={"provider": "local", "extra": 1})
        assert bad.status == 400 and (await bad.json())["error"] == "invalid_fields"

        # Save openai config; reloads front.llm and never leaks raw key.
        old_stop = AsyncMock()
        gw.front.llm.stop = old_stop
        upd = await client.post(
            "/v1/llm",
            headers=web_hdrs,
            json={
                "provider": "openai",
                "base_url": "https://api.example.com/v1/",
                "model": "gpt-4o-mini",
                "api_key": "sk-secret-keep9999",
                "temperature": 0.4,
                "max_tokens": 200,
                "timeout_s": 30,
            },
        )
        assert upd.status == 200
        body = await upd.json()
        assert "api_key" not in body
        assert "sk-secret-keep9999" not in json.dumps(body)
        assert body["provider"] == "openai"
        assert body["has_api_key"] is True
        assert body["api_key_hint"] == "sk-...9999"
        assert body["active_model"] == "gpt-4o-mini"
        assert body["local"] is False
        assert isinstance(gw.front.llm, llm.RemoteLLM)
        old_stop.assert_awaited_once()
        assert (cfg_dir / "llm.json").is_file()

        # Omitting api_key preserves stored secret; empty string clears it.
        keep = await client.post(
            "/v1/llm",
            headers=studio,
            json={"provider": "openai", "model": "gpt-4.1-mini"},
        )
        assert keep.status == 200
        keep_data = await keep.json()
        assert keep_data["has_api_key"] is True and keep_data["api_key_hint"] == "sk-...9999"

        cleared = await client.post("/v1/llm", headers=studio, json={"api_key": ""})
        assert cleared.status == 200
        cleared_data = await cleared.json()
        assert cleared_data["has_api_key"] is False and cleared_data["api_key_hint"] == ""

        # Active dialogue session blocks POST /v1/llm with 409 session_in_use.
        gw.front.current = object()
        busy = await client.post("/v1/llm", headers=studio, json={"provider": "local"})
        assert busy.status == 409 and (await busy.json())["error"] == "session_in_use"
        gw.front.current = None

        # POST /v1/llm/test tests candidate without mutating saved config.
        tested = await client.post(
            "/v1/llm/test",
            headers=web_hdrs,
            json={"provider": "openai", "base_url": "https://api.example.com/v1", "model": "probe-m"},
        )
        assert tested.status == 200
        assert (await tested.json())["model"] == "probe-m"
        assert gw.llm_config.model == "gpt-4.1-mini"

        # Health reflects remote llm.
        health2 = await (await client.get("/v1/health", headers=studio)).json()
        assert health2["llm"] == {"provider": "openai", "model": "gpt-4.1-mini", "local": False}


async def test_front_warm_skips_warmup_prompts_for_remote_llm(monkeypatch):
    cfg = llm.validate_config(
        {"provider": "openai", "base_url": "https://api.example.com/v1", "model": "remote-m"}
    )

    @asynccontextmanager
    async def lease(owner):
        yield

    gw = SimpleNamespace(
        idle=60,
        tag="test",
        http=object(),
        broker=SimpleNamespace(lease=lease),
        llm_config=cfg,
    )
    front = dialogue.Front(gw)
    assert isinstance(front.llm, llm.RemoteLLM)
    front.models = SimpleNamespace(turn=Mock())
    called = False

    def fail_stream(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("warmup should be skipped for RemoteLLM")

    monkeypatch.setattr(dialogue, "stream_answer", fail_stream)
    await front.warm()
    assert not called and front.llm.last_use > 0


@pytest.mark.parametrize(
    ("url", "keep"),
    [
        ("https://EXAMPLE.org:443/other", True),
        ("https://other.example/", False),
        ("https://example.org:8443", False),
        ("http://localhost:8080", False),
    ],
)
def test_credentials_bound_to_origin(url, keep, monkeypatch):
    saved = llm.validate_config(
        {"provider": "openai", "model": "old", "api_key": "secret", "base_url": "https://example.org/v1"}
    )
    assert llm.validate_config({"model": "new"}, saved).api_key == "secret"
    llm.save_config(saved)
    for patch in ({"base_url": url}, {"base_url": url, "api_key": None}):
        assert llm.candidate(patch)[1].api_key == ("secret" if keep else "")
    monkeypatch.setenv(llm.ENV_BASE_URL, url)
    assert llm.load_config().api_key == ("secret" if keep else "")


@pytest.mark.parametrize(
    "url", ["http://example.org", "http://192.168.0.2", "https://[::1", "http://[::1]bad", "http://x[::1]"]
)
def test_reject_insecure_and_malformed_endpoints(url):
    with pytest.raises(Problem, match="invalid_base_url") as exc:
        llm.validate_config({"base_url": url})
    assert exc.value.status == 422


@asynccontextmanager
async def studio_gateway(tmp_path, monkeypatch, initial=None):
    gw, app, folder = _make_gateway_app(tmp_path, monkeypatch)
    if initial:
        llm.save_config(initial)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        gw.origin = str(client.make_url("/")).rstrip("/")
        headers = {"Authorization": "Bearer " + gw.access.keys["studio"]}

        async def post(data, path=""):
            return await client.post("/v1/llm" + path, json=data, headers=headers)

        yield gw, post, folder / "llm.json"


@pytest.mark.parametrize("code", [302, 307])
async def test_probe_and_save_across_two_origins(tmp_path, monkeypatch, code):
    seen = []

    async def target(request):
        seen.append(request.headers.get("Authorization"))
        return web.Response(text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')

    app = web.Application()
    app.router.add_route("*", "/v1/chat/completions", target)
    async with TestServer(app) as other:

        async def redirect(request):
            assert request.headers["Authorization"] == "Bearer file-key"
            return web.Response(
                status=code, headers={"Location": str(other.make_url("/v1/chat/completions"))}
            )

        first = web.Application()
        first.router.add_post("/v1/chat/completions", redirect)
        async with TestServer(first) as origin:
            initial = llm.LLMConfig(
                provider="openai", model="test", api_key="file-key", base_url=str(origin.make_url("/"))
            )
            async with studio_gateway(tmp_path, monkeypatch, initial) as (gw, post, path):
                assert not (await (await post({}, "/test")).json())["ok"]
                assert not seen
                patch = {"base_url": str(other.make_url("/"))}
                assert (await (await post(patch, "/test")).json())["ok"]
                assert seen == [None] and gw.llm_config.api_key == "file-key"
                assert not (await (await post(patch)).json())["has_api_key"]
                assert "file-key" not in path.read_text()
                assert not gw.front.llm.headers


async def test_env_secret_not_saved_and_not_retargeted(tmp_path, monkeypatch):
    monkeypatch.setenv(llm.ENV_API_KEY, "environment-only")
    initial = llm.LLMConfig(
        provider="openai", model="start", base_url="https://example.org", api_key="file-only"
    )
    async with studio_gateway(tmp_path, monkeypatch, initial) as (gw, post, path):
        result = await (await post({"model": "next", "max_tokens": 512})).json()
        assert result["managed_fields"] == ["api_key", "base_url"]
        assert gw.front.llm.headers == {"Authorization": "Bearer environment-only"}
        for route in ("", "/test"):
            response = await post({"base_url": "https://other.example"}, route)
            assert response.status == 409
        assert (await post({"provider": "local"})).status == 200
        assert "environment-only" not in path.read_text() and llm.load_file().api_key == "file-only"


async def test_concurrent_updates_and_session_exclusion(tmp_path, monkeypatch):
    import asyncio

    async with studio_gateway(tmp_path, monkeypatch) as (gw, post, path):
        started, release = asyncio.Event(), asyncio.Event()

        async def wait_stop():
            started.set()
            await release.wait()

        gw.front.llm.stop = wait_stop

        def save(model):
            return post({"provider": "openai", "base_url": "https://example.org", "model": model})

        one = asyncio.create_task(save("one"))
        await asyncio.wait_for(started.wait(), 2)
        try:
            two = asyncio.create_task(save("two"))
            await asyncio.sleep(0.01)
            assert not two.done() and not path.exists()
            with pytest.raises(Problem, match="session_in_use"):
                await gw.front.handle(None)
        finally:
            release.set()
        results = [await r.json() for r in await asyncio.gather(one, two)]
        assert [(r["version"], r["model"], r["active_model"]) for r in results] == [
            (1, "one", "one"),
            (2, "two", "two"),
        ]
        assert gw.front.llm.cfg == gw.llm_config == llm.load_file()
        assert (await post({"version": 1, "model": "old"})).status == 409


@pytest.mark.parametrize("failure", ["stop", "write"])
async def test_failed_reload_does_not_publish(tmp_path, monkeypatch, failure):
    async with studio_gateway(tmp_path, monkeypatch, llm.LLMConfig()) as (gw, post, path):
        before = path.read_bytes()
        original = gw.front.llm
        with monkeypatch.context() as patch:
            if failure == "stop":
                patch.setattr(original, "stop", AsyncMock(side_effect=RuntimeError()))
            else:
                patch.setattr(llm, "save_config", Mock(side_effect=OSError()))
            assert (await post({"model": "unsaved"})).status == 503
        assert gw.front.llm is original and gw.config_version == 0
        assert path.read_bytes() == before and gw.llm_config == llm.load_file()


@pytest.mark.parametrize(
    "bad",
    [
        '{"error":"redacted"}',
        '{"choices":{}}',
        '{"choices":[{"delta":{"content":42}}]}',
        '{"choices":[]}',
        '{"choices":[{}]}',
        '{"choices":[{"delta":{}},42]}',
        "x" * 65537,
    ],
)
async def test_reject_sse_error_after_partial(bad):
    async def content():
        for line in (
            ":beat",
            'data: {"choices":',
            'data: [{"delta":{"content":"part"}}]}',
            "",
            "data: " + bad,
            "",
            "data: [DONE]",
            "",
        ):
            yield (line + "\r\n").encode()

    @asynccontextmanager
    async def post(*a, **kw):
        yield SimpleNamespace(status=200, content=content())

    engine = llm.RemoteLLM(llm.LLMConfig(base_url="https://example.org", timeout_s=120))
    assert engine.timeout.sock_read == 120
    parts = brain.stream_answer(SimpleNamespace(post=post), engine, "hello")
    assert await anext(parts) == "part"
    with pytest.raises(brain.up.EngineError):
        await anext(parts)


async def test_remote_disconnect_not_retried():
    attempts = []

    @asynccontextmanager
    async def post(*a, **kw):
        attempts.append(a)
        raise aiohttp.ServerDisconnectedError()
        yield

    engine = llm.RemoteLLM(llm.LLMConfig(base_url="https://example.org"))
    with pytest.raises(aiohttp.ServerDisconnectedError):
        await anext(brain.stream_answer(SimpleNamespace(post=post), engine, "hello"))
    assert len(attempts) == 1


def test_launcher_env_only_for_gateway(monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    from aisounds import launch

    for key in (llm.ENV_PROVIDER, llm.ENV_API_KEY, llm.ENV_MODEL, llm.ENV_BASE_URL):
        monkeypatch.setenv(key, "fixture")
    monkeypatch.setattr(launch, "LOGS", tmp_path)
    proc = MagicMock()
    monkeypatch.setattr(launch.subprocess, "Popen", proc)
    launch.detached(2, 17860)
    env = proc.call_args.kwargs["env"]
    assert all(
        env[key] == "fixture"
        for key in (llm.ENV_PROVIDER, llm.ENV_API_KEY, llm.ENV_MODEL, llm.ENV_BASE_URL)
    )
    assert "-P" in proc.call_args.args[0]
