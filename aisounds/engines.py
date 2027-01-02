"""Manage only the children started here. All endpoints are local and ephemeral."""

from __future__ import annotations

import asyncio
import os
import secrets
import socket
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import aiohttp
import psutil

from .paths import (
    BREEZE,
    CONFIG,
    HOST,
    LLAMA,
    LLM_MODEL,
    LOGS,
    PRIVATE,
    TTS_MODEL,
    VOICES,
    save_bytes,
)
from .security import Problem
from .voices import snapshot


def free_ports(n):
    sockets = []
    try:
        for _ in range(n):
            s = socket.socket()
            sockets.append(s)
            s.bind((HOST, 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def spawn(args, log, env=None, cwd=None):
    child_env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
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
        }
    }
    child_env.update({"GGML_VK_VISIBLE_DEVICES": "0", "NO_PROXY": "*"})
    child_env.update(env or {})
    with Path(log).open("ab") as fh:
        proc = subprocess.Popen(
            [str(a) for a in args],
            cwd=cwd or Path(args[0]).parent,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if os.name == "nt":
        try:
            import win32api
            import win32con
            import win32job

            job = win32job.CreateJobObject(None, "Local\\AI-Sounds-" + secrets.token_hex(16))
            info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
            handle = win32api.OpenProcess(
                win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, proc.pid
            )
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
            proc.job = job
        except Exception:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
            raise
    return proc


async def terminate(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            with suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(asyncio.to_thread(proc.wait, 5), 6)
            except (TimeoutError, subprocess.TimeoutExpired):
                if proc.poll() is None:
                    proc.kill()
                await asyncio.to_thread(proc.wait, 5)
    finally:
        if hasattr(proc, "job"):
            proc.job.Close()
            del proc.job


def verify_port_owner(pid, ports):
    endpoints = psutil.Process(pid).net_connections(kind="tcp")
    listeners = {(c.laddr.ip, c.laddr.port) for c in endpoints if c.status == psutil.CONN_LISTEN}
    if any((HOST, p) not in listeners for p in ports):
        raise RuntimeError("Local backend is not listening on the expected private ports")
    if any(addr != HOST for addr, p in listeners):
        raise RuntimeError("Backend must stay on the local loopback interface")


@dataclass
class Engine:
    kind: str = "tts"
    log_tag: str = "service"
    idle_seconds: float = 180
    slots: int = 1
    context_size: int = 4096

    def __post_init__(self):
        if self.kind not in ("tts", "llm"):
            raise ValueError("engine kind")
        self.proc = None
        self.ready = False
        self.releasing = False
        self.ports = []
        self.mutex = asyncio.Lock()
        self.voices = ()
        self.starts = 0
        self.last_use = 0
        self.start_seconds = None
        self.key = None
        self.busy = 0
        self.log = LOGS / f"{self.log_tag}-{self.kind}.log"

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None and self.ready

    @property
    def state_name(self):
        if self.releasing:
            return "releasing"
        if self.running:
            return "ready"
        if self.pid:
            return "starting"
        return "unloaded"

    @property
    def pid(self):
        return self.proc.pid if self.proc and self.proc.poll() is None else None

    @property
    def http(self):
        return f"http://{HOST}:{self.ports[0]}"

    @property
    def ws(self):
        return f"ws://{HOST}:{self.ports[1]}"

    @property
    def headers(self):
        return {"Authorization": "Bearer " + self.key} if self.kind == "llm" and self.key else {}

    def args(self):
        if self.kind == "tts":
            import tempfile

            self.stage = tempfile.TemporaryDirectory(dir=PRIVATE / "tmp", prefix="session-")
            try:
                self.voices = snapshot(Path(self.stage.name), VOICES, PRIVATE / "licenses")
                if not self.voices:
                    raise Problem(503, "voice_integrity_failed")
            except BaseException:
                self.stage.cleanup()
                del self.stage
                raise
            return [
                BREEZE / "breeze-server.exe",
                TTS_MODEL,
                "--host",
                HOST,
                "--port",
                self.ports[0],
                "--ws-port",
                self.ports[1],
                "--parallel",
                self.slots,
                "--voices-dir",
                self.stage.name,
                "--chunk-first",
                1,
                "--chunk-max",
                10,
                "--split-chars",
                220,
            ]
        keyfile = CONFIG / f"llm-{os.getpid()}-{self.ports[0]}.key"
        self.key = secrets.token_urlsafe(32)
        save_bytes(keyfile, (self.key + "\n").encode())
        self.keyfile = keyfile
        return [
            LLAMA / "llama-server.exe",
            "--host",
            HOST,
            "--port",
            self.ports[0],
            "-m",
            LLM_MODEL,
            "--alias",
            "local",
            "--offline",
            "--no-webui",
            "--no-slots",
            "--api-key-file",
            keyfile,
            "--device",
            "Vulkan0",
            "-ngl",
            "auto",
            "--threads",
            6,
            "--parallel",
            1,
            "--ctx-size",
            self.context_size,
            "--cache-ram",
            128,
            "--reasoning",
            "off",
        ]

    async def start(self, http, timeout=120):
        async with self.mutex:
            if self.running:
                self.last_use = time.monotonic()
                return
            await self._stop()
            self.ports = free_ports(2 if self.kind == "tts" else 1)
            t0 = time.monotonic()
            try:
                # Do not clean the stage underneath a cancelled worker thread.
                prepare = asyncio.create_task(asyncio.to_thread(self.args))
                try:
                    args = await asyncio.shield(prepare)
                except asyncio.CancelledError:
                    with suppress(Exception):
                        await prepare
                    raise
                self.proc = spawn(args, self.log, cwd=self.stage.name if self.kind == "tts" else None)
                self.starts += 1
                while time.monotonic() - t0 < timeout:
                    if self.proc.poll() is not None:
                        raise RuntimeError(
                            f"{self.kind} exited during start ({self.proc.returncode}), see {self.log.name}"
                        )
                    try:
                        async with http.get(
                            self.http + "/health",
                            headers=self.headers,
                            allow_redirects=False,
                            timeout=aiohttp.ClientTimeout(total=1.5),
                        ) as r:
                            if r.status == 200:
                                status = await r.json(content_type=None)
                                if status.get("status") == "ok":
                                    if self.kind == "tts" and (
                                        status.get("sample_rate") != 24000
                                        or status.get("ws_port") != self.ports[1]
                                    ):
                                        raise RuntimeError("Incompatible Breeze engine")
                                    await asyncio.to_thread(verify_port_owner, self.pid, self.ports)
                                    self.ready = True
                                    self.last_use = time.monotonic()
                                    self.start_seconds = round(self.last_use - t0, 3)
                                    return
                    except (TimeoutError, aiohttp.ClientError, ConnectionError):
                        pass
                    await asyncio.sleep(0.08)
                raise TimeoutError(f"{self.kind} failed to become ready")
            except BaseException:
                await self._stop()
                raise

    async def _stop(self):
        self.ready = False
        self.releasing = True
        try:
            await terminate(self.proc)
        finally:
            self.proc = None
            self.releasing = False
            self.key = None
            try:
                if hasattr(self, "stage"):
                    self.stage.cleanup()
                    del self.stage
            finally:
                if hasattr(self, "keyfile"):
                    self.keyfile.unlink(missing_ok=True)
                    del self.keyfile

    async def stop(self):
        async with self.mutex:
            await self._stop()

    async def idle(self):
        if not self.running or self.busy or self.idle_seconds <= 0:
            return False
        if time.monotonic() - self.last_use < self.idle_seconds:
            return False
        async with self.mutex:
            if self.running and not self.busy and time.monotonic() - self.last_use >= self.idle_seconds:
                await self._stop()
                return True
        return False
