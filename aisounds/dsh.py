"""Real isolated DSH plugin host, no changes to the user's desktop profile.
python -m aisounds.dsh prepare
python -m aisounds.dsh speak --stdin [--play]
Writes a private wave via the host-local registry. The gateway must be running.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys

from .client import play, store_wav
from .paths import PORT, PRIVATE, REPO, RUNTIME, save_bytes, save_json, verify_roots
from .sound import wav
from .text import plain_text

ROOT = RUNTIME / "engines/dsh-0.4"
NODE = ROOT / "node_modules/node-win-x64/bin/node.exe"
CLI = ROOT / "node_modules/@deepseek-ai/dsh/lib/bin.js"
HOME = PRIVATE / "dsh-04-isolated"
PATCH = ROOT / "speech.yml"
VERSION = "0.4.0-rc.2"


def environment(port=PORT):
    allow = (
        "SystemRoot",
        "COMSPEC",
        "PATHEXT",
        "Path",
        "USERPROFILE",
        "WINDIR",
        "TEMP",
        "TMP",
        "APPDATA",
        "LOCALAPPDATA",
        "ProgramData",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "USERNAME",
    )
    env = {key: os.environ[key] for key in allow if key in os.environ}
    env.update(
        DSH_HOME=str(HOME),
        DSH_TELEMETRY_MODE="DISABLED",
        AI_SOUNDS_PRIVATE=str(PRIVATE),
        AI_SOUNDS_PORT=str(port),
        HTTP_PROXY="http://127.0.0.1:1",
        HTTPS_PROXY="http://127.0.0.1:1",
        NO_PROXY="localhost,127.0.0.1",
        NODE_USE_ENV_PROXY="1",
        TEMP=str(RUNTIME / "cache"),
        TMP=str(RUNTIME / "cache"),
    )
    return env


def prepare():
    verify_roots()
    HOME.mkdir(exist_ok=True)
    work = HOME / "work"
    work.mkdir(exist_ok=True)

    def run(*args):
        p = subprocess.run(
            [NODE, CLI, *args],
            cwd=work,
            env=environment(),
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=40,
        )
        if p.returncode:
            raise RuntimeError("DSH runtime not available")
        return p.stdout.decode("utf-8-sig").strip()

    if run("--version") != VERSION:
        raise RuntimeError("Unexpected DSH version")
    default = run("--profile", "headless", "--dump-default-config")
    ids = re.findall("^- id: ([a-z0-9-]+)$", default, re.MULTILINE)
    if "headless-runner" not in ids or "timer" not in ids:
        raise RuntimeError("Unsupported profile")
    # Load only the DSH registry and consumer. No accounts, models, shell or network tools.
    patch = [{"id": k, "disabled": True} for k in ids if k != "timer"]
    for module in ("provider.mjs", "consumer.mjs", "probe.mjs"):
        save_bytes(ROOT / module, (REPO / "integrations/dsh" / module).read_bytes())
    patch.append(
        {
            "insert": [
                {
                    "id": "speech-registry",
                    "name": "./node_modules/@deepseek-ai/dsh-text-to-speech/lib/index.js",
                    "config": {"defaultProvider": "ai-sounds", "voice": "qinghe"},
                },
                {"id": "local-speech", "name": "./provider.mjs", "inject": ["textToSpeech"]},
                {"id": "local-consumer", "name": "./consumer.mjs", "inject": ["textToSpeech"]},
            ]
        }
    )
    save_json(PATCH, patch)
    resolved = run("--profile", "headless", "--patch", str(PATCH), "--dump-config")
    if "local-consumer" not in resolved:
        raise RuntimeError("DSH cannot locate speech consumer")
    return {"version": VERSION, "provider": "ai-sounds", "isolated": True}


async def render(text, port=PORT, abort=False):
    text = plain_text(text)
    if not text:
        return {"status": "skipped"}, None
    payload = json.dumps({"text": text, "stopAfterFirst": abort}, ensure_ascii=False).encode()
    p = await asyncio.create_subprocess_exec(
        str(NODE),
        str(CLI),
        "--profile",
        "headless",
        "--patch",
        str(PATCH),
        env=environment(port),
        cwd=HOME / "work",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        out, _err = await asyncio.wait_for(p.communicate(payload), 280)
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()
    if p.returncode or not out.strip():
        raise RuntimeError("DSH failed to read via local speech. Check the gateway and isolated profile.")
    data = json.loads(out.decode("utf8"))
    if data["id"] != "ai-sounds" or data["location"] != "host-local" or data["sampleRate"] != 24000:
        raise RuntimeError("Unexpected provider")
    raw = data.pop("pcm")
    if data["stopped"]:
        if not abort or data["late"]:
            raise RuntimeError("unexpected cancellation")
        return data, None
    pcm = base64.b64decode(raw, validate=True)
    if not pcm or len(pcm) % 2 or hashlib.sha256(pcm).hexdigest() != data["sha256"]:
        raise RuntimeError("Audio integrity mismatch")
    return data, pcm


async def consume(args):
    if args.command == "prepare":
        return prepare()
    inp = sys.stdin.buffer.read(64001)
    if len(inp) > 64000:
        raise ValueError("oversize_input")
    data, pcm = await render(inp.decode("utf-8-sig"))
    if pcm is None:
        return data
    ident = "dsh-" + secrets.token_hex(12)
    path = store_wav(ident, wav(pcm))
    data.update(request_id=ident, status="created", wav=str(path), seconds=len(pcm) / 48000)
    if args.play:
        data["status"] = await play(path, "dsh", ident, len(pcm) / 48000)
    return data


def main():
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="command", required=True)
    subs.add_parser("prepare")
    say = subs.add_parser("speak")
    say.add_argument("--stdin", action="store_true", required=True)
    say.add_argument("--play", action="store_true")
    try:
        result = asyncio.run(consume(p.parse_args()))
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, RuntimeError, TimeoutError):
        print(json.dumps({"error": "local_dsh_unavailable"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
