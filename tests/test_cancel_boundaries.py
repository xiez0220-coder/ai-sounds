"""Offline cancellation boundaries. No network, sound device, credentials or files.

python -B -m pytest -p no:cacheprovider tests/test_cancel_boundaries.py
"""

import asyncio
import io
import json
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest

from aisounds import client, gateway


class Socket:
    def __init__(self, messages, wait_done=False):
        self.messages = messages
        self.wait_done = wait_done
        self.done = asyncio.Event()
        self.closed = False
        self.events = []

    async def prepare(self, request):
        pass

    async def __aiter__(self):
        for item in self.messages:
            if item["type"] == "cancel":
                await asyncio.sleep(0)  # allow an active writer to run
            yield SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(item))
        if self.wait_done:
            await self.done.wait()

    async def send_json(self, event):
        self.events.append(event)
        if event["type"] in {"done", "cancelled", "error"}:
            self.done.set()

    async def close(self):
        self.closed = True


async def stream(monkeypatch, messages, *, native=None):
    leases = []
    ws = Socket(messages, wait_done=native is not None)

    @asynccontextmanager
    async def lease(client_id, request_id):
        assert client_id == "codex"
        try:
            if native is None:
                await asyncio.Event().wait()  # no writer before the engine wakes
            yield
        finally:
            leases.append(request_id)

    monkeypatch.setattr(gateway.web, "WebSocketResponse", lambda **kw: ws)
    monkeypatch.setattr(gateway.up, "connect", AsyncMock(return_value=native))
    app = gateway.Gateway.__new__(gateway.Gateway)  # skip real access keys and server setup
    app.sockets, app.http = set(), object()
    app.broker = SimpleNamespace(
        lease=lease, check=Mock(), engine=SimpleNamespace(voices=gateway.snapshot())
    )
    app.note = Mock()
    request = MagicMock(headers={})
    request.__getitem__.return_value = "codex"
    await asyncio.wait_for(app.stream(request), timeout=2)
    assert ws.closed and not app.sockets and not app.note.called
    assert leases == [m["request_id"] for m in messages if m["type"] == "start"]
    return ws.events


def start(ident):
    return {"type": "start", "request_id": ident}


async def test_stream_cancel_during_cold_queue_and_reuse(monkeypatch):
    parts = [{"type": "text", "text": "你"}, {"type": "flush"}] * 500
    messages = [start("a"), *parts, {"type": "end"}, {"type": "cancel"}, start("b"), {"type": "cancel"}]
    events = await stream(monkeypatch, messages)
    assert [(e["type"], e["request_id"]) for e in events] == [
        ("ready", None),
        ("cancelled", "a"),
        ("cancelled", "b"),
    ]


async def test_stream_cancel_stops_stalled_native_writer(monkeypatch):
    stopped = asyncio.Event()

    async def write(frame):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def read(*args):
        await asyncio.Event().wait()

    native = SimpleNamespace(send_json=write, close=AsyncMock(), closed=False)
    monkeypatch.setattr(gateway.up, "recv", read)
    monkeypatch.setattr(gateway.up, "cancel", AsyncMock())
    parts = [{"type": "text", "text": "你"}] * 100
    events = await stream(monkeypatch, [start("s"), *parts, {"type": "cancel"}], native=native)
    assert [e["type"] for e in events] == ["ready", "started", "cancelled"]
    assert stopped.is_set()
    gateway.up.cancel.assert_awaited_once_with(native)
    native.close.assert_awaited_once()


@pytest.mark.parametrize(
    "frame,n,code",
    [
        ({"type": "instruction", "style": "natural"}, gateway.STREAM_PENDING + 1, "queue_full"),
        ({"type": "flush"}, gateway.STREAM_PENDING + 1, "queue_full"),
        ({"type": "text", "text": "文"}, 501, "text_too_long"),
    ],
)
async def test_stream_limits_terminate_once_without_waiting_for_writer(monkeypatch, frame, n, code):
    events = await stream(monkeypatch, [start("request"), *([frame] * n)])
    assert [e["type"] for e in events] == ["ready", "error"]
    assert events[-1] == {"type": "error", "error": code, "request_id": "request"}


async def test_fragmented_valid_request_preserves_order_and_end(monkeypatch):
    received = []
    ended = asyncio.Event()

    async def write(frame):
        received.append(frame)
        if frame["type"] == "end":
            ended.set()

    async def read(*args):
        await ended.wait()
        return {"type": "done"}

    native = SimpleNamespace(send_json=write, close=AsyncMock(), closed=False)
    monkeypatch.setattr(gateway.up, "recv", read)
    fragments = [{"type": "text", "text": c} for c in "你好" * 250]
    events = await stream(monkeypatch, [start("q"), *fragments, {"type": "end"}], native=native)
    assert [e["type"] for e in events] == ["ready", "started", "done"]
    assert received == [*fragments, {"type": "end", "text": ""}]
    native.close.assert_awaited_once()


class Marker:
    """Exclusive in-memory permit with an identity distinct from its filename."""

    def __init__(self):
        self.present = False
        self.serial = 0

    def open(self, mode, **kwargs):
        assert mode == "x"
        if self.present:
            raise FileExistsError
        self.present = True
        self.serial += 1
        return io.StringIO()

    def stat(self):
        if not self.present:
            raise FileNotFoundError
        return SimpleNamespace(st_dev=1, st_ino=self.serial)

    def is_file(self):
        return self.present

    def unlink(self, missing_ok=False):
        assert self.present or missing_ok
        self.present = False


@pytest.fixture
def cli(monkeypatch):
    markers = {}
    ctx = SimpleNamespace(
        stored=False,
        speak=SimpleNamespace(
            client="codex", command="speak", request_id="q", voice_id="qinghe", play=True
        ),
        cancel=SimpleNamespace(client="codex", command="cancel", request_id="q"),
        sound=Mock(),
    )

    def marker(owner, ident):
        return markers.setdefault((owner, ident), Marker())

    def store(ident, raw):
        ctx.stored = True
        return "mock.wav"

    ctx.marker = marker("codex", "q")
    monkeypatch.setattr(client, "playback_marker", marker)
    monkeypatch.setattr(client, "verify_roots", Mock())
    monkeypatch.setattr(client, "private_file", lambda *a: SimpleNamespace(exists=lambda: ctx.stored))
    monkeypatch.setattr(client, "store_wav", store)
    monkeypatch.setattr(client, "call", AsyncMock(return_value=(b"wav", bytes(480))))
    monkeypatch.setattr(client.aiohttp, "ClientSession", MagicMock())
    monkeypatch.setattr(client, "sys", SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(b"hello"))))
    sound = SimpleNamespace(PlaySound=ctx.sound, SND_FILENAME=1, SND_ASYNC=2, SND_NODEFAULT=4)
    monkeypatch.setitem(sys.modules, "winsound", sound)
    return ctx


@pytest.mark.parametrize("ticket_active", [False, True])
async def test_cancel_during_transfer_blocks_late_playback(cli, monkeypatch, ticket_active):
    actions = []

    async def rpc(http, owner, method, action, data):
        actions.append(action)
        assert owner == "codex" and data["request_id"] == "q"
        if action == "cancel":
            assert not cli.marker.is_file()
            if ticket_active:
                return {"status": "cancelled", "request_id": "q"}
            raise client.ClientFailure("unknown_request", 404)
        assert cli.marker.is_file()
        response = await client.run(cli.cancel)
        assert response["status"] == "cancelled"
        return b"late", bytes(480)

    monkeypatch.setattr(client, "call", rpc)
    assert (await client.run(cli.speak))["status"] == "cancelled"
    assert actions == ["speak", "cancel"]
    assert not cli.marker.present and not cli.stored and not cli.sound.called


async def test_cancel_during_wav_save_does_not_recreate_permit(cli, monkeypatch):
    def store(ident, raw):
        cli.marker.unlink()  # another CLI revoked permission during the write
        return "mock.wav"

    monkeypatch.setattr(client, "store_wav", store)
    assert (await client.run(cli.speak))["status"] == "cancelled"
    assert cli.marker.serial == 1 and not cli.marker.present and not cli.sound.called


async def test_cancel_live_playback_is_local_and_client_scoped(cli):
    cli.stored = True
    with client.reserve_playback("dsh", "q") as other, client.reserve_playback("codex", "q") as owner:
        response = await client.run(cli.cancel)
        assert response["scope"] == "playback" and not owner() and other()
    client.call.assert_not_awaited()
    cli.sound.assert_not_called()


async def test_revoking_permit_while_playing_stops_sound(cli):
    cli.sound.side_effect = lambda path, flags: cli.marker.unlink() if path else None
    assert (await client.run(cli.speak))["status"] == "cancelled"
    assert cli.stored and not cli.marker.present
    cli.sound.assert_called_with(None, 0)


async def test_duplicate_request_does_not_displace_existing_owner(cli):
    with client.reserve_playback("codex", "q") as owner:
        with pytest.raises(client.ClientFailure, match="duplicate_request") as error:
            await client.run(cli.speak)
        assert error.value.status == 409 and owner()
    client.call.assert_not_awaited()


async def test_cancel_without_permit_preserves_service_errors(cli):
    client.call.side_effect = client.ClientFailure("unknown_request", 404)
    with pytest.raises(client.ClientFailure, match="unknown_request"):
        await client.run(cli.cancel)


def test_old_permit_cannot_remove_reused_id(cli):
    with client.reserve_playback("codex", "q") as old:
        cli.marker.unlink()
        with cli.marker.open("x"):
            pass
        assert not old()
    assert cli.marker.present


async def test_failed_synthesis_releases_permit(cli):
    client.call.side_effect = client.ClientFailure("queue_full", 429)
    with pytest.raises(client.ClientFailure, match="queue_full"):
        await client.run(cli.speak)
    assert not cli.marker.present and not cli.sound.called


async def test_save_only_never_opens_playback(cli):
    cli.speak.play = False
    assert (await client.run(cli.speak))["status"] == "created"
    assert cli.stored and cli.marker.serial == 0 and not cli.sound.called


async def test_direct_playback_uses_the_same_cleanup_for_dsh(cli, monkeypatch):
    monkeypatch.setattr(client, "perf_counter", Mock(side_effect=[0, 1]))
    assert await client.play("mock.wav", "dsh", "q", 0.1) == "played"
    assert not client.playback_marker("dsh", "q").is_file()
    assert cli.sound.call_count == 2
    cli.sound.assert_called_with(None, 0)


async def test_upstream_stalled_write_and_read_have_one_timeout():
    from aisounds import upstream

    async def blocked(*args):
        await asyncio.Event().wait()

    for write in (True, False):
        ws = SimpleNamespace(
            send_json=AsyncMock(side_effect=blocked if write else None),
            receive=AsyncMock(side_effect=blocked),
        )
        async with asyncio.timeout(1):
            with pytest.raises(TimeoutError):
                await upstream.cancel(ws, timeout=0.015)
        ws.send_json.assert_awaited_once_with({"type": "cancel"})
        assert ws.receive.await_count == int(not write)
