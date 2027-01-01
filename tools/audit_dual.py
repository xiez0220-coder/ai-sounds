"""Recompute the complete D04 evidence, retaining the raw byte-exact result.
python -m tools.audit_dual RUN [--progress]. Writes a separate ownership.json.
"""

import argparse
import math
import re
from collections import Counter
from hashlib import sha256

import numpy as np

from aisounds.paths import CHECKS, OUTPUT, load_json, save_json
from aisounds.sound import metrics, pcm_from_wav
from tools.corpus import corpus


def compare(a, b):
    if len(a) != len(b):
        return None
    a = np.frombuffer(a, dtype="<i2").astype("float64")
    b = np.frombuffer(b, dtype="<i2").astype("float64")
    corr = float(np.corrcoef(a, b)[0, 1])
    rmse = float(np.mean((a - b) ** 2) ** 0.5)
    snr = 10 * math.log10(max(1e-12, float(np.mean(b * b))) / max(1e-12, rmse * rmse))
    return {
        "corr": round(corr, 9),
        "snr": round(snr, 3),
        "rmse_16bit": round(rmse, 4),
        "nearly_identical": corr >= 0.999 and snr >= 30,
    }


def audit(folder, progress=False):
    data = load_json(folder / ("progress.json" if progress else "result.json"))
    ref = CHECKS / data["regression"]
    bank = []
    for r in load_json(ref / "result.json")["warm"]:
        raw = (ref / r["file"]).read_bytes()
        if sha256(raw).hexdigest() != r["sha256"]:
            raise ValueError("Changed reference WAV")
        pcm = pcm_from_wav(raw)
        bank.append((r["key"], sha256(pcm).hexdigest(), pcm))
    checks = []
    keys = list(corpus())
    seen = set()
    for r in data["results"]:
        side, num = r["client"], r["index"]
        if (side, num) in seen or side not in ("codex", "dsh"):
            raise ValueError("Duplicate or unknown host")
        seen.add((side, num))
        key = keys[::2][num % 15] if side == "codex" else keys[1::2][(num * 7 + 3) % 15]
        assert key == r["key"]
        check = {
            "client": side,
            "index": num,
            "key": key,
            "method": "missing",
            "other_match": [],
            "ok": False,
        }
        checks.append(check)
        if "file" not in r:
            continue
        fname = f"{folder.name}-{num:02d}.wav" if side == "codex" else f"dsh-{num:02d}.wav"
        assert fname == r["file"]
        actual = pcm_from_wav(((OUTPUT if side == "codex" else folder) / fname).read_bytes())
        digest = sha256(actual).hexdigest()
        if digest != r["sha256"] or not metrics(actual)["signal_ok"]:
            raise ValueError("Invalid or altered evidence")
        exact = {k for k, d, _ in bank if d == digest}
        if exact:
            check.update(method="identical", other_match=sorted(exact - {key}), ok=exact == {key})
            continue
        candidates = {}
        for k, _, expected in bank:
            result = compare(actual, expected)
            if result and (k not in candidates or candidates[k]["corr"] < result["corr"]):
                candidates[k] = result
        near = {k for k, v in candidates.items() if v["nearly_identical"]}
        check.update(
            method="signal" if key in near else "unresolved",
            other_match=sorted(near - {key}),
            ok=near == {key},
            reference=candidates.get(key),
        )
    summary = {
        "complete": not progress,
        "elapsed": data["elapsed"],
        "methods": dict(Counter(c["method"] for c in checks)),
        "results": len(checks),
        "verified": sum(c["ok"] for c in checks),
        "by_client": dict(Counter(c["client"] for c in checks if c["ok"])),
        "other_matches": sum(bool(c["other_match"]) for c in checks),
        "engine_starts": data["engine_starts"],
        "pids": data["pids"],
        "max_processes": data["max_processes"],
        "cancellations": len(data["cancels"]),
        "cancel_failures": sum(not c["ok"] for c in data["cancels"]),
        "raw_success": data["success"],
        "oom": data.get("oom_in_log"),
    }
    summary["passed"] = bool(
        not progress
        and data["elapsed"] >= 1800
        and len(checks) == 100
        and summary["verified"] >= 99
        and summary["other_matches"] == 0
        and summary["oom"] is False
        and summary["engine_starts"] == 1
        and len(data["pids"]) == data["max_processes"] == 1
        and summary["cancellations"] == 12
        and not summary["cancel_failures"]
    )
    print(summary)
    print([x for x in checks if x["method"] != "identical"][:4])
    save_json(
        folder / ("ownership-progress.json" if progress else "ownership.json"),
        {"summary": summary, "checks": checks},
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run")
    p.add_argument("--progress", action="store_true")
    a = p.parse_args()
    if not re.fullmatch("dual-[0-9-]+", a.run):
        raise ValueError("Bad name")
    audit(CHECKS / a.run, a.progress)
