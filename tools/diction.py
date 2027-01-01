"""python -m tools.diction. Compare generic Mandarin reading forms on frozen prompts.
Private candidate WAVs only. Freeze one dictionary before the full benchmark.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime

import aiohttp

from aisounds.engines import Engine
from aisounds.paths import CHECKS, save_json
from aisounds.text import spoken
from tools.benchmark import run_clip
from tools.corpus import corpus


async def main():
    tag = datetime.now().strftime("diction-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    folder = CHECKS / tag
    folder.mkdir()
    e = Engine(log_tag=tag)
    samples = []
    try:
        async with aiohttp.ClientSession(trust_env=False) as http:
            await e.start(http)
            for key in ("M04", "D03", "M05", "M03", "M02"):
                for v in [0, 1, 2] if key in {"M04", "M05"} else [1, 2]:
                    s = spoken(corpus()[key][0])
                    if v == 1:
                        s = s.replace("WebSocket", "Web Socket").replace("Antigravity", "Anti Gravity")
                        s = s.replace("A P I", "API").replace("Q 六 K", "Q六K")
                    if v == 2:
                        s = s.replace("WebSocket", "web socket").replace("Antigravity", "anti gravity")
                        s = s.replace("A P I", "A. P. I.").replace("D S H", "DSH").replace("T T S", "TTS")
                        s = re.sub(r"(吉|兆)字节", lambda m: " G B " if m[1] == "吉" else " M B ", s)
                    row = await run_clip(http, e, folder, key, s, normal=False, round_id=v)
                    samples.append(row)
                    save_json(folder / "diction.json", samples)
                    print(row["file"], row["duration_s"], flush=True)
    finally:
        await e.stop()


if __name__ == "__main__":
    asyncio.run(main())
