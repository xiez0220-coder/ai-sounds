"""Private, offline Mandarin test inputs for the muted duplex lab on Windows.

python -m tools.sapi_bank
Creates 80 mono PCM16 WAVs and result.json in a fresh private checks/bank-*.
Use the printed bank tag for the separate latency-reference freeze and lab run.
This fixture uses an installed Windows voice. It never changes the product voice.
"""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import wave
from datetime import datetime
from hashlib import sha256
from pathlib import Path

import numpy as np
import soxr

from aisounds.paths import CHECKS, PRIVATE, RATE, REPO, RUNTIME, save_bytes, save_json
from aisounds.sound import metrics, pcm_from_wav, wav
from tools.mic_bank import DIGEST, PLAN, STEMS, cut, folder_for, key, load_bank

VOICE = "Microsoft Huihui Desktop"
BYTES_PER_MS = RATE * 2 // 1000
MARGIN = bytes(50 * BYTES_PER_MS)

# System.Speech has no public getter for the output stream. Fail closed on an
# unfamiliar implementation. Check both the wrapper and its actual audio sink
# after voice selection, immediately before each synchronous synthesis call.
_RENDER = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Speech
$flags = [Reflection.BindingFlags]'Instance,NonPublic'
function Get-InstanceField($target, $name) {
    $field = $target.GetType().GetField($name, $flags)
    if ($null -eq $field) { throw 'Cannot verify output' }
    return $field.GetValue($target)
}
$batch = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
foreach ($item in $batch.items) {
    $mem = [IO.MemoryStream]::new()
    $synth = [System.Speech.Synthesis.SpeechSynthesizer]::new()
    try {
        $synth.SetOutputToWaveStream($mem)
        $synth.SelectVoice($batch.voice)
        if ($synth.Voice.Name -cne $batch.voice -or $synth.Voice.Culture.Name -cne 'zh-CN' -or
            $synth.Voice.Gender.ToString() -cne 'Female') { throw 'Unexpected voice' }
        $engine = Get-InstanceField $synth '_voiceSynthesis'
        $sink = Get-InstanceField $engine '_waveOut'
        if ($sink.GetType().FullName -cne 'System.Speech.Internal.Synthesis.AudioFileOut' -or
            -not (Get-InstanceField $sink '_hasHeader') -or
            -not [object]::ReferenceEquals($mem, (Get-InstanceField $synth '_outputStream')) -or
            -not [object]::ReferenceEquals($mem, (Get-InstanceField $sink '_stream')) -or
            -not $mem.CanWrite -or $mem.Length -ne 0) { throw 'Not an empty in-memory WAV sink' }
        $synth.Speak([string]$item.text)
        if ($mem.Length -le 44) { throw 'Empty WAV' }
        [Console]::Out.WriteLine($item.key + ' ' + [Convert]::ToBase64String($mem.ToArray()))
    } finally {
        $synth.Dispose()
        $mem.Dispose()
    }
}
"""


def _items():
    for case in STEMS:
        for i, prompt in enumerate(PLAN[case]):
            yield key(case, i), prompt


def _utterances():
    for k, prompt in _items():
        if k.startswith("P"):
            yield k + "a", prompt["prefix"]
            yield k + "b", prompt["suffix"]
        else:
            yield k, prompt


def render():
    """Pass only fixed project prompts through redirected pipes. Never use a shell fallback."""
    if os.name != "nt":
        raise RuntimeError("Windows desktop SAPI required")
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    items = [{"key": k, "text": text} for k, text in _utterances()]
    payload = json.dumps({"voice": VOICE, "items": items}, ensure_ascii=True).encode("ascii")
    result = subprocess.run(
        [str(exe), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _RENDER],
        input=payload,
        capture_output=True,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=240,
    )
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) != len(items):
        raise RuntimeError(f"Offline memory-only SAPI batch failed after {len(lines)} of {len(items)}")
    for item, line in zip(items, lines, strict=True):
        code, data = line.split(b" ", 1)
        if code != item["key"].encode("ascii"):
            raise ValueError("out-of-order SAPI output")
        yield item["key"], base64.b64decode(data, validate=True)


def convert(audio):
    with wave.open(io.BytesIO(audio), "rb") as source:
        rate = source.getframerate()
    pcm = pcm_from_wav(audio, rate)
    if rate != RATE:
        x = np.frombuffer(pcm, dtype="<i2").astype("float32")
        y = soxr.resample(x, rate, RATE, quality="HQ")
        pcm = np.clip(np.rint(y), -32768, 32767).astype("<i2").tobytes()
    # Complete the final 10 ms analysis frame without moving the onset.
    pcm += bytes(-len(pcm) % (10 * BYTES_PER_MS))
    return pcm, {"native_hz": rate, "native_wav_sha256": sha256(audio).hexdigest()}


def _assemble(sources):
    for k, prompt in _items():
        if k.startswith("P"):
            left, a = sources[k + "a"]
            right, b = sources[k + "b"]
            prefix, suffix = cut(left), cut(right)
            pcm = MARGIN + prefix + bytes(prompt["ms"] * BYTES_PER_MS) + suffix + MARGIN
            row = {
                "text": prompt["prefix"] + prompt["suffix"],
                "gap_ms": prompt["ms"],
                "gap_start_ms": 50 + len(prefix) // BYTES_PER_MS,
                "parts": [a, b],
            }
        else:
            pcm, origin = sources[k]
            row = {"text": prompt, **origin}
        signal = metrics(pcm)
        if not signal["signal_ok"] or signal["leading_ms"] is None:
            raise ValueError(f"insufficient signal in {k}")
        data = wav(pcm)
        row.update(key=k, file=f"{k}.wav", sha256=sha256(data).hexdigest(), **signal)
        yield k, row, data


def verify(folder, rows):
    """Reopen WAVs and verify fixed identifiers, text, signal, digests and exact pause samples."""
    if len(rows) != 80 or set(rows) != {k for k, _ in _items()}:
        raise ValueError("wrong input set")
    for k, prompt in _items():
        row = rows[k]
        data = (folder / f"{k}.wav").read_bytes()
        pcm = pcm_from_wav(data)
        stats = metrics(pcm)
        if not stats["signal_ok"] or any(row[field] != value for field, value in stats.items()):
            raise ValueError(f"signal mismatch in {k}")
        if row["file"] != f"{k}.wav" or sha256(data).hexdigest() != row["sha256"]:
            raise ValueError(f"file mismatch in {k}")
        if k.startswith("P"):
            start = row["gap_start_ms"] * BYTES_PER_MS
            end = start + prompt["ms"] * BYTES_PER_MS
            frame = BYTES_PER_MS * 10
            if (
                row["gap_ms"] != prompt["ms"]
                or any(pcm[start:end])
                or not any(pcm[start - frame : start])
                or not any(pcm[end : end + frame])
            ):
                raise ValueError(f"incorrect pause in {k}")
            prompt = prompt["prefix"] + prompt["suffix"]
        if row["text"] != prompt:
            raise ValueError(f"prompt mismatch in {k}")


def main():
    if (
        not CHECKS.is_dir()
        or CHECKS.resolve() != PRIVATE / "checks"
        or any(CHECKS.is_relative_to(root) for root in (REPO, RUNTIME))
    ):
        raise RuntimeError("private checks directory required")
    sources = {k: convert(audio) for k, audio in render()}
    built = list(_assemble(sources))
    tag = datetime.now().strftime("bank-%Y%m%d-%H%M%S")
    folder = folder_for(tag)
    folder.mkdir()
    rows = {}
    for k, row, data in built:
        save_bytes(folder / row["file"], data)
        rows[k] = row
    verify(folder, rows)
    meta = {
        "plan": DIGEST,
        "synthetic": True,
        "physical": False,
        "voice": VOICE,
        "language": "zh-CN",
        "source": "Windows desktop System.Speech, installed offline voice, verified MemoryStream WAV output",
        "purpose": "Private simulated microphone fixtures only. Separate from the product speech engine.",
        "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "source_calls": len(sources),
        "format": "mono PCM16 little endian WAV",
        "rate": RATE,
        "resampling": f"soxr {soxr.__version__} HQ when needed, no gain or speed adjustment",
        "rows": rows,
    }
    save_json(folder / "result.json", meta)
    if load_bank(tag) != rows:
        raise ValueError("bank readback failed")
    print(tag, "verified", len(rows), "fixtures", len(sources), "memory renders")


if __name__ == "__main__":
    main()
