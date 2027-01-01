"""Repository, runtime and per-user private data have separate roots."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get("AI_SOUNDS_RUNTIME", r"D:\AI-Sounds-Runtime")).resolve()
PRIVATE = Path(os.environ.get("AI_SOUNDS_PRIVATE", r"D:\AI-Sounds-Private")).resolve()
VOICES = PRIVATE / "voices"
CONFIG = PRIVATE / "config"
LOGS = PRIVATE / "logs"
OUTPUT = PRIVATE / "outputs"
CHECKS = PRIVATE / "checks"
MODELS = RUNTIME / "models"
BREEZE = RUNTIME / "engines" / "breeze-0.1.7" / "breeze-tts-2-v0.1.7-windows-x64-vulkan"
TTS_MODEL = MODELS / "breeze-tts-2-q6_k.gguf"
LLM_MODEL = MODELS / "qwen2.5-1.5b-instruct-q4_k_m.gguf"
LLAMA = RUNTIME / "engines" / "llama-b13865"
SENSE = MODELS / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"
ZIPFORMER = MODELS / "sherpa-onnx-streaming-zipformer-zh-int8-2025-06-30"
SILERO = MODELS / "silero_vad.onnx"
HOST = "127.0.0.1"
PORT = int(os.environ.get("AI_SOUNDS_PORT", "17860"))
URL = f"http://{HOST}:{PORT}"
VOICE = "qinghe"
RATE = 24000


def verify_roots(*, create=True):
    roots = [REPO, PRIVATE, RUNTIME]
    for a in roots:
        if not a.is_dir():
            raise RuntimeError(f"缺少目录 {a}，请先执行 tools/setup.ps1")
        for b in roots:
            if a is not b and a.is_relative_to(b):
                raise RuntimeError("项目、运行目录、私有目录需要分开存放")
    for p in (CONFIG, LOGS, VOICES, OUTPUT, CHECKS, PRIVATE / "licenses", PRIVATE / "tmp"):
        if not p.resolve().is_relative_to(PRIVATE):
            raise RuntimeError(f"私有目录指向了外部路径 {p}")
        if create:
            p.mkdir(exist_ok=True)
        elif not p.is_dir():
            raise FileNotFoundError(p)


def save_bytes(path: Path, content: bytes):
    """Write atomically so interrupted work never looks complete."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="._", suffix=".part", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            tmp.replace(path)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


def save_json(path: Path, obj):
    save_bytes(path, (json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf8"))


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def private_file(parent: Path, name: str, ext: str):
    import re

    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
        raise ValueError("invalid identifier")
    path = (parent / (name + ext)).resolve()
    if path.parent != parent.resolve() or not path.is_relative_to(PRIVATE):
        raise ValueError("path outside store")
    return path
