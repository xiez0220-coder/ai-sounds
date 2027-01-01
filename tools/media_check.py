"""python -m tools.media_check [--seconds 5]. Two local SDK participants, no microphone.
Writes checks/transport-*.json. Then run browser integration checks.
"""

import argparse
import asyncio
import time
from datetime import datetime

import numpy as np

from aisounds.media import FRAME_MS, MediaPeer
from aisounds.paths import CHECKS, save_json
from aisounds.room import RoomServer


async def run(seconds):
    label = datetime.now().strftime("transport-%Y%m%d-%H%M%S")
    server = RoomServer(label)
    peers = [MediaPeer(), MediaPeer("listener", 16000, 24000)]
    received = [[], []]
    stamps = [[], []]

    def rx(i):
        def accept(b):
            stamps[i].append(time.monotonic())
            received[i].append(b)
            if len(received[i]) > 200:
                del received[i][0]

        return accept

    async def tx(i):
        p = peers[i]
        f = p.output_rate * FRAME_MS // 1000
        count = int(seconds * 1000 / FRAME_MS)
        for step in range(count):
            if p.error:
                raise p.error
            # Distinct test frequencies, streamed in real time.
            freq = (480, 730)[i]
            x = (np.sin((np.arange(f) + step * f) * np.pi * 2 * freq / p.output_rate) * 4200).astype("<i2")
            await p.push(x.tobytes())
        await p.source.wait_for_playout()

    try:
        await server.start()
        async with asyncio.timeout(seconds + 40):
            await asyncio.gather(*(p.open(server, rx(i)) for i, p in enumerate(peers)))
            await asyncio.gather(*(p.receiving.wait() for p in peers))
            t = time.monotonic()
            await asyncio.gather(tx(0), tx(1))
            elapsed = time.monotonic() - t
            await asyncio.sleep(0.2)
            measures = []
            for i, p in enumerate(peers):
                if p.error:
                    raise p.error
                x = np.frombuffer(b"".join(received[i]), dtype="<i2").astype(float)
                spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
                freq = round(float(spec.argmax() * p.receive_rate / len(x)), 1)
                row = {
                    "peer": p.identity,
                    "received": p.received_frames,
                    "sent": p.sent_frames,
                    "gaps_p95_ms": round(float(np.percentile(np.diff(stamps[i]), 95) * 1000), 2),
                    "max_gap_ms": round(float(max(np.diff(stamps[i])) * 1000), 2),
                    "received_hz": freq,
                    "expected_hz": (730, 480)[i],
                    "restarts": p.input_restarts,
                }
                row["ok"] = abs(freq - row["expected_hz"]) < 8 and row["received"] >= row["sent"] * 0.92
                measures.append(row)
            report = {
                "duration": elapsed,
                "peers": measures,
                "listeners": server.listeners,
                "passed": all(m["ok"] for m in measures),
            }
            print(report, flush=True)
            save_json(CHECKS / (label + ".json"), report)
            if not report["passed"]:
                raise RuntimeError("Media transport check failed")
    finally:
        await asyncio.gather(*(p.close() for p in peers), return_exceptions=True)
        await server.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=5)
    asyncio.run(run(parser.parse_args().seconds))
