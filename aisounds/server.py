"""Run: python -m aisounds.server serve --phase 1|2
Status and stop use a private state file, never a management URL.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import signal
import socket
import time

import psutil
from aiohttp import web

from .gateway import Gateway
from .paths import CONFIG, HOST, PORT, load_json, save_json, verify_roots


def state_path(port):
    return CONFIG / f"gateway-{port}.json"


def state(port):
    try:
        info = load_json(state_path(port))
        if not isinstance(info, dict) or info.get("port") != port or info.get("phase") not in (1, 2):
            return None
        if type(info.get("pid")) is not int or info["pid"] <= 0:
            return None
        key = info.get("instance")
        if not isinstance(key, str) or len(key) != 28 or not key.isascii() or not key.isalnum():
            return None
        proc = psutil.Process(info["pid"])
        if abs(proc.create_time() - info["created"]) < 0.01 and proc.is_running():
            return info
    except (OSError, psutil.Error, ValueError, TypeError, KeyError, OverflowError):
        pass
    return None


async def serve(phase, port, idle):
    if port < 1024 or port > 65535 or idle < 0.5 or idle > 3600:
        raise ValueError("invalid port or idle interval")
    if state(port):
        raise RuntimeError("AI Sounds is already running")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind((HOST, port))
    listener.setblocking(False)
    instance = secrets.token_hex(14)
    flag = CONFIG / (instance + ".stop")
    gateway = Gateway(port, phase, idle, "gateway-" + instance[:8])
    runner = web.AppRunner(gateway.app(), access_log=None, handler_cancellation=True, shutdown_timeout=6)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_stop(*args):
        loop.call_soon_threadsafe(stop.set)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, request_stop)
    marker = state_path(port)
    try:
        await runner.setup()
        await web.SockSite(runner, listener).start()
        save_json(
            marker,
            {
                "port": port,
                "pid": os.getpid(),
                "created": psutil.Process().create_time(),
                "phase": phase,
                "instance": instance,
                "idle": idle,
            },
        )
        print(f"AI Sounds P{phase} ready at {gateway.origin}", flush=True)
        while not stop.is_set() and not flag.exists():
            try:
                await asyncio.wait_for(stop.wait(), 0.25)
            except TimeoutError:
                pass
    finally:
        try:
            await runner.cleanup()
        finally:
            if marker.exists() and load_json(marker).get("instance") == instance:
                marker.unlink()
            flag.unlink(missing_ok=True)
            listener.close()


def stop_server(port):
    info = state(port)
    if not info:
        return
    if len(info["instance"]) != 28 or not info["instance"].isalnum():
        raise RuntimeError("bad instance id")
    (CONFIG / (info["instance"] + ".stop")).touch()
    for _ in range(100):
        if state(port) != info:
            return
        time.sleep(0.15)
    raise TimeoutError("Shutdown has not completed")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["serve", "status", "stop"])
    p.add_argument("--phase", type=int, choices=[1, 2], default=1)
    p.add_argument("--idle-seconds", type=float, default=180)
    p.add_argument("--port", type=int, default=PORT)
    a = p.parse_args()
    verify_roots()
    if a.command == "serve":
        if a.phase == 2:
            from .rtc import precise_loop

            with asyncio.Runner(loop_factory=precise_loop) as runner:
                runner.run(serve(a.phase, a.port, a.idle_seconds))
        else:
            asyncio.run(serve(a.phase, a.port, a.idle_seconds))
    elif a.command == "stop":
        stop_server(a.port)
    else:
        info = state(a.port) or {}
        print(json.dumps({"running": bool(info), "phase": info.get("phase"), "port": a.port}))


if __name__ == "__main__":
    main()
