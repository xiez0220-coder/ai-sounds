"""Synthetic double-talk probe for the browser and server echo filters.
python -m tools.echo_probe --bank bank-... --regression regression-...
Writes synthetic-only clips and summary under checks/probe-*. No device access.
"""

import argparse
import asyncio
import base64
import re
from datetime import datetime
from statistics import median

import numpy as np

from aisounds.acoustics import EchoGuard
from aisounds.paths import CHECKS, REPO, save_bytes, save_json
from aisounds.recognition import FinalRecognizer
from aisounds.rtc import BrowserPeer, precise_loop
from aisounds.sound import at_16k, pcm_from_wav, wav
from aisounds.turns import compact
from tools.browser import browser_page
from tools.mic_bank import PLAN, folder_for, load_bank

OFFER = r"""
async ({guard})=>{
  const pc=window.pc=new RTCPeerConnection({iceServers:[]})
  const ctx=window.ctx=new AudioContext({sampleRate:48000,latencyHint:'interactive'})
  await ctx.resume()
  const url=URL.createObjectURL(new Blob([guard],{type:'text/javascript'}))
  await ctx.audioWorklet.addModule(url)
  URL.revokeObjectURL(url)
  const node=window.node=new AudioWorkletNode(ctx,'speaker-guard',{
    numberOfInputs:2,outputChannelCount:[1],channelCount:1,channelCountMode:'explicit'
  })
  node.port.onmessage=e=>{window.measure=e.data}
  const mic=window.mic=ctx.createMediaStreamDestination()
  mic.channelCount=1
  const dest=ctx.createMediaStreamDestination()
  dest.channelCount=1
  ctx.createMediaStreamSource(mic.stream).connect(node,0,0)
  node.connect(dest)
  pc.addTrack(dest.stream.getAudioTracks()[0])
  window.echo=[]
  pc.ontrack=({track})=>{
    const stream=new MediaStream([track])
    const sink=window.sink=new Audio()
    sink.muted=true; sink.srcObject=stream; sink.play()
    const remote=ctx.createMediaStreamSource(stream)
    remote.connect(node,0,1)
    remote.connect(ctx.destination)
    for (let i=0;i<2;i++) {
      const d=ctx.createDelay(.5),gain=ctx.createGain()
      gain.gain.value=0
      remote.connect(d).connect(gain).connect(mic)
      echo.push({d,gain})
    }
  }
  await pc.setLocalDescription(await pc.createOffer())
  return pc.localDescription.sdp
}
"""

INJECT = r"""
async ({clip,delay,primary,reflection,later,level})=>{
  const s=ctx.createBufferSource()
  s.buffer=await ctx.decodeAudioData(Uint8Array.from(atob(clip),c=>c.charCodeAt(0)).buffer)
  const gain=ctx.createGain()
  gain.gain.value=level
  s.connect(gain).connect(mic)
  echo.forEach(({d,gain},i)=>{
    d.delayTime.value=(delay+i*later)/1000
    gain.gain.value=i?reflection:primary
  })
  s.start(ctx.currentTime+.45)
  return s.buffer.duration
}
"""


def score(actual, near):
    n = len(near)
    size = 1 << (len(actual) + n - 1).bit_length()
    aa = np.fft.rfft(actual, n=size)
    bb = np.fft.rfft(near, n=size)
    r = np.fft.irfft(aa * np.conjugate(bb), n=size)[: len(actual) - n + 1]
    if not len(r):
        return {"similarity": 0, "start_ms": None}
    best = int(r.argmax())
    cut = actual[best : best + n]
    sim = float(r[best] / max(1e-8, float(np.linalg.norm(cut) * np.linalg.norm(near))))
    return {"similarity": round(sim, 4), "start_ms": round(best / 16, 1)}


async def collect(args, dest, bank):
    ref = CHECKS / args.regression
    far = [pcm_from_wav((ref / f"R{i:02}-r1-c1.wav").read_bytes()) for i in range(1, 11)]
    processed = bytearray()
    raw = bytearray()
    guard = EchoGuard("speaker")

    def receive(pcm):
        raw.extend(pcm)
        filtered, _ = guard.apply(pcm)
        processed.extend(filtered)

    rows = []
    async with browser_page() as page:
        await page.route(
            "http://127.0.0.1:17860/",
            lambda route: route.fulfill(body="<p>Loopback only</p>", content_type="text/html"),
        )
        await page.goto("http://127.0.0.1:17860/")
        peer = BrowserPeer(receive)
        peer.out.tap = guard.append
        try:
            offer = await page.evaluate(
                OFFER, {"guard": (REPO / "web/echo.js").read_text(encoding="utf-8")}
            )
            answer = await peer.answer(offer)
            await page.evaluate("s=>pc.setRemoteDescription({type:'answer',sdp:s})", answer)
            await asyncio.wait_for(peer.connected.wait(), 12)
            await asyncio.sleep(0.45)
            for k in args.cases.split(","):
                if (dest / "STOP").exists():
                    raise InterruptedError
                i = int(k[1:]) - 1
                gen = peer.out.begin()
                peer.out.feed(gen, far[i % 10])
                peer.out.finish(gen)
                before = guard.stats()
                source = (folder_for(args.bank) / bank[k]["file"]).read_bytes()
                plan = PLAN["echo"]
                level = [0.75, 0.92, 0.62, 0.83][i % 4]
                msg = dict(
                    clip=base64.b64encode(source).decode(),
                    level=level,
                    delay=plan["delay_ms"][i % 10],
                    later=plan["reflection_delay_ms"],
                    **plan["speaker"],
                )
                if args.clean:
                    msg.update(primary=0, reflection=0)
                start = len(raw)
                time = await page.evaluate(INJECT, msg)
                await asyncio.sleep(time + 1)
                peer.out.clear()
                await asyncio.sleep(0.36)
                if peer.end.is_set():
                    raise RuntimeError("peer lost")
                after = guard.stats()
                entry = {
                    "id": k,
                    "guard": await page.evaluate("()=>measure"),
                    "filtered": after["filtered"] - before["filtered"],
                    "suppressed": after["suppressed"] - before["suppressed"],
                    "input_gain": level,
                    "delay": msg["delay"],
                }
                near = at_16k(pcm_from_wav(source))
                for name, store in (("browser", raw), ("both", processed)):
                    segment = bytes(store[start:])
                    entry[name] = score(np.frombuffer(segment, dtype="<i2").astype("float32") / 32768, near)
                    save_bytes(dest / f"{k}-{name}.wav", wav(segment, 16000))
                rows.append(entry)
                save_json(dest / "progress.json", {"rows": rows})
                print(
                    k,
                    entry["browser"]["similarity"],
                    entry["both"]["similarity"],
                    entry["suppressed"],
                    flush=True,
                )
            return rows, await peer.stats()
        finally:
            await peer.close()


def recognize(dest, bank, bank_name, rows):
    recognizer = FinalRecognizer(threads=2)
    for row in rows:
        k = row["id"]
        target = bank[k]["text"]
        source = pcm_from_wav((folder_for(bank_name) / bank[k]["file"]).read_bytes())
        row["reference"] = {"heard": recognizer(at_16k(source))}
        for label in ["browser", "both"]:
            audio = pcm_from_wav((dest / f"{k}-{label}.wav").read_bytes(), 16000)
            x = np.frombuffer(audio, dtype="<i2").astype("float32") / 32768
            start = int((row[label]["start_ms"] or 0) * 16)
            row[label]["heard"] = recognizer(
                x[max(0, start - 2800) : start + round(len(source) / 3) + 3200]
            )
        for label in ["reference", "browser", "both"]:
            row[label]["exact"] = compact(target) == compact(row[label]["heard"])
    return {
        label: {
            "exact": sum(r[label]["exact"] for r in rows),
            "similarity": median(r[label].get("similarity", 1.0) for r in rows),
        }
        for label in ("reference", "browser", "both")
    }


def main(args):
    if not re.fullmatch("regression-[0-9a-f-]+", args.regression):
        raise ValueError("bad reference run")
    bank = load_bank(args.bank)
    for k in args.cases.split(","):
        if not re.fullmatch(r"[BI]\d{2}", k) or k not in bank:
            raise ValueError(k)
    tag = datetime.now().strftime("probe-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    dest = CHECKS / tag
    dest.mkdir()
    with asyncio.Runner(loop_factory=precise_loop) as runner:
        rows, stats = runner.run(collect(args, dest, bank))
    summary = recognize(dest, bank, args.bank, rows)
    save_json(
        dest / "result.json",
        {
            "physical": False,
            "clean": args.clean,
            "bank": args.bank,
            "regression": args.regression,
            "summary": summary,
            "rows": rows,
            "rtc": stats,
        },
    )
    print(summary, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--regression", required=True)
    ap.add_argument("--bank", required=True)
    ap.add_argument("--clean", action="store_true")
    ap.add_argument("--cases", default="I01,I02,I04,I05,I07,I09,I10,B05,B07,B08,B12,B15,B16,B19,B20")
    main(ap.parse_args())
