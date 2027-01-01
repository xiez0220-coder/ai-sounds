"""F01. Run the actual local model and save synthetic responses + timings for ASR review.
python -m tools.stream_check
The last probe delays delivery of the remainder of the LLM stream to exercise backpressure.
It is reported separately and is never included in wall-clock latency results.
"""

import asyncio
import secrets
from datetime import datetime
from time import perf_counter

import aiohttp

from aisounds.brain import Timeline, speak_answer, stream_answer
from aisounds.broker import Broker
from aisounds.engines import Engine
from aisounds.paths import CHECKS, save_bytes, save_json
from aisounds.recognition import FinalRecognizer
from aisounds.sound import at_16k, metrics, wav
from tools.benchmark import playback
from tools.monitor import Watch
from tools.stt_check import rate

INPUTS = [
    "请用一句话说明白天为什么有阳光。",
    "请用两句话介绍春天和秋天的区别。",
    "请给我讲一个稍长的小故事。先说“从前有一座山。”再用三句讲小鹿的冒险。",
    "请用三句话介绍热带雨林。先说它在哪里，然后讲气候和动植物。",
    "请用四句话描述雪中的小村庄，至少八十个字。",
    "请用三句话介绍大海，先说颜色，再说潮汐。",
]


class Capture:
    def __init__(self, start):
        self.start = start
        self.chunks = []
        self.pcm = bytearray()
        self.done = False

    def feed(self, generation, data):
        assert generation == 1 and not self.done
        self.chunks.append((perf_counter() - self.start, len(data)))
        self.pcm.extend(data)
        return True

    def finish(self, generation):
        assert generation == 1 and self.pcm
        self.done = True


async def run():
    tag = datetime.now().strftime("stream-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    folder = CHECKS / tag
    folder.mkdir()
    tts = Engine(log_tag=tag)
    llm = Engine("llm", tag)
    rows = []
    recognizer = FinalRecognizer()
    async with aiohttp.ClientSession(trust_env=False) as http:
        broker = Broker(http, tts)
        with Watch(tag, lambda: tts.pid) as resources:
            try:
                await asyncio.gather(tts.start(http), llm.start(http))
                for i, prompt in enumerate(INPUTS):
                    if (folder / "STOP").exists():
                        raise InterruptedError("stopped")
                    paced = i == len(INPUTS) - 1
                    ident = secrets.token_hex(12)
                    start = perf_counter()
                    dest = Capture(start)
                    time = Timeline(start)
                    sent = []
                    observed = []

                    async def tokens(prompt=prompt, paced=paced, time=time):
                        interrupted = False
                        async for token in stream_answer(http, llm, prompt):
                            yield token
                            if paced and not interrupted and "first_clause" in time.marks:
                                interrupted = True
                                time.mark("test_backpressure_start")
                                await asyncio.sleep(0.85)
                                time.mark("test_backpressure_end")

                    async def delta(text, sent=sent):
                        sent.append(text)

                    async def mark(name, observed=observed):
                        observed.append(name)

                    answer, count = await speak_answer(
                        broker, "duplex", ident, dest, 1, tokens(), time, delta, mark
                    )
                    assert dest.done and "".join(sent).strip() == answer and "synthesized" in observed
                    stats = metrics(dest.pcm)
                    sample = f"answer-{i + 1}.wav"
                    save_bytes(folder / sample, wav(dest.pcm))
                    heard = await asyncio.to_thread(recognizer, at_16k(dest.pcm))
                    clocks = time.marks
                    row = {
                        "index": i + 1,
                        "request_id": ident,
                        "prompt": prompt,
                        "answer": answer,
                        "source": "Qwen2.5 1.5B",
                        "recognized": heard,
                        "phone_error": rate(answer, heard),
                        "tokens": count,
                        "paced": paced,
                        "signal": stats,
                        "file": sample,
                        "metrics": clocks,
                        "playback": playback(dest.chunks, 120),
                        "early_audio": clocks["tts_first"] < clocks["llm_end"],
                        "early_text": clocks["tts_text"] < clocks["llm_end"],
                    }
                    rows.append(row)
                    print(i + 1, answer, heard, clocks["llm_end"], clocks["tts_first"], flush=True)
                    save_json(folder / "progress.json", rows)
            finally:
                await broker.close()
                await llm.stop()
        live = [r for r in rows if not r["paced"]]
        ok = bool(
            all(r["signal"]["signal_ok"] and r["recognized"] and r["phone_error"] < 0.35 for r in rows)
            and any(r["early_text"] for r in live)
            and rows[-1]["early_audio"]
        )
        results = {
            "passed": ok,
            "rows": rows,
            "unpaced": len(live),
            "unpaced_early_audio": sum(r["early_audio"] for r in live),
            "unpaced_early_text": sum(r["early_text"] for r in live),
            "resources": resources.summary(),
        }
        save_json(folder / "result.json", results)
        print("passed", ok, flush=True)


if __name__ == "__main__":
    asyncio.run(run())
