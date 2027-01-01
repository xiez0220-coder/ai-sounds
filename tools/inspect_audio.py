"""ASR-assisted triage only. Does not award listening scores.
Run: python -m tools.inspect_audio RUN [--all] [--alternative]
Output: private RUN/asr-*.json. Check suspected words using blind review.
"""

import argparse
import re
import time
from hashlib import sha256

from pypinyin import Style, lazy_pinyin

from aisounds import recognition as rc
from aisounds.paths import CHECKS, MODELS, load_json, save_json
from aisounds.sound import at_16k, pcm_from_wav
from aisounds.text import spoken
from tools.corpus import corpus

GUARDS = {
    "N04": ["未保存", "已暂停"],
    "N05": ["没有"],
    "N06": ["不会"],
    "N09": ["未检测到"],
    "R01": ["第二个"],
    "R02": ["否则", "不要直接覆盖"],
    "R03": ["前两条", "第三条"],
    "R04": ["不重复"],
    "R05": ["不要开", "不需要"],
    "R06": ["没有动"],
    "R07": ["不严重"],
    "R08": ["第一步", "第二步", "第三步", "三步"],
    "R09": ["既不能", "也没法", "不放进"],
    "R10": ["两个"],
    "M01": ["三点半", "二十四", "十二份"],
    "M02": ["五千九百八十九", "五点二"],
    "M03": ["四百二十九", "没有"],
    "M04": ["六", "二点九"],
    "M05": ["三个"],
    "D01": ["二零二六", "十二月三十一", "九点零五分"],
    "D02": ["三十条", "二十八条", "百分之九十三点三", "一点四五秒"],
    "D03": ["一二七点零点零点一", "八零八零", "八零八一"],
    "D04": ["零点一点七", "一千零二十四", "不要低于一"],
    "D05": ["二十九小时", "百分之二十五", "三十六点三小时", "一点八周"],
}


def tokens(s):
    c = re.sub("[^0-9a-zA-Z\u3400-\u9fff]", "", spoken(s).lower()).replace("〇", "零")
    return lazy_pinyin(c, style=Style.NORMAL, errors=lambda x: list(x))


def distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        new = [i]
        for j, y in enumerate(b, 1):
            new.append(min(row[j] + 1, new[-1] + 1, row[j - 1] + (x != y)))
        row = new
    return row[-1]


def inspect(r, folder, model):
    data = (folder / r["file"]).read_bytes()
    assert sha256(data).hexdigest() == r["sha256"]
    x = at_16k(pcm_from_wav(data))
    t = time.monotonic()
    asr = model(x)
    duration = round((time.monotonic() - t) * 1000, 2)
    a = tokens(r["rendered"])
    b = tokens(asr)
    line = " " + " ".join(b) + " "
    issues = [word for word in GUARDS.get(r["key"], []) if " " + " ".join(tokens(word)) + " " not in line]
    return {
        "key": r["key"],
        "file": r["file"],
        "transcript": asr,
        "pinyin_error": round(distance(a, b) / max(1, len(a)), 3),
        "boundary_match": a[-2:] == b[-2:],
        "check_manually": issues,
        "cpu_ms": duration,
    }


def main(args):
    if not re.fullmatch(r"[a-z0-9-]+", args.run):
        raise ValueError("Invalid run")
    if args.alternative:
        rc.SENSE = MODELS / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
    model = rc.FinalRecognizer()
    folder = CHECKS / args.run
    report = load_json(folder / "result.json")
    evidence = folder / ("asr-" + rc.SENSE.name[-10:] + ".json")
    result = []
    expected = corpus()
    for r in report["warm"]:
        if r["round"] > 1 and not args.all:
            continue
        assert r["text"] == expected[r["key"]][0]
        item = inspect(r, folder, model)
        result.append(item)
        if (
            item["check_manually"]
            or not item["boundary_match"]
            or item["pinyin_error"] > 0.08
            or args.verbose
        ):
            print(
                item["file"], item["pinyin_error"], item["check_manually"], item["transcript"], flush=True
            )
    save_json(
        evidence, {"model": rc.SENSE.name, "validation": "Automatic error screening only", "rows": result}
    )
    print("Reviewed", len(result), "flagged", sum(bool(i["check_manually"]) for i in result))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run")
    p.add_argument("--alternative", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--verbose", action="store_true")
    main(p.parse_args())
