"""Local desktop launch. python -m aisounds.launch --phase 2
Use --phase 1 for an independent fallback or --stop to stop our gateway.
Only an expiring, one-use fragment is delivered to the browser.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import webbrowser
from time import perf_counter

import aiohttp

from .client import headers
from .engines import terminate, verify_port_owner
from .paths import HOST, LOGS, PORT, REPO, RUNTIME, verify_roots
from .server import state, stop_server


def detached(phase, port):
    args = [
        sys.executable,
        "-B",
        "-P",
        "-m",
        "aisounds.server",
        "serve",
        "--phase",
        str(phase),
        "--port",
        str(port),
    ]
    # This user-started desktop gateway is intentionally independent of the launcher.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    allowed = {
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "WINDIR",
        "SYSTEMROOT",
        "COMSPEC",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "HOMEDRIVE",
        "HOMEPATH",
        "PATH",
        "PATHEXT",
        "COMMONPROGRAMFILES",
        "PUBLIC",
        "USERNAME",
        "OS",
        "AI_SOUNDS_RUNTIME",
        "AI_SOUNDS_PRIVATE",
        "AI_SOUNDS_LLM_PROVIDER",
        "AI_SOUNDS_LLM_BASE_URL",
        "AI_SOUNDS_LLM_MODEL",
        "AI_SOUNDS_LLM_API_KEY",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(
        PYTHONPATH=str(REPO),
        PYTHONUTF8="1",
        NO_PROXY="*",
        PYTHONDONTWRITEBYTECODE="1",
        TEMP=str(RUNTIME / "cache"),
        TMP=str(RUNTIME / "cache"),
    )
    with (LOGS / "desktop.log").open("ab") as log:
        return subprocess.Popen(
            args,
            cwd=REPO,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            close_fds=True,
            creationflags=flags,
            start_new_session=os.name != "nt",
        )


async def gateway_present(port):
    """Never send a credential to an unverified listener."""
    info = state(port)
    if not info:
        try:
            async with asyncio.timeout(3):
                _, writer = await asyncio.open_connection(HOST, port)
        except ConnectionRefusedError:
            return False
        writer.close()
        await writer.wait_closed()
        info = state(port)
        if not info:
            raise RuntimeError("unverified_gateway")
    await asyncio.to_thread(verify_port_owner, info["pid"], [port])
    return True


async def ensure(phase, port, *, reuse=False):
    verify_roots()
    if not 1024 <= port <= 65535 or phase not in (1, 2):
        raise ValueError("invalid launch options")
    present = reuse and await gateway_present(port)
    info = state(port)
    if present and not info:
        raise RuntimeError("gateway_state_changed")
    if info and not reuse and info["phase"] != phase:
        await asyncio.to_thread(stop_server, port)
        info = None
    proc = detached(phase, port) if not info else None
    deadline = perf_counter() + 22
    try:
        while not info and perf_counter() < deadline:
            info = state(port)
            if not info and proc and proc.poll() is not None:
                # A simultaneous double-click can win the port moments before
                # its state file is published. Give that instance a short grace.
                deadline = min(deadline, perf_counter() + 2)
            if not info:
                await asyncio.sleep(0.09)
        if not info:
            info = state(port)
    finally:
        # Never terminate a pre-existing service or an unrelated process by PID.
        # The Windows venv redirector and the Python interpreter have different
        # PIDs. A ready gateway may be a child of our Popen, even on success.
        if proc is not None and not info:
            await terminate(proc)
    if reuse and info:
        phase = info["phase"]
    if not info or info["phase"] != phase:
        raise RuntimeError("无法启动服务，请查看私有目录下的 logs/desktop.log。")
    await asyncio.to_thread(verify_port_owner, info["pid"], [port])
    url = f"http://{HOST}:{port}"
    async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=8)) as http:
        async with http.get(url + "/v1/health", headers=headers("studio"), allow_redirects=False) as r:
            health = await r.json() if r.status == 200 else {}
            if (
                not isinstance(health, dict)
                or health.get("phase") != phase
                or (reuse and health.get("status") != "ok")
            ):
                raise RuntimeError("本机服务状态检查失败。")
        if reuse:
            return url, None, info
        async with http.post(url + "/v1/invite", headers=headers("studio"), allow_redirects=False) as r:
            if r.status != 200:
                raise RuntimeError("本机连接码不可用。")
            code = (await r.json())["code"]
    return url, code, info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", type=int, choices=[1, 2], default=2)
    parser.add_argument(
        "--reuse", action="store_true", help="Reuse either phase for speech, without issuing an invitation"
    )
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--print-code", action="store_true", help="Print a one-use code in this terminal only"
    )
    args = parser.parse_args()
    if args.stop:
        stop_server(args.port)
        print("AI Sounds 已停止。")
        return 0
    url, code, info = asyncio.run(ensure(args.phase, args.port, reuse=args.reuse))
    if args.reuse:
        print(json.dumps({"ready": True, "phase": info["phase"], "url": url}))
    elif args.print_code:
        print("本机地址", url)
        print("连接码仅限本人使用，90 秒内有效", code)
    elif args.no_browser:
        print(json.dumps({"ready": True, "phase": info["phase"], "url": url}))
    elif not webbrowser.open(url + "/#" + code, new=2, autoraise=True):
        print("没有可用浏览器，请在浏览器打开", url)
        print("连接码仅限本人使用，90 秒内有效", code)
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError, TimeoutError, aiohttp.ClientError) as error:
        print("AI Sounds 启动或停止失败。请查看 docs/10-run.md。", type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None
