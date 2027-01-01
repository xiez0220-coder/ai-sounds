"""Blind review of the first round. CLI writes scores only to the private run.
python -m tools.review RUN --listen   (explicitly plays the 30 clips on Windows)
python -m tools.review RUN --import-assistant   (JSON via stdin)
python -m tools.review RUN --report assistant|human
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from statistics import mean

from aisounds.paths import CHECKS, load_json, save_json
from tools.corpus import corpus

CODES = [f"Q{i:02d}" for i in range(1, 31)]
FIELDS = ["clarity", "identity", "prosody"]


def ratings(folder, source):
    target = folder / f"review-{source}.json"
    if target.exists():
        return load_json(target)
    return {"source": source, "run": folder.name, "records": {}, "frozen": False}


def record(folder, score, code, points, critical, note):
    if score["frozen"]:
        raise ValueError("Review is already locked")
    if code not in CODES or code in score["records"]:
        raise ValueError("Unknown or duplicate code")
    if len(points) != 3 or not all(type(n) is int and 1 <= n <= 5 for n in points):
        raise ValueError("Score out of range")
    if type(critical) is not bool or not isinstance(note, str):
        raise ValueError("Missing notes/critical flag")
    blob = (folder / "blind" / (code + ".wav")).read_bytes()
    score["records"][code] = {
        **dict(zip(FIELDS, points)),
        "critical_error": critical,
        "usable": not critical and min(points) >= 4,
        "note": note,
        "sha256": hashlib.sha256(blob).hexdigest(),
    }
    score["frozen"] = len(score["records"]) == 30
    score["updated"] = datetime.now().astimezone().isoformat()
    save_json(folder / f"review-{score['source']}.json", score)


def listen(folder):
    import winsound

    score = ratings(folder, "human")
    print("请固定播放设备和音量。逐条评价可懂度、音色稳定、断句节奏，每项 1–5。")
    print("例 454 代表 4、5、4 分。关键字漏读、否定词或数字有误时追加 !。输分时回车重听，q 暂停。")
    for code in CODES:
        if code in score["records"]:
            continue
        while True:
            winsound.PlaySound(
                str(folder / "blind" / (code + ".wav")), winsound.SND_FILENAME | winsound.SND_NODEFAULT
            )
            answer = input(code + " > ").strip()
            if answer.lower() == "q":
                return
            if not re.fullmatch("[1-5]{3}!?", answer):
                continue
            note = input("备注（可留空，回车保存评分，q 仅作备注） > ")
            record(folder, score, code, list(map(int, answer[:3])), answer.endswith("!"), note)
            break
    report(folder, "human")


def report(folder, source):
    score = ratings(folder, source)
    if not score["frozen"] or sorted(score["records"]) != CODES:
        raise ValueError("Complete the anonymous review first")
    reveal = load_json(folder / "reveal.json")
    prompts = corpus()
    rows = []
    for code, item in score["records"].items():
        mapping = reveal[code]
        if (
            item["sha256"] != mapping["sha256"]
            or hashlib.sha256((folder / mapping["file"]).read_bytes()).hexdigest() != item["sha256"]
        ):
            raise ValueError("Audio integrity mismatch")
        key = mapping["key"]
        rows.append(dict(key=key, code=code, expected=prompts[key][0], **item))
    if {r["key"] for r in rows} != set(prompts):
        raise ValueError("Incomplete corpus")
    rows.sort(key=lambda r: list(prompts).index(r["key"]))
    summary = {
        "source": source,
        "n": len(rows),
        "usable": sum(r["usable"] for r in rows),
        "critical_errors": [r["key"] for r in rows if r["critical_error"]],
        "flagged": [r["key"] for r in rows if not r["usable"]],
        "averages": {k: round(mean(r[k] for r in rows), 2) for k in FIELDS},
    }
    save_json(folder / f"revealed-{source}.json", {"summary": summary, "rows": rows})
    print(json.dumps(summary, ensure_ascii=False))
    for row in rows:
        print(row["key"], row["code"], row["note"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--listen", action="store_true")
    g.add_argument("--import-assistant", action="store_true")
    g.add_argument("--report", choices=["assistant", "human"])
    args = p.parse_args()
    if not re.fullmatch("regression-[0-9a-f-]+", args.run):
        raise ValueError("invalid run")
    folder = CHECKS / args.run
    if not (folder / "reveal.json").exists():
        raise ValueError("Run is incomplete")
    if args.listen:
        listen(folder)
    elif args.report:
        report(folder, args.report)
    else:
        score = ratings(folder, "assistant")
        for entry in json.load(sys.stdin):
            record(folder, score, *entry)
        print(len(score["records"]), "of 30, frozen:", score["frozen"])


if __name__ == "__main__":
    main()
