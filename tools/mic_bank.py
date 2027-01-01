"""Create synthetic microphone fixtures under the private ACL. Never touches an input device.
python -m tools.mic_bank
Next, python -m tools.duplex_check smoke --bank bank-YYYYMMDD-HHMMSS
"""

from __future__ import annotations

import argparse
import asyncio
import re
from datetime import datetime
from hashlib import sha256

import aiohttp

from aisounds.engines import Engine
from aisounds.paths import CHECKS, REPO, load_json, save_bytes, save_json, verify_roots
from aisounds.sound import metrics, pcm_from_wav, wav
from tools.benchmark import run_clip

FILE = REPO / "templates/duplex-cases.json"
PLAN = load_json(FILE)
DIGEST = sha256(FILE.read_bytes()).hexdigest()
STEMS = {"latency": "Q", "feedback": "B", "interrupt": "I", "pause": "P"}


def key(case, i):
    return f"{STEMS[case]}{i + 1:02}"


def folder_for(name):
    if not re.fullmatch(r"bank-\d{8}-\d{6}", name):
        raise ValueError("invalid input bank")
    path = CHECKS / name
    if path.resolve().parent != CHECKS:
        raise ValueError("wrong location")
    return path


def load_bank(name):
    path = folder_for(name)
    obj = load_json(path / "result.json")
    if obj["plan"] != DIGEST:
        raise ValueError("different input plan")
    for k, row in obj["rows"].items():
        fp = path / row["file"]
        if fp.resolve().parent != path or sha256(fp.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError(f"changed input file {k}")
    return obj["rows"]


def cut(pcm):
    m = metrics(pcm)
    if m["leading_ms"] is None:
        raise ValueError("silent stimulus")
    return pcm[m["leading_ms"] * 48 : len(pcm) - m["trailing_ms"] * 48]


async def main(seed):
    verify_roots()
    tag = datetime.now().strftime("bank-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    dest = folder_for(tag)
    dest.mkdir()
    rows = {}
    e = Engine(log_tag=tag)
    async with aiohttp.ClientSession(trust_env=False) as http:
        try:
            await e.start(http)

            async def generate(k, text):
                row = await run_clip(http, e, dest, k, text, seed=seed)
                row.pop("chunks")
                return row

            for case in STEMS:
                for i, text in enumerate(PLAN[case]):
                    if (dest / "STOP").exists():
                        raise InterruptedError
                    k = key(case, i)
                    if case != "pause":
                        rows[k] = await generate(k, text)
                    else:
                        a = await generate(k + "a", text["prefix"])
                        b = await generate(k + "b", text["suffix"])
                        prefix = cut(pcm_from_wav((dest / a["file"]).read_bytes()))
                        suffix = cut(pcm_from_wav((dest / b["file"]).read_bytes()))
                        # Retain 50 ms of digital silence around the composite.
                        gap = bytes(text["ms"] * 48)
                        pcm = bytes(2400) + prefix + gap + suffix + bytes(2400)
                        audio = wav(pcm)
                        save_bytes(dest / (k + ".wav"), audio)
                        rows[k] = dict(
                            text=text["prefix"] + text["suffix"],
                            gap_ms=text["ms"],
                            gap_start_ms=50 + len(prefix) / 48,
                            parts=[a, b],
                            file=k + ".wav",
                            sha256=sha256(audio).hexdigest(),
                            **metrics(pcm),
                        )
                    if not rows[k]["signal_ok"]:
                        print("review", k, rows[k]["rms_db"], flush=True)
                    if len(rows) % 5 == 0:
                        print(k, len(rows), flush=True)
                        save_json(dest / "progress.json", rows)
        finally:
            await e.stop()
    assert len(rows) == 80 and all(r["leading_ms"] is not None for r in rows.values())
    save_json(
        dest / "result.json",
        {"plan": DIGEST, "synthetic": True, "voice": "qinghe", "seed": seed, "rows": rows},
    )
    print("saved", tag, len(rows), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=PLAN["seed"])
    asyncio.run(main(parser.parse_args().seed))
