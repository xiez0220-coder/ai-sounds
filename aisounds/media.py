"""Local LiveKit audio transport. No device access in the assistant process."""

from __future__ import annotations

import asyncio
from contextlib import suppress

from livekit import rtc

from .paths import RATE

FRAME_MS = 20
IN_RATE = 16000


class MediaPeer:
    def __init__(self, identity="assistant", output_rate=RATE, receive_rate=IN_RATE):
        self.room = rtc.Room()
        self.identity = identity
        self.other = "listener" if identity == "assistant" else "assistant"
        self.output_rate = output_rate
        self.receive_rate = receive_rate
        self.input = None
        self.source = rtc.AudioSource(output_rate, 1, queue_size_ms=60)
        self.receiving = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.sent_frames = 0
        self.received_frames = 0
        self.input_restarts = 0
        self.task = None
        self.error = None

    async def open(self, server, on_audio):
        @self.room.on("track_subscribed")
        def start(track, publication, participant):
            if track.kind != rtc.TrackKind.KIND_AUDIO or participant.identity != self.other:
                return
            if self.task:
                self.input_restarts += 1
                self.task.cancel()
            self.task = asyncio.create_task(self._listen(track, on_audio))

        @self.room.on("disconnected")
        def end(*_):
            self.disconnected.set()

        @self.room.on("participant_disconnected")
        def left(participant):
            if participant.identity == self.other:
                self.disconnected.set()

        options = rtc.RoomOptions(rtc_config=rtc.RtcConfiguration(ice_servers=[]), connect_timeout=8)
        await self.room.connect(server.url, server.ticket(self.identity), options=options)
        self.track = rtc.LocalAudioTrack.create_audio_track(self.identity, self.source)
        publish = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE, dtx=False, red=True)
        await self.room.local_participant.publish_track(self.track, publish)

    async def _listen(self, track, callback):
        stream = rtc.AudioStream(
            track, sample_rate=self.receive_rate, num_channels=1, frame_size_ms=FRAME_MS, capacity=30
        )
        try:
            self.receiving.set()
            async for event in stream:
                self.received_frames += 1
                callback(bytes(event.frame.data))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - propagate the failure to the diagnostic task
            self.error = exc
            self.disconnected.set()
        finally:
            await stream.aclose()

    async def push(self, pcm):
        samples = self.output_rate * FRAME_MS // 1000
        if len(pcm) != samples * 2:
            raise ValueError("expected a complete audio frame")
        await self.source.capture_frame(rtc.AudioFrame(pcm, self.output_rate, 1, samples))
        self.sent_frames += 1

    def flush(self):
        self.source.clear_queue()

    async def close(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        try:
            await self.room.disconnect()
        finally:
            await self.source.aclose()
