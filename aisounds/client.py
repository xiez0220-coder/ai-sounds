"""Authenticated local CLI. UTF-8 plaintext comes from stdin, never an argument."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sys
import tempfile
import wave
from contextlib import contextmanager, nullcontext
from pathlib import Path
from time import perf_counter

import aiohttp

from .paths import CONFIG, OUTPUT, RATE, URL, VOICE, private_file, verify_roots
from .security import Problem, check_id, key_for
from .sound import pcm_from_wav
from .text import plain_text
from .voices import DEFAULT_STYLE, STYLES, style_spec


class ClientFailure(Exception):
    def __init__(self, code, status=0):
        self.code = code
        self.status = status
        super().__init__(code)


def headers(client):
    return {"Authorization": "Bearer " + key_for(client)}


async def call(http, client, method, prefix, data=None, *, url=URL):
    kwargs = {} if data is None else {"json": data}
    async with http.request(
        method, url + "/v1/" + prefix, headers=headers(client), allow_redirects=False, **kwargs
    ) as r:
        if r.status == 204:
            return {"status": "skipped"}
        if r.status != 200:
            try:
                code = (await r.json())["error"]
            except (aiohttp.ClientError, ValueError, KeyError, TypeError):
                code = "server_error"
            raise ClientFailure(code, r.status)
        if prefix == "speak":
            if r.content_type != "audio/wav" or r.headers.get("X-Request-ID") != data["request_id"]:
                raise ClientFailure("response_mismatch")
            raw = await r.read()
            try:
                pcm = pcm_from_wav(raw)
            except (ValueError, EOFError, wave.Error):
                raise ClientFailure("bad_wave") from None
            return raw, pcm
        return await r.json()


async def speak(
    http,
    client,
    text,
    *,
    voice_id=VOICE,
    style=DEFAULT_STYLE,
    request_id=None,
    fmt="wav",
    url=URL,
):
    ident = check_id(request_id or secrets.token_hex(16))
    spec = style_spec(style)
    data = {
        "request_id": ident,
        "text": text,
        "voice_id": voice_id,
        "format": fmt,
        "style": spec.id,
    }
    return await call(http, client, "POST", "speak", data, url=url)


def playback_marker(client, ident):
    return CONFIG / ("play-" + client + "-" + check_id(ident) + ".json")


@contextmanager
def reserve_playback(client, ident):
    """Keep one revocable permit through synthesis, WAV transfer and playback."""
    marker = playback_marker(client, ident)
    try:
        with marker.open("x", encoding="utf8") as fh:
            json.dump({"pid": os.getpid()}, fh)
            owner = marker.stat()
    except FileExistsError:
        raise ClientFailure("duplicate_request", 409) from None

    def permitted():
        # Never use a new reservation that happens to reuse a cancelled ID.
        try:
            return os.path.samestat(owner, marker.stat())
        except FileNotFoundError:
            return False

    try:
        yield permitted
    finally:
        if permitted():
            marker.unlink(missing_ok=True)


async def play(path, client, ident, duration, *, permit=None):
    # DSH can also call this directly for a previously saved WAV.
    with nullcontext(permit) if permit else reserve_playback(client, ident) as permitted:
        import winsound

        if not permitted():
            return "cancelled"
        try:
            winsound.PlaySound(
                str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            )
            start = perf_counter()
            while perf_counter() - start < duration + 0.15:
                if not permitted():
                    return "cancelled"
                await asyncio.sleep(0.04)
            return "played"
        finally:
            winsound.PlaySound(None, 0)


def store_wav(ident, raw):
    target = private_file(OUTPUT, ident, ".wav")
    if target.exists():
        raise ClientFailure("output_exists")
    with tempfile.NamedTemporaryFile(dir=OUTPUT, prefix="wave-", suffix=".part", delete=False) as fh:
        tmp = Path(fh.name)
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        if os.name == "nt":
            tmp.rename(target)
        else:
            os.link(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


async def run(args):
    verify_roots()
    client = args.client
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=310)) as http:
        if args.command in ("doctor", "voices"):
            return await call(http, client, "GET", "health" if args.command == "doctor" else "voices")
        if args.command == "cancel":
            ident = check_id(args.request_id)
            marker = playback_marker(client, ident)
            if not marker.is_file():
                return await call(http, client, "POST", "cancel", {"request_id": ident})
            marker.unlink(missing_ok=True)
            if not private_file(OUTPUT, ident, ".wav").exists():
                # Revoke local playback immediately, then cancel synthesis if
                # it still owns a ticket. It may already be sending the WAV.
                try:
                    return await call(http, client, "POST", "cancel", {"request_id": ident})
                except ClientFailure as exc:
                    if exc.status != 404 or exc.code != "unknown_request":
                        raise
            return {"status": "cancelled", "scope": "playback", "request_id": ident}
        ident = check_id(args.request_id or secrets.token_hex(16))
        source = sys.stdin.buffer.read(64001)
        if len(source) > 64000:
            raise ClientFailure("input_too_long")
        try:
            text = source.decode("utf-8-sig")
            filtered = plain_text(text)
        except UnicodeError:
            raise ClientFailure("utf8_required") from None
        except ValueError as e:
            raise ClientFailure(str(e)) from None
        if not filtered:
            return {"status": "skipped", "reason": "empty_or_code", "request_id": ident}
        if private_file(OUTPUT, ident, ".wav").exists():
            raise ClientFailure("output_exists")
        spec = style_spec(getattr(args, "style", DEFAULT_STYLE))
        data = {
            "request_id": ident,
            "text": filtered,
            "voice_id": args.voice_id,
            "format": "wav",
            "style": spec.id,
        }
        t = perf_counter()
        with reserve_playback(client, ident) if args.play else nullcontext() as permit:
            result = await call(http, client, "POST", "speak", data)
            if permit and not permit():
                return {"status": "cancelled", "request_id": ident}
            if isinstance(result, dict):
                return {**result, "request_id": ident}
            raw, pcm = result
            duration = len(pcm) / (RATE * 2)
            path = store_wav(ident, raw)
            elapsed = round((perf_counter() - t) * 1000, 2)
            status = await play(path, client, ident, duration, permit=permit) if args.play else "created"
        return {
            "status": status,
            "client": client,
            "request_id": ident,
            "wav": str(path),
            "rate": RATE,
            "channels": 1,
            "seconds": round(duration, 4),
            "elapsed_ms": elapsed,
            "sha256": hashlib.sha256(raw).hexdigest(),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", default="codex", choices=["codex", "dsh"])
    parser.add_argument("--json", action="store_true")
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ["doctor", "voices", "speak", "cancel"]:
        p = subs.add_parser(name)
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if name == "speak":
            p.add_argument("--stdin", action="store_true", required=True, help="Read UTF-8 plaintext only")
            p.add_argument("--voice-id", default=VOICE)
            p.add_argument("--style", default=DEFAULT_STYLE, choices=list(STYLES))
            p.add_argument("--request-id")
            p.add_argument(
                "--play", action="store_true", help="Explicitly play using the default Windows device"
            )
        if name == "cancel":
            p.add_argument("request_id")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        result = asyncio.run(run(args))
        code = 0
    except (ClientFailure, Problem) as e:
        result = {"error": e.code, "status": e.status}
        code = 2
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        result = {"error": "local_service_unavailable", "hint": "请检查网关、私有目录和客户端密钥。"}
        code = 3
    except KeyboardInterrupt:
        result = {"error": "cancelled"}
        code = 130
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return code
