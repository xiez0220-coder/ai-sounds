"""Single-peer, local-only WebRTC. The gateway never opens a device.
aiortc/Opus over loopback with short cancellable PCM frames.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from fractions import Fraction

import av
from aiortc import (
    MediaStreamTrack,
    RTCConfiguration,
    RTCPeerConnection,
    RTCRtpSender,
    RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError

from .paths import HOST, RATE

STEP = RATE // 50
FRAME = STEP * 2
MUTE = bytes(FRAME)
now = time.perf_counter


def gap_ms(longest, last_frame, timestamp):
    """Include an unfinished gap when a progress snapshot is taken mid-stall."""
    current = 0.0 if last_frame is None else timestamp - last_frame
    return round(max(longest, current, 0.0) * 1000, 1)


def precise_loop():
    """Use the high-resolution Windows performance counter for audio pacing."""
    loop = asyncio.new_event_loop()
    if time.get_clock_info("monotonic").resolution > 0.001:
        loop.time = now
        loop._clock_resolution = time.get_clock_info("perf_counter").resolution
    asyncio.set_event_loop(loop)
    return loop


class Playout(MediaStreamTrack):
    kind = "audio"

    def __init__(self, prebuffer_ms=120):
        super().__init__()
        self.prebuffer_bytes = round(prebuffer_ms * 2 * RATE / 1000)
        self.generation = 0
        self.frames = 0
        self.speech_frames = 0
        # One observation per outgoing speech frame. The reverse direction
        # (rx_while_tx) counts received packets and has a different denominator.
        self.speech_with_fresh_input = 0
        self.last_input_at = None
        self.underruns = 0
        self.delayed = 0
        self.last_frame_at = None
        self.max_tx_gap = 0.0
        self.sent_at = None
        self.last_audio_at = None
        self.pcm = bytearray()
        self.finished = asyncio.Event()
        self.finished.set()
        self.buffering = True
        self.eof = True
        self.origin = None
        self.hold = False
        self.tap = None

    def begin(self):
        self.clear()
        self.sent_at = self.last_audio_at = None
        self.eof = False
        self.finished = asyncio.Event()
        return self.generation

    def feed(self, gen, data):
        if gen != self.generation or self.eof:
            return False
        if len(data) % 2:
            raise ValueError("bad_pcm_frame")
        if len(self.pcm) + len(data) > RATE * 2 * 180:
            raise OverflowError("playout limit")
        self.pcm.extend(data)
        return True

    def finish(self, gen):
        if gen == self.generation:
            self.eof = True
            if not self.pcm:
                self.finished.set()

    def clear(self):
        self.generation += 1
        self.pcm.clear()
        self.buffering = True
        self.eof = True
        self.hold = False
        self.finished.set()

    def take(self):
        if self.hold:
            return MUTE
        remaining = len(self.pcm)
        if self.buffering:
            if remaining >= self.prebuffer_bytes or self.eof and remaining:
                self.buffering = False
            else:
                return MUTE
        if not self.eof and remaining < FRAME:
            self.underruns += 1
            self.buffering = True
            return MUTE
        if not remaining:
            return MUTE
        chunk = bytes(self.pcm[:FRAME])
        del self.pcm[:FRAME]
        self.last_audio_at = now()
        if self.sent_at is None:
            self.sent_at = self.last_audio_at
        self.speech_frames += 1
        if self.last_input_at is not None and 0 <= self.last_audio_at - self.last_input_at < 0.045:
            self.speech_with_fresh_input += 1
        if self.eof and not self.pcm:
            self.finished.set()
        return chunk.ljust(FRAME, b"\0")

    async def recv(self):
        if self.readyState != "live":
            raise MediaStreamError
        if self.origin is None:
            self.origin = now()
        target = self.origin + 0.02 * self.frames
        delay = target - now()
        if delay > 0:
            await asyncio.sleep(delay)
        elif delay < -0.08:
            self.delayed += 1
            self.origin -= delay
        frame = av.AudioFrame(format="s16", layout="mono", samples=STEP)
        pcm = self.take()
        if self.tap:
            self.tap(pcm)
        frame.planes[0].update(pcm)
        frame.sample_rate = RATE
        frame.pts = self.frames * STEP
        frame.time_base = Fraction(1, RATE)
        stamp = now()
        if self.last_frame_at is not None:
            self.max_tx_gap = max(self.max_tx_gap, stamp - self.last_frame_at)
        self.last_frame_at = stamp
        self.frames += 1
        return frame


def local_offer(sdp):
    if not isinstance(sdp, str) or len(sdp) > 18000:
        raise ValueError("invalid_sdp")
    parts = sdp.replace("\r", "").split("\n")
    if [p.split(" ")[0] for p in parts if p.startswith("m=")] != ["m=audio"]:
        raise ValueError("one_audio_track_required")
    if "a=sendrecv" not in parts or not any("opus/48000" in p.lower() for p in parts):
        raise ValueError("sendrecv_opus_required")
    # Do not send ICE probes to IPs or mDNS hostnames supplied by a client.
    return "\r\n".join(
        p
        for p in parts
        if not p.startswith(("a=candidate:", "a=end-of-candidates", "a=remote-candidates:"))
    )


def restrict_local(transceiver):
    """Apply a candidate filter on this one pinned aioice connection, not process-wide."""
    ice = transceiver.receiver.transport.transport
    conn = ice.iceGatherer._connection
    gather = conn.get_component_candidates
    if conn.stun_server or conn.turn_server:
        raise RuntimeError("external ICE is disabled")

    async def local_candidates(component, addresses, timeout=5):
        return await gather(component=component, addresses=[HOST], timeout=timeout)

    conn.get_component_candidates = local_candidates


class BrowserPeer:
    def __init__(self, on_input):
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.out = Playout()
        self.on_input = on_input
        self.task = None
        self.received = 0
        self.end = asyncio.Event()
        self.connected = asyncio.Event()
        self.error = None
        self.started = None
        self.last_rx = None
        self.max_rx_gap = 0.0
        self.rx_while_tx = 0
        self.closed = False

    async def handle_input(self, track):
        converter = av.AudioResampler(format="s16", layout="mono", rate=16000, frame_size=320)
        try:
            while True:
                f = await track.recv()
                for frame in converter.resample(f):
                    t = now()
                    previous = self.last_rx if self.last_rx is not None else self.started
                    if previous is not None:
                        self.max_rx_gap = max(self.max_rx_gap, t - previous)
                    self.last_rx = t
                    self.out.last_input_at = t
                    self.received += 1
                    if self.out.last_audio_at and t - self.out.last_audio_at < 0.045:
                        self.rx_while_tx += 1
                    self.on_input(bytes(frame.planes[0])[: frame.samples * 2])
        except (asyncio.CancelledError, MediaStreamError):
            pass
        except Exception as e:  # noqa: BLE001 - report the type and close the peer on any media error
            self.error = type(e).__name__
        finally:
            self.end.set()

    async def answer(self, sdp):
        if self.pc.signalingState != "stable" or self.task:
            raise ValueError("duplicate_offer")

        @self.pc.on("track")
        def track_added(track):
            if self.task or track.kind != "audio":
                return
            self.task = asyncio.create_task(self.handle_input(track))

        @self.pc.on("connectionstatechange")
        def state():
            if self.pc.connectionState == "connected":
                self.started = now()
                self.connected.set()
            if self.pc.connectionState in ("closed", "failed"):
                self.end.set()

        await self.pc.setRemoteDescription(RTCSessionDescription(sdp=local_offer(sdp), type="offer"))
        self.pc.addTrack(self.out)
        tx = self.pc.getTransceivers()
        if len(tx) != 1:
            raise ValueError("one_audio_track_required")
        restrict_local(tx[0])
        tx[0].setCodecPreferences(
            [c for c in RTCRtpSender.getCapabilities("audio").codecs if c.mimeType.lower() == "audio/opus"]
        )
        await self.pc.setLocalDescription(await self.pc.createAnswer())
        result = self.pc.localDescription.sdp
        candidates = [s for s in result.splitlines() if s.startswith("a=candidate:")]
        if not candidates or any(s.split()[4] != HOST for s in candidates):
            raise RuntimeError("nonlocal_candidate")
        return result

    async def stats(self):
        report = await self.pc.getStats()
        incoming = next((s for s in report.values() if s.type == "inbound-rtp"), None)
        remotes = self.pc.getTransceivers()[0].receiver.transport.transport.getRemoteCandidates()
        stamp = now()
        return {
            "received_frames": self.received,
            "send_frames": self.out.frames,
            "speech_frames": self.out.speech_frames,
            "speech_with_fresh_input": self.out.speech_with_fresh_input,
            "rx_while_tx": self.rx_while_tx,
            "max_rx_gap_ms": gap_ms(self.max_rx_gap, self.last_rx or self.started, stamp),
            "max_tx_gap_ms": gap_ms(self.out.max_tx_gap, self.out.last_frame_at or self.started, stamp),
            "underruns": self.out.underruns,
            "sender_stalls": self.out.delayed,
            "error": self.error,
            "inbound_packets": getattr(incoming, "packetsReceived", None),
            "lost": getattr(incoming, "packetsLost", None),
            "local_only": bool(remotes and all(c.ip == HOST for c in remotes)),
        }

    async def close(self):
        if self.closed:
            return
        self.closed = True
        self.out.clear()
        self.out.stop()
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        await self.pc.close()
