"""Real local gateway lifecycle for isolated client and browser checks."""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import suppress
from time import perf_counter

import aiohttp
import psutil

from aisounds.client import headers
from aisounds.engines import free_ports, spawn, terminate
from aisounds.paths import HOST, LOGS, PRIVATE, REPO, RUNTIME
from aisounds.server import state, stop_server


async def wait_for(test, timeout=8, spacing=0.08):
    start = perf_counter()
    while perf_counter() - start < timeout:
        result = await test()
        if result:
            return result
        await asyncio.sleep(spacing)
    raise TimeoutError("condition not met")


class Harness:
    def __init__(self, label, phase=1, idle=150, *, probe=False):
        self.probe = probe
        self.port = free_ports(1)[0]
        self.url = f"http://{HOST}:{self.port}"
        self.label = label
        self.phase = phase
        self.idle = idle
        self.proc = None
        self.server_pid = None
        self.log = LOGS / (label + "-gateway.log")
        self.env = {
            "AI_SOUNDS_PORT": str(self.port),
            "AI_SOUNDS_RUNTIME": str(RUNTIME),
            "AI_SOUNDS_PRIVATE": str(PRIVATE),
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "TEMP": str(RUNTIME / "cache"),
            "TMP": str(RUNTIME / "cache"),
        }

    async def __aenter__(self):
        self.http = aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=300))
        try:
            await self.start()
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, *args):
        try:
            await self.stop()
        finally:
            await self.http.close()

    async def start(self):
        self.proc = spawn(
            [
                sys.executable,
                "-m",
                "tools.lab_service" if self.probe else "aisounds.server",
                "serve",
                "--phase",
                self.phase,
                "--port",
                self.port,
                "--idle-seconds",
                self.idle,
            ],
            self.log,
            env=self.env,
            cwd=REPO,
        )

        async def ready():
            if self.proc.poll() is not None:
                raise RuntimeError("gateway start failed")
            s = state(self.port)
            if s and self.owns(s["pid"]):
                self.server_pid = s["pid"]
                return True
            return False

        await wait_for(ready, 20)
        assert (await self.health())["phase"] == self.phase

    async def stop(self):
        if self.proc:
            try:
                info = state(self.port)
                if info and self.owns(info["pid"]):
                    await asyncio.to_thread(stop_server, self.port)
                    if self.proc.poll() is None:
                        await asyncio.to_thread(self.proc.wait, 10)
            finally:
                await terminate(self.proc)
                self.proc = None

    def owns(self, pid):
        # Windows venv launchers start a second, managed Python process.
        if not self.proc or self.proc.poll() is not None:
            return False
        if self.proc.pid == pid:
            return True
        with suppress(psutil.Error):
            return any(p.pid == pid for p in psutil.Process(self.proc.pid).children(recursive=True))
        return False

    def children(self, name="breeze-server.exe"):
        if not self.proc or self.proc.poll() is not None:
            return []
        with suppress(psutil.Error):
            return [p.pid for p in psutil.Process(self.server_pid).children() if p.name().lower() == name]
        return []

    def pid(self):
        children = self.children()
        return children[0] if children else None

    async def health(self):
        async with self.http.get(self.url + "/v1/health", headers=headers("codex")) as r:
            assert r.status == 200
            return await r.json()

    async def wait(self, timeout=12, **criteria):
        async def matches():
            status = await self.health()
            if all(status[k] == v for k, v in criteria.items()):
                return status

        return await wait_for(matches, timeout)

    async def cli(self, *args, stdin=b"", client="codex", ok=True):
        import json
        import subprocess

        p = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "aisounds",
            "--client",
            client,
            *args,
            "--json",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={**os.environ, **self.env},
            cwd=REPO,
        )
        try:
            output, err = await asyncio.wait_for(p.communicate(stdin), 270)
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()
        if ok and p.returncode:
            raise RuntimeError(f"client failure {p.returncode} {output[:110]} {err[-130:]}")
        return json.loads(output)
