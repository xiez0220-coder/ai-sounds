"""Run python -m tools.queued_cancel_check with the installed speech environment.

Starts a private phase 1 gateway and its real TTS engine. No playback, microphone
or user-facing server connection. Inspect checks/queued-cancel-*/result.json
under the private root. Compare the queue snapshots before and after the ACK,
then run tools.gateway_check for the broader gateway regression.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import datetime
from time import perf_counter

import aiohttp
import psutil

from aisounds.client import headers
from aisounds.engines import verify_port_owner
from aisounds.paths import CHECKS, HOST, PORT, RATE, VOICE, save_json, verify_roots
from aisounds.server import state_path
from aisounds.sound import metrics, pcm_from_wav
from aisounds.upstream import recv
from tools.audit_dual import compare
from tools.corpus import corpus
from tools.harness import Harness

FRAGMENTS = 500
ACK_TIMEOUT = 8  # A watchdog, not a playback-latency target.
OBSERVE = 0.20


class Evidence:
    def __init__(self, tag):
        self.start = perf_counter()
        self.result = {
            "run": tag,
            "passed": False,
            "timeline_ms": {},
            "assertions": {},
            "snapshots": {},
            "cancel_timeout_ms": ACK_TIMEOUT * 1000,
            "quiet_window_ms": round(OBSERVE * 1000),
            "queued_pcm_bytes": 0,
            "fragments_sent": 0,
            "flushes_sent": 0,
            "end_sent": False,
        }

    def mark(self, name):
        self.result["timeline_ms"][name] = round((perf_counter() - self.start) * 1000, 3)

    def require(self, name, condition):
        self.result["assertions"][name] = bool(condition)
        if not condition:
            raise AssertionError(name)

    async def snapshot(self, h, name, active, waiting, *, wait=False):
        # In particular, sample immediately after the acknowledgement. Polling
        # for a later convenient state could hide premature release of the holder.
        status = await h.wait(timeout=5, active=active, waiting=waiting) if wait else await h.health()
        self.mark(name)
        self.result["snapshots"][name] = {
            k: status[k] for k in ("active", "waiting", "loaded", "instance_starts")
        }
        self.require(
            name,
            status["active"] == active
            and status["waiting"] == waiting
            and status["loaded"] is True
            and status["instance_starts"] == 1
            and h.children() == [self.engine.pid]
            and self.engine.is_running(),
        )

    async def quiet(self, ws, name, *, queued=False):
        try:
            message = await recv(ws, OBSERVE)
        except TimeoutError:
            self.mark(name)
            self.require(name, not ws.closed)
        else:
            if queued and isinstance(message, bytes):
                self.result["queued_pcm_bytes"] += len(message)
            self.require(name, False)


def isolated(tag):
    # Never start or stop a gateway on the configured port or replace an
    # existing state marker. Harness also verifies the child before shutdown.
    for _ in range(8):
        h = Harness(tag, phase=1)
        if h.port not in (PORT, 17860) and not state_path(h.port).exists():
            return h
    raise RuntimeError("no_unused_test_port")


def stream(h, client):
    return h.http.ws_connect(
        h.url + "/v1/stream",
        headers=headers(client),
        compress=0,
        timeout=aiohttp.ClientWSTimeout(ws_close=2),
    )


def matches(msg, kind, ident):
    return isinstance(msg, dict) and msg.get("type") == kind and msg.get("request_id") == ident


async def ready(ws, evidence, label):
    message = await recv(ws, 5)
    evidence.require(
        label,
        matches(message, "ready", None)
        and message.get("sample_rate") == RATE
        and message.get("channels") == 1
        and message.get("format") == "pcm-s16le",
    )


async def start(ws):
    ident = secrets.token_hex(16)
    await ws.send_json({"type": "start", "request_id": ident, "voice_id": VOICE})
    return ident


async def receive_until(ws, ident, until, timeout=30):
    """Only the holder and the fresh request may have in-flight audio."""
    pcm = bytearray()
    async with asyncio.timeout(timeout):
        while True:
            message = await recv(ws, timeout)
            if isinstance(message, bytes):
                pcm.extend(message)
                if len(pcm) > RATE * 2 * 30:
                    raise ValueError("unexpected_audio_length")
                if until == "first_pcm":
                    return pcm
            elif until != "first_pcm" and matches(message, until, ident):
                return pcm
            elif message.get("request_id") != ident or message.get("type") not in ("speaking", "queued"):
                raise AssertionError("unexpected_control")


async def reference(h, phrase, evidence):
    # A clean HTTP synthesis gives an independent signal reference for the
    # later WS reuse. The waveform and request identifiers stay in RAM.
    ident = secrets.token_hex(16)
    async with h.http.post(
        h.url + "/v1/speak",
        headers=headers("codex"),
        json={"text": phrase, "voice_id": VOICE, "request_id": ident},
        allow_redirects=False,
    ) as response:
        evidence.require(
            "reference_owner", response.status == 200 and response.headers.get("X-Request-ID") == ident
        )
        pcm = pcm_from_wav(await response.read())
    evidence.require("reference_signal", metrics(pcm)["signal_ok"])
    children = h.children()
    evidence.require("one_real_engine", len(children) == 1)
    evidence.engine = psutil.Process(children[0])
    await evidence.snapshot(h, "baseline_idle", 0, 0)
    return pcm


async def cancel_waiter(h, ws, evidence):
    result = evidence.result
    await ready(ws, evidence, "waiter_ready")
    ident = await start(ws)
    await evidence.snapshot(h, "both_admitted", 1, 1, wait=True)
    evidence.mark("burst_start")
    # Exercise a legal maximum-size request fragmented one character at a
    # time. An end is queued too. A blocked put at 64 prevents reading cancel.
    for _ in range(FRAGMENTS):
        await ws.send_json({"type": "text", "text": "测"})
        result["fragments_sent"] += 1
        await ws.send_json({"type": "flush"})
        result["flushes_sent"] += 1
    await ws.send_json({"type": "end"})
    result["end_sent"] = True
    evidence.mark("burst_sent")
    evidence.require("over_64", result["fragments_sent"] == result["flushes_sent"] == FRAGMENTS > 64)
    await evidence.snapshot(h, "still_waiting", 1, 1)

    result["assertions"]["first_reply_is_own_cancelled"] = False
    before = perf_counter()
    evidence.mark("waiter_cancel_sent")
    async with asyncio.timeout(ACK_TIMEOUT):
        await ws.send_json({"type": "cancel"})
        message = await recv(ws, ACK_TIMEOUT)
    if isinstance(message, bytes):
        result["queued_pcm_bytes"] += len(message)
    evidence.require("first_reply_is_own_cancelled", matches(message, "cancelled", ident))
    result["cancel_ack_ms"] = round((perf_counter() - before) * 1000, 3)
    evidence.mark("waiter_ack_received")
    await evidence.snapshot(h, "holder_still_active", 1, 0)
    await evidence.quiet(ws, "waiter_quiet_before_release", queued=True)
    return ident


async def verify(h, evidence):
    bank = corpus()
    phrase, prompt = bank["N01"][0], bank["R06"][0]
    baseline = await reference(h, phrase, evidence)
    async with stream(h, "codex") as holder:
        await ready(holder, evidence, "holder_ready")
        first = await start(holder)
        evidence.require("holder_started", matches(await recv(holder), "started", first))
        # Flush real speech, but deliberately leave the first stream open.
        await holder.send_json({"type": "text", "text": prompt[:3]})
        await holder.send_json({"type": "flush", "text": prompt[3:]})
        chunk = await receive_until(holder, first, "first_pcm")
        evidence.result["holder_first_pcm_bytes"] = len(chunk)
        evidence.require("holder_pcm_received", len(chunk) > 0)
        evidence.mark("holder_first_pcm")
        await evidence.snapshot(h, "holder_owns_slot", 1, 0)

        async with stream(h, "dsh") as waiter:
            cancelled = await cancel_waiter(h, waiter, evidence)
            evidence.mark("holder_cancel_sent")
            timeline = evidence.result["timeline_ms"]
            evidence.require(
                "ack_before_release", timeline["waiter_ack_received"] < timeline["holder_cancel_sent"]
            )
            async with asyncio.timeout(ACK_TIMEOUT):
                await holder.send_json({"type": "cancel"})
                tail = await receive_until(holder, first, "cancelled", ACK_TIMEOUT)
            evidence.result["holder_drain_pcm_bytes"] = len(tail)
            evidence.mark("holder_cancelled")
            await evidence.snapshot(h, "holder_released", 0, 0)
            await evidence.quiet(waiter, "waiter_quiet_after_release", queued=True)

            # No reconnect. The very next packet must carry the fresh ID.
            fresh = await start(waiter)
            evidence.require("distinct_requests", len({first, cancelled, fresh}) == 3)
            started = await recv(waiter)
            if isinstance(started, bytes):
                evidence.result["queued_pcm_bytes"] += len(started)
            evidence.require("no_queued_pcm", evidence.result["queued_pcm_bytes"] == 0)
            evidence.require("same_ws_started", matches(started, "started", fresh))
            evidence.mark("reuse_started")
            await waiter.send_json({"type": "end", "text": phrase})
            pcm = await receive_until(waiter, fresh, "done")
            evidence.mark("reuse_done")
            evidence.require("reuse_signal", len(pcm) > 9600 and metrics(pcm)["signal_ok"])
            signal = compare(pcm, baseline)
            evidence.result["reuse"] = {"bytes": len(pcm), "same_bytes": pcm == baseline, "signal": signal}
            evidence.require("reuse_matches_reference", signal is not None and signal["nearly_identical"])
            await evidence.quiet(waiter, "reuse_no_late_packet")
            await evidence.quiet(holder, "holder_no_late_packet")
    await evidence.snapshot(h, "both_connections_closed", 0, 0)


async def run(tag, evidence):
    h = isolated(tag)
    launcher = server = None
    try:
        async with h:
            launcher = h.proc
            server = psutil.Process(h.server_pid)
            evidence.require("isolated_gateway", h.owns(server.pid) and h.url == f"http://{HOST}:{h.port}")
            verify_port_owner(server.pid, [h.port])
            evidence.mark("gateway_ready")
            async with asyncio.timeout(240):
                await verify(h, evidence)
    finally:
        # Harness closes the owned job even when an assertion or timeout fires.
        # Observe only its processes, never terminate anything found by name.
        engine = getattr(evidence, "engine", None)
        cleanup = {
            "launcher_stopped": launcher is not None and launcher.poll() is not None,
            "gateway_stopped": server is not None and not server.is_running(),
            "engine_stopped": engine is not None and not engine.is_running(),
            "state_removed": not state_path(h.port).exists(),
        }
        evidence.result["cleanup"] = cleanup
        evidence.mark("harness_closed")
    evidence.require("clean_shutdown", all(cleanup.values()))


async def main():
    verify_roots(create=False)
    tag = datetime.now().strftime("queued-cancel-%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    folder = CHECKS / tag
    folder.mkdir()
    print(tag, flush=True)
    evidence = Evidence(tag)
    result = evidence.result
    try:
        await run(tag, evidence)
        result["passed"] = True
    except Exception as exc:  # noqa: BLE001 - never print request details, keys or exception messages
        result["error_type"] = type(exc).__name__
    finally:
        evidence.mark("finished")
        save_json(folder / "result.json", result)
    print(
        json.dumps(
            {
                "passed": result["passed"],
                "cancel_ack_ms": result.get("cancel_ack_ms"),
                "queued_pcm_bytes": result["queued_pcm_bytes"],
                "failed_assertions": [name for name, ok in result["assertions"].items() if not ok],
                "error_type": result.get("error_type"),
            }
        )
    )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    except (OSError, ValueError, KeyboardInterrupt) as error:
        print(json.dumps({"passed": False, "error_type": type(error).__name__}))
        code = 1
    raise SystemExit(code)
