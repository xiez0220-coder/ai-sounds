"""Configurable OpenAI-compatible LLM backend with safe local fallback."""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic, perf_counter
from urllib.parse import urlsplit

import aiohttp

from . import brain
from . import upstream as up
from .engines import Engine
from .paths import CONFIG, LLM_MODEL, load_json, save_json
from .security import Problem

PROVIDERS = ("local", "openai")
LOCAL_MODEL_NAME = "Qwen2.5 1.5B"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_SYSTEM_PROMPT = 1200
MAX_MODEL_LEN = 200
MAX_API_KEY_LEN = 512

ENV_PROVIDER = "AI_SOUNDS_LLM_PROVIDER"
ENV_BASE_URL = "AI_SOUNDS_LLM_BASE_URL"
ENV_MODEL = "AI_SOUNDS_LLM_MODEL"
ENV_API_KEY = "AI_SOUNDS_LLM_API_KEY"

_KNOWN_ENGINE_ERRORS = frozenset({"llm_request_failed", "llm_stream_ended", "llm_incomplete_answer"})


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "local"
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    system_prompt: str = ""
    temperature: float = 0.2
    max_tokens: int = 160
    timeout_s: int = 45


def config_path(config_dir: Path | None = None) -> Path:
    root = CONFIG if config_dir is None else Path(config_dir)
    return root / "llm.json"


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def validate_base_url(value: str, *, required: bool) -> str:
    if not isinstance(value, str):
        raise Problem(422, "invalid_base_url")
    if not value:
        if required:
            raise Problem(422, "invalid_base_url")
        return ""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise Problem(422, "invalid_base_url")
    if "?" in value or "#" in value:
        raise Problem(422, "invalid_base_url")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise Problem(422, "invalid_base_url") from None
    if (
        not host
        or port == 0
        or parts.scheme not in ("http", "https")
        or any(c in parts.netloc for c in "@%\\")
        or ("[" in parts.netloc and not parts.netloc.startswith("["))
        or parts.netloc.endswith(":")
        or (parts.scheme == "http" and host not in LOCAL_HOSTS)
    ):
        raise Problem(422, "invalid_base_url")
    if "[" in parts.netloc and parts.netloc.partition("]")[2] not in ("", f":{port}"):
        raise Problem(422, "invalid_base_url")
    return value.rstrip("/")


def origin(url):
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def normalize_completions_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def is_local_url(base_url: str) -> bool:
    if not base_url:
        return True
    parts = urlsplit(base_url)
    return (parts.hostname or "").lower() in LOCAL_HOSTS


def mask_api_key(api_key: str) -> str:
    if not api_key:
        return ""
    if len(api_key) >= 8:
        return f"{api_key[:3]}...{api_key[-4:]}"
    return "***"


def validate_config(data: dict, existing: LLMConfig | None = None) -> LLMConfig:
    if not isinstance(data, dict):
        raise Problem(400, "invalid_config")
    base = existing or LLMConfig()

    provider = data.get("provider", base.provider)
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise Problem(422, "invalid_provider")

    raw_url = data.get("base_url", base.base_url)
    base_url = validate_base_url(raw_url, required=(provider == "openai"))

    raw_model = data.get("model", base.model)
    if not isinstance(raw_model, str):
        raise Problem(422, "invalid_model")
    model = raw_model.strip()
    if _has_control_chars(model) or len(model) > MAX_MODEL_LEN:
        raise Problem(422, "invalid_model")
    if provider == "openai" and not model:
        raise Problem(422, "invalid_model")

    if "api_key" not in data or data["api_key"] is None:
        api_key = base.api_key if origin(base_url) == origin(base.base_url) else ""
    else:
        raw_key = data["api_key"]
        if not isinstance(raw_key, str) or _has_control_chars(raw_key) or len(raw_key) > MAX_API_KEY_LEN:
            raise Problem(422, "invalid_api_key")
        api_key = raw_key

    raw_prompt = data.get("system_prompt", base.system_prompt)
    if not isinstance(raw_prompt, str) or "\x00" in raw_prompt or len(raw_prompt) > MAX_SYSTEM_PROMPT:
        raise Problem(422, "invalid_system_prompt")
    system_prompt = raw_prompt.strip()

    raw_temp = data.get("temperature", base.temperature)
    if isinstance(raw_temp, bool) or not isinstance(raw_temp, (int, float)):
        raise Problem(422, "invalid_temperature")
    temperature = float(raw_temp)
    if not math.isfinite(temperature) or not (0.0 <= temperature <= 1.5):
        raise Problem(422, "invalid_temperature")

    raw_tokens = data.get("max_tokens", base.max_tokens)
    if type(raw_tokens) is not int or not (32 <= raw_tokens <= 1024):
        raise Problem(422, "invalid_max_tokens")

    raw_timeout = data.get("timeout_s", base.timeout_s)
    if type(raw_timeout) is not int or not (5 <= raw_timeout <= 120):
        raise Problem(422, "invalid_timeout")

    return LLMConfig(
        provider=provider,
        base_url=base_url,
        model=model,
        api_key=api_key,
        system_prompt=system_prompt,
        temperature=temperature,
        max_tokens=raw_tokens,
        timeout_s=raw_timeout,
    )


def load_file(path: Path | None = None) -> LLMConfig:
    target = config_path() if path is None else Path(path)
    raw: dict = {}
    try:
        if target.exists() and not target.is_symlink():
            loaded = load_json(target)
            if isinstance(loaded, dict):
                raw = dict(loaded)
    except (OSError, ValueError, TypeError):
        raw = {}

    try:
        return validate_config(raw)
    except (Problem, ValueError, TypeError):
        return LLMConfig()


def environment():
    names = {"provider": ENV_PROVIDER, "base_url": ENV_BASE_URL, "model": ENV_MODEL, "api_key": ENV_API_KEY}
    return {
        field: os.environ[key]
        for field, key in names.items()
        if os.environ.get(key) or (key == ENV_API_KEY and key in os.environ)
    }


def load_config(path: Path | None = None) -> LLMConfig:
    try:
        return validate_config(environment(), load_file(path))
    except Problem:
        return LLMConfig()


def managed_fields():
    fields = set(environment())
    # Bind a process-only secret to the configured endpoint for the life of the gateway.
    if "api_key" in fields:
        fields.add("base_url")
    if "base_url" in fields:
        fields.add("api_key")
    return fields


def candidate(data):
    """Compute both layers without ever serializing the effective credentials."""
    stored = load_file()
    env = environment()
    active = validate_config(env, stored)
    locked = managed_fields()
    for field in locked:
        if (
            field in data
            and data[field] is not None
            and (field == "api_key" or data[field] != getattr(active, field))
        ):
            raise Problem(409, "environment_controlled")
    patch = {k: v for k, v in data.items() if k not in locked}
    persisted = validate_config(patch, stored)
    return persisted, validate_config(env, persisted)


def save_config(cfg: LLMConfig, path: Path | None = None) -> Path:
    target = config_path() if path is None else Path(path)
    if target.is_symlink():
        raise Problem(400, "invalid_config_path")
    save_json(target, asdict(cfg))
    return target


class RemoteLLM:
    """OpenAI-compatible LLM adapter matching the Engine('llm') duck-typed interface."""

    kind = "llm"
    running = True
    state_name = "ready"
    pid = None
    starts = 0
    needs_warmup = False
    send_seed = False
    retry_post = False

    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.busy = 0
        self.last_use = 0.0
        self.http = cfg.base_url.rstrip("/")
        self.completions_url = normalize_completions_url(cfg.base_url)
        self.model = cfg.model
        self.display_name = cfg.model
        self.is_local = is_local_url(cfg.base_url)
        self.headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
        self.system_prompt = cfg.system_prompt
        self.temperature = cfg.temperature
        self.max_tokens = cfg.max_tokens
        self.timeout = aiohttp.ClientTimeout(
            total=cfg.timeout_s, connect=min(10, cfg.timeout_s), sock_read=cfg.timeout_s
        )

    async def start(self, http):
        self.last_use = monotonic()

    async def idle(self):
        return False

    async def stop(self):
        return None


def create_llm(tag: str, idle_seconds: float, config: LLMConfig | None = None):
    cfg = load_config() if config is None else config
    if cfg.provider == "local":
        return Engine("llm", tag, idle_seconds=idle_seconds)
    return RemoteLLM(cfg)


def public_config(cfg: LLMConfig, active_llm=None) -> dict:
    if active_llm is not None:
        active_model = getattr(active_llm, "display_name", LOCAL_MODEL_NAME)
        local = bool(getattr(active_llm, "is_local", True))
    else:
        active_model = LOCAL_MODEL_NAME if cfg.provider == "local" else cfg.model
        local = True if cfg.provider == "local" else is_local_url(cfg.base_url)
    return {
        "provider": cfg.provider,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "has_api_key": bool(cfg.api_key),
        "api_key_hint": mask_api_key(cfg.api_key),
        "system_prompt": cfg.system_prompt,
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
        "timeout_s": cfg.timeout_s,
        "active_model": active_model,
        "local": local,
    }


async def test_llm(http, cfg: LLMConfig, local_engine=None) -> dict:
    if cfg.provider == "local":
        if LLM_MODEL.is_file():
            return {"ok": True, "model": LOCAL_MODEL_NAME, "local": True}
        return {"ok": False, "model": LOCAL_MODEL_NAME, "local": True, "error": "local_model_missing"}

    remote = RemoteLLM(cfg)
    t0 = perf_counter()
    try:
        chunks = []
        async for piece in brain.stream_answer(http, remote, "你好", maximum=8, warmup=True):
            chunks.append(piece)
        latency_ms = round((perf_counter() - t0) * 1000, 1)
        if not "".join(chunks).strip():
            return {"ok": False, "error": "empty_answer"}
        return {"ok": True, "latency_ms": latency_ms, "model": cfg.model}
    except up.EngineError as exc:
        code = str(exc) if str(exc) in _KNOWN_ENGINE_ERRORS else "llm_error"
        return {"ok": False, "error": code}
    except TimeoutError:
        return {"ok": False, "error": "timeout"}
    except (aiohttp.ClientError, ConnectionError, OSError):
        return {"ok": False, "error": "connection_failed"}
    except (ValueError, KeyError, TypeError):
        return {"ok": False, "error": "invalid_response"}
    except Problem as exc:
        return {"ok": False, "error": exc.code}
    except Exception:  # noqa: BLE001 - never expose remote error details, URLs or keys
        return {"ok": False, "error": "llm_test_failed"}
