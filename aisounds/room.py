"""A short-lived, single-room LiveKit instance on IPv4 loopback only."""

from __future__ import annotations

import asyncio
import json
import secrets
import socket
import time
from datetime import timedelta

import psutil

from .engines import free_ports, spawn, terminate
from .paths import HOST, LOGS, RUNTIME

SERVER = RUNTIME / "engines/livekit-1.14.1/livekit-server.exe"
CLIENT = RUNTIME / "engines/livekit-client/livekit-client.umd.js"


class RoomServer:
    def __init__(self, log_tag="service"):
        self.log = LOGS / (log_tag + "-room.log")
        self.proc = None
        self.key = self.secret = None
        self.room_id = None
        self.listeners = []

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    @property
    def url(self):
        return f"ws://{HOST}:{self.signal_port}"

    def ticket(self, identity):
        from livekit import api

        if not self.running or identity not in ("listener", "assistant"):
            raise RuntimeError("room_unavailable")
        grants = api.VideoGrants(
            room_join=True,
            room=self.room_id,
            can_publish=True,
            can_subscribe=True,
            can_publish_data=False,
            can_publish_sources=["microphone"],
        )
        return (
            api.AccessToken(self.key, self.secret)
            .with_identity(identity)
            .with_grants(grants)
            .with_ttl(timedelta(minutes=2))
            .to_jwt()
        )

    async def start(self):
        if self.running:
            return
        await self.stop()
        self.signal_port = free_ports(1)[0]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((HOST, 0))
            self.audio_port = s.getsockname()[1]
        self.key = "AS" + secrets.token_hex(10)
        self.secret = secrets.token_urlsafe(42)
        self.room_id = "room-" + secrets.token_hex(12)
        conf = {
            "port": self.signal_port,
            "bind_addresses": [HOST],
            "rtc": {
                "tcp_port": 0,
                "udp_port": self.audio_port,
                "node_ip": HOST,
                "use_external_ip": False,
                "enable_loopback_candidate": True,
                "ips": {"includes": ["127.0.0.1/32"]},
                "stun_servers": [f"{HOST}:{self.audio_port}"],
                "allow_tcp_fallback": False,
            },
            "turn": {"enabled": False},
            "room": {"auto_create": True, "max_participants": 2, "empty_timeout": 12},
            "keys": {self.key: self.secret},
            "logging": {"level": "warn"},
        }
        # A temporary environment entry prevents keys appearing in command history.
        try:
            self.proc = spawn([SERVER], self.log, {"LIVEKIT_CONFIG": json.dumps(conf)})
            t = time.monotonic()
            while time.monotonic() - t < 10:
                await asyncio.sleep(0.12)
                if not self.running:
                    raise RuntimeError(f"LiveKit failed, see {self.log.name}")
                endpoints = await asyncio.to_thread(
                    psutil.Process(self.proc.pid).net_connections, kind="inet"
                )
                listeners = [
                    ("udp" if c.type == socket.SOCK_DGRAM else "tcp", c.laddr.ip, c.laddr.port)
                    for c in endpoints
                    if c.status == psutil.CONN_LISTEN or c.type == socket.SOCK_DGRAM
                ]
                self.listeners = sorted(set(listeners))
                if any(ip != HOST for _, ip, _ in listeners):
                    raise RuntimeError("Refusing non-local media listener " + str(self.listeners))
                if ("tcp", HOST, self.signal_port) in listeners and (
                    "udp",
                    HOST,
                    self.audio_port,
                ) in listeners:
                    return
            raise TimeoutError("missing required LiveKit listeners " + str(self.listeners))
        except BaseException:
            await self.stop()
            raise

    async def stop(self):
        await terminate(self.proc)
        self.proc = None
        self.key = self.secret = self.room_id = None
