"""Loopback authentication. Long-lived client keys stay in the private ACL tree."""

from __future__ import annotations

import hmac
import re
import secrets
from time import monotonic

from .paths import CONFIG, VOICE

CLIENTS = ("codex", "dsh", "studio")
ID_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
TOKEN_RE = re.compile(r"[a-zA-Z0-9_-]{32,96}")


class Problem(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


def key_for(client, create=False):
    if client not in CLIENTS:
        raise ValueError("unknown client")
    path = CONFIG / f"{client}.key"
    if path.is_symlink() or path.resolve().parent != CONFIG.resolve():
        raise ValueError("key not local")
    if create and not path.exists():
        try:
            with path.open("x", encoding="ascii") as dst:
                dst.write(secrets.token_urlsafe(36))
        except FileExistsError:
            pass
    key = path.read_text("ascii").strip()
    if not TOKEN_RE.fullmatch(key):
        raise ValueError("Invalid client key, stopped")
    return key


def check_id(value):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise Problem(422, "invalid_request_id")
    return value


def voice_id(value, allowed=None):
    permitted = {VOICE} if allowed is None else set(allowed)
    if not isinstance(value, str) or value not in permitted:
        raise Problem(403, "voice_denied")
    return value


def exact(data, allowed):
    if not isinstance(data, dict) or data.keys() - set(allowed):
        raise Problem(400, "invalid_fields")


class Access:
    def __init__(self):
        self.keys = {client: key_for(client, create=True) for client in CLIENTS}
        if len(set(self.keys.values())) != len(self.keys):
            raise RuntimeError("Duplicate client credentials")
        self.links = {}
        self.sessions = {}
        self.owners = {}

    def clean(self):
        for group in (self.links, self.sessions):
            for k, expires in list(group.items()):
                if expires < monotonic():
                    del group[k]
            while len(group) > 16:
                del group[next(iter(group))]
        for key in self.owners.keys() - self.sessions.keys():
            del self.owners[key]

    def invite(self):
        self.clean()
        code = secrets.token_urlsafe(32)
        self.links[code] = monotonic() + 90
        return code

    def exchange(self, code):
        self.clean()
        if not isinstance(code, str) or self.links.pop(code, None) is None:
            raise Problem(401, "invalid_invite")
        key = secrets.token_urlsafe(32)
        self.sessions[key] = monotonic() + 8 * 3600
        self.owners[key] = "web-" + secrets.token_hex(12)
        self.clean()
        return key

    def client(self, request):
        auths = request.headers.getall("Authorization", [])
        if len(auths) > 1:
            raise Problem(401, "unauthorized")
        auth = auths[0] if auths else ""
        if not auth and request.headers.get("Upgrade", "").lower() == "websocket":
            protocols = [s.strip() for s in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
            if len(protocols) == 2 and protocols[0] == "aisounds-v1" and protocols[1].startswith("bearer."):
                auth = "Bearer " + protocols[1][7:]
        if not auth.startswith("Bearer ") or not TOKEN_RE.fullmatch(auth[7:]):
            raise Problem(401, "unauthorized")
        key = auth[7:]
        self.clean()
        for name, stored in self.keys.items():
            if hmac.compare_digest(key, stored):
                return name
        if key in self.sessions:
            return self.owners[key]
        raise Problem(401, "unauthorized")
