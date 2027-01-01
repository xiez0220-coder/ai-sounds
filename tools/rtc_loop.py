"""Endurance check with two distinct PCM streams and actual browser audio rendering.
python -m tools.rtc_loop --regression RUN --seconds 910
Private checks/rtc-*/result.json. A virtual lab check, not a headset certification.
"""

import argparse
import asyncio
import base64
import re
from datetime import datetime
from time import perf_counter as now

import numpy as np

from aisounds.paths import CHECKS, save_json
from aisounds.rtc import BrowserPeer, precise_loop
from aisounds.sound import pcm_from_wav
from tools.browser import browser_page

OFFER = r"""
async pcm => {
  const pc=window.pc=new RTCPeerConnection({iceServers:[]});
  const ac=window.ac=new AudioContext({sampleRate:48000, latencyHint:'interactive'});
  await ac.resume();
  const src=ac.createBufferSource()
  src.buffer=await ac.decodeAudioData(Uint8Array.from(atob(pcm),c=>c.charCodeAt(0)).buffer)
  src.loop=true
  const mic=ac.createMediaStreamDestination()
  src.connect(mic)
  src.start()
  pc.addTrack(mic.stream.getAudioTracks()[0])
  const code="class Meter extends AudioWorkletProcessor {constructor(){super();this.n=0;this.hot=0;this.blocks=0} process(inputs,outputs){const x=inputs[0][0];if(x){outputs[0][0].set(x);this.n+=x.length;let sum=0;for(const v of x)sum+=v*v;if(sum/x.length>0.00001)this.hot+=x.length;if(++this.blocks%50===0)this.port.postMessage([this.n,this.hot])}return true}} registerProcessor('meter',Meter)"
  const mod=URL.createObjectURL(new Blob([code],{type:'text/javascript'}))
  await ac.audioWorklet.addModule(mod)
  URL.revokeObjectURL(mod)
  window.measure=[0,0]
  pc.ontrack=({track})=>{
    window.track=track
    const stream=new MediaStream([track])
    window.receiver=new Audio()
    receiver.muted=true
    receiver.srcObject=stream
    receiver.play()
    window.remote=ac.createMediaStreamSource(stream)
    window.node=new AudioWorkletNode(ac,'meter',{outputChannelCount:[1]})
    node.port.onmessage=e=>window.measure=e.data
    remote.connect(node).connect(ac.destination)
  }
  await pc.setLocalDescription(await pc.createOffer())
  return pc.localDescription.sdp
}
"""
CHECK = r"""async () => {
 const stats=await pc.getStats()
 const stream=Array.from(stats.values()).find(s=>s.type==='inbound-rtp')
 const pair=Array.from(stats.values()).find(s=>s.type==='candidate-pair' && s.nominated)
 return {rtc:pc.connectionState,state:ac.state,rendered_s:measure[0]/ac.sampleRate,
 audible_s:measure[1]/ac.sampleRate,received:stream?.packetsReceived||0,lost:stream?.packetsLost||0,
 energy:stream?.totalAudioEnergy,concealed:stream?.concealedSamples,
 codec:stats.get(stream?.codecId)?.mimeType,pair:pair?.state}
}"""


async def run(args):
    if not re.fullmatch(r"regression-[0-9a-f-]+", args.regression):
        raise ValueError("invalid run name")
    tag = datetime.now().strftime("rtc-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    folder = CHECKS / tag
    folder.mkdir()
    inputs = CHECKS / args.regression
    incoming = base64.b64encode((inputs / "N02-r1-c1.wav").read_bytes()).decode()
    outgoing = pcm_from_wav((inputs / "N10-r1-c1.wav").read_bytes())
    rows = []
    received_hot = simultaneous = 0

    def accept(data):
        nonlocal received_hot, simultaneous
        v = np.frombuffer(data, dtype="<i2").astype("float32")
        if float(v @ v / len(v)) > 110**2:
            received_hot += 1
            if peer.out.last_audio_at and now() - peer.out.last_audio_at < 0.045:
                simultaneous += 1

    async with browser_page() as page:
        peer = BrowserPeer(accept)
        try:
            await page.route(
                "http://127.0.0.1:17860/",
                lambda r: r.fulfill(body="<h1>Virtual speech lab</h1>", content_type="text/html"),
            )
            await page.goto("http://127.0.0.1:17860/")
            offer = await page.evaluate(OFFER, incoming)
            answer = await peer.answer(offer)
            await page.evaluate("sdp=>pc.setRemoteDescription({type:'answer',sdp})", answer)
            await asyncio.wait_for(peer.connected.wait(), 12)
            start = now()
            gen = peer.out.begin()
            next_check = 0
            while True:
                elapsed = now() - start
                if peer.end.is_set():
                    raise RuntimeError("Peer lost " + str(peer.error))
                if (folder / "STOP").exists():
                    raise InterruptedError("stopped")
                if len(peer.out.pcm) < 48000 * 4:
                    peer.out.feed(gen, outgoing)
                if elapsed >= args.seconds or elapsed >= next_check:
                    status = await peer.stats()
                    tab = await page.evaluate(CHECK)
                    sample = {
                        "elapsed": round(elapsed, 2),
                        "server": status,
                        "browser": tab,
                        "rx_speech_frames": received_hot,
                        "overlap_frames": simultaneous,
                    }
                    rows.append(sample)
                    save_json(folder / "progress.json", rows)
                    print(
                        sample["elapsed"],
                        peer.received,
                        round(tab["audible_s"], 2),
                        tab["rtc"],
                        status["local_only"],
                        flush=True,
                    )
                    if elapsed >= args.seconds:
                        break
                    next_check = elapsed + (4 if elapsed < 5 else 30)
                await asyncio.sleep(0.2)
            ok = (
                status["received_frames"] > elapsed * 45
                and tab["rendered_s"] > elapsed * 0.93
                and simultaneous > elapsed * 13
                and tab["audible_s"] > elapsed * 0.35
                and tab["rtc"] == "connected"
                and status["local_only"]
                and not status["error"]
                and not status["underruns"]
                and all(s["browser"]["rtc"] == "connected" for s in rows[1:])
            )
            result = {
                "lab": "Chrome, AudioWorklet, aiortc, Opus, synthetic loop, muted output",
                "input": "N02",
                "output": "N10",
                "passed": ok,
                "endurance_passed": ok and elapsed >= 900,
                "physical": False,
                "final": sample,
            }
            save_json(folder / "result.json", result)
            print(result, flush=True)
            if not ok:
                raise RuntimeError("Loopback check failed")
        finally:
            await peer.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--regression", required=True)
    p.add_argument("--seconds", type=int, default=910)
    with asyncio.Runner(loop_factory=precise_loop) as runner:
        runner.run(run(p.parse_args()))
