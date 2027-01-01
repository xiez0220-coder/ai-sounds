"""Create one synthetic Mandarin reference for protocol & audio tests.
Run: python -m tools.voice design, inspect candidates, then python -m tools.voice encode --seed 42.
Outputs and licence evidence stay outside the repo. Next: python -m tools.benchmark smoke.
"""

import argparse
import os
import subprocess as sp
import time
from datetime import datetime
from hashlib import sha256

from aisounds.paths import (
    BREEZE,
    CHECKS,
    LOGS,
    PRIVATE,
    TTS_MODEL,
    VOICE,
    VOICES,
    load_json,
    save_bytes,
    save_json,
    verify_roots,
)
from aisounds.sound import at_16k, metrics, pcm_from_wav
from tools.monitor import Watch

TEXT = "你好，我是清禾。窗外的雨已经停了，我们慢慢来，先把今天的事情一件件做好。"
PROMPT = (
    "A young adult female native Mandarin speaker. Warm and bright, relaxed, conversational, "
    "with clear pronunciation and a natural pace. A gentle smile, close clean studio microphone. "
    "Standard Mandarin Chinese, no accent, no background sounds."
)
SEEDS = (42, 88, 2027)
SOURCE = PRIVATE / "licenses" / "BreezeBlue.txt"
REF = VOICES / "ref"


def run(label, *args):
    log = LOGS / (label + ".txt")
    env = os.environ.copy()
    env["GGML_VK_VISIBLE_DEVICES"] = "0"
    proc = None
    started = time.monotonic()
    with (
        Watch(label, lambda: proc.pid if proc and proc.poll() is None else None) as mon,
        log.open("wb") as out,
    ):
        proc = sp.Popen(
            [str(BREEZE / "breeze-cli.exe"), str(TTS_MODEL), *map(str, args)],
            cwd=str(VOICES),
            env=env,
            stdout=out,
            stderr=sp.STDOUT,
            creationflags=sp.CREATE_NO_WINDOW,
        )
        try:
            code = proc.wait(timeout=180)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
    text = log.read_text(encoding="utf8", errors="replace")
    if code:
        raise RuntimeError(text[-1400:])
    return {
        "log": log.name,
        "seconds": round(time.monotonic() - started, 3),
        "gpu_report": [s for s in text.splitlines() if "vulkan" in s.lower() or "nvidia" in s.lower()][:10],
        "resources": mon.summary(),
    }


def design(seeds=SEEDS):
    from aisounds.recognition import FinalRecognizer

    stt = FinalRecognizer()
    for seed in seeds:
        label = f"design-{seed}"
        out = REF / (label + ".wav")
        report = REF / (label + ".json")
        if report.is_file() and out.is_file():
            candidate = load_json(report)
            if candidate["sha256"] != sha256(out.read_bytes()).hexdigest():
                raise ValueError("reference changed")
            print("existing", seed, candidate["transcription"], flush=True)
            continue
        trial = run(
            label,
            "--text",
            TEXT,
            "--instruction",
            PROMPT,
            "--cfg-scale",
            "1",
            "--seed",
            seed,
            "--timings",
            "--max-new",
            "180",
            "--output",
            out,
        )
        pcm = pcm_from_wav(out.read_bytes())
        trial.update(
            sha256=sha256(out.read_bytes()).hexdigest(),
            transcription=stt(at_16k(pcm)),
            text=TEXT,
            prompt=PROMPT,
            seed=seed,
            **metrics(pcm),
        )
        save_json(report, trial)
        print(seed, trial, flush=True)


def encode(seed):
    label = f"design-{seed}"
    ref = REF / (label + ".wav")
    trial = load_json(REF / (label + ".json"))
    if not trial["signal_ok"] or not 5 <= trial["duration_s"] <= 10:
        raise ValueError("Reference signal or length")
    if sha256(ref.read_bytes()).hexdigest() != trial["sha256"]:
        raise ValueError("reference changed")
    target = VOICES / (VOICE + ".breeze")
    if target.exists():
        raise FileExistsError("Archive the existing voice before provisioning a new reference.")
    stage = PRIVATE / "tmp" / ("voice-" + str(time.time_ns()))
    stage.mkdir()
    sample = run(
        "encode-" + label,
        "--ref-audio",
        ref,
        "--ref-text",
        trial["text"],
        "--voices-dir",
        stage,
        "--save-voice",
        VOICE,
        "--description",
        "清禾 / AI synthetic Mandarin, personal local evaluation only",
    )
    voice = stage / target.name
    if not voice.is_file() or voice.stat().st_size < 100:
        raise ValueError("no voice encoded")
    sample.update(
        voice_sha256=sha256(voice.read_bytes()).hexdigest(),
        reference=trial,
        model_file=TTS_MODEL.name,
        voice_id=VOICE,
        created=datetime.now().astimezone().isoformat(),
        source="Breeze-TTS-2.cpp v0.1.7 Voice Design, fictional adult. No third-party reference.",
        model="https://huggingface.co/HoppouAI/Breeze-TTS-2.cpp/tree/e4fae6493ffb8bbeacc402d1b36f18dfa18fc8d5",
        license="https://huggingface.co/BreezeBlue/Breeze-TTS-2/blob/3e28c5151381a722f1d8661b4118c298caa77aa4/LICENSE",
        license_sha256=sha256(SOURCE.read_bytes()).hexdigest(),
        reference_file=str(ref.relative_to(VOICES)),
        allowed="本机个人非商用测试",
        publish=False,
        training=False,
        language="zh-CN",
        real_person=False,
    )
    save_json(PRIVATE / "licenses" / (VOICE + ".json"), sample)
    save_bytes(VOICES / (VOICE + ".txt"), trial["text"].encode("utf8"))
    voice.rename(target)
    stage.rmdir()
    save_json(
        CHECKS / "a02.json",
        {
            "voice_id": VOICE,
            "seconds": trial["duration_s"],
            "seed": seed,
            "source": "local text design",
            "encode": sample["resources"],
        },
    )
    print(sample["voice_sha256"], sample["resources"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["design", "encode"])
    parser.add_argument("--seed", type=int)
    args = parser.parse_args()
    verify_roots()
    REF.mkdir(exist_ok=True)
    if not SOURCE.is_file() or not TTS_MODEL.is_file():
        raise RuntimeError("Missing license or model")
    if args.operation == "design":
        design([args.seed] if args.seed is not None else SEEDS)
    elif args.seed is not None:
        encode(args.seed)
    else:
        parser.error("Select a seed for the reference")
