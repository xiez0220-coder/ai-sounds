"""Conservative Markdown filtering and deterministic zh-CN reading forms."""

from __future__ import annotations

import re
import unicodedata

LIMIT = 500
VERSION = "zh-2"
DIGITS = str.maketrans("0123456789.", "零一二三四五六七八九点")
UNITS = {
    "khz": "千赫兹",
    "mhz": "兆赫兹",
    "ghz": "吉赫兹",
    "hz": "赫兹",
    "mib": "兆字节",
    "gib": "吉字节",
    "gb": " G B ",
    "mb": " M B ",
    "kb": " K B ",
    "kib": "千字节",
    "ms": "毫秒",
    "mm": "毫米",
    "cm": "厘米",
    "kg": "千克",
}
FENCE = re.compile(r"^\s*(\x60{3,}|~{3,})")


def plain_text(value: str, *, limit: int = LIMIT) -> str:
    if not isinstance(value, str):
        raise TypeError("text_required")
    lines = []
    fence = None
    for line in value.splitlines():
        match = FENCE.match(line)
        if fence is not None:
            if match and match[1].startswith(fence) and not line[match.end() :].strip():
                fence = None
            continue
        if match:
            fence = match[1]
            continue
        if re.match(r"^(?: {4}|\t)\S", line):
            continue
        line = re.sub(r"!\[.*?\]\([^)]*\)|\x60+.*?\x60+", " ", line)
        line = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"(?:https?://|file:/+|[A-Za-z]:[\\/])[^ \t，。！？、；]+", " ", line)
        line = re.sub(r"^\s*(?:#{1,6}\s*|>\s*|[-*+]\s+)", "", line)
        line = re.sub(r"\*\*|__|~~", "", line).strip()
        if line:
            lines.append(line)
    out = re.sub(r"\s+", " ", " ".join(lines)).strip()
    out = "".join(c for c in out if unicodedata.category(c) not in ("Cf", "Cc", "Cs"))
    if not re.search(r"[^\W_]", out):
        return ""
    if len(out) > limit:
        raise ValueError("text_too_long")
    return out


def number(n):
    from cn2an import an2cn

    if (len(n) > 1 and n[0] == "0" and n[1] != ".") or len(n.split(".")[0]) > 12:
        return n.translate(DIGITS)
    try:
        return an2cn(n, "low")
    except ValueError:
        return n.translate(DIGITS)


def spoken(text: str) -> str:
    """Use after filtering. Preserve the original text in the caller for display."""
    s = unicodedata.normalize("NFKC", text)
    s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", s)
    s = re.sub(
        r"(?<![a-zA-Z0-9])(?:v)?(\d+(?:\.\d+){2,})",
        lambda m: m[1].translate(DIGITS),
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"(\d{4})(?=\s*年)|(\d{2,5})(?=\s*端口)", lambda m: m[0].translate(DIGITS), s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", lambda m: "百分之" + number(m[1]), s)
    s = re.sub(r"Q(\d+)_([A-Z])", lambda m: "Q " + number(m[1]) + " " + m[2], s)
    s = re.sub(
        r"(\d+(?:\.\d+)?)\s*([a-zA-Z]+)(?![a-zA-Z])",
        lambda m: number(m[1]) + UNITS.get(m[2].lower(), " " + m[2]),
        s,
    )
    s = re.sub(r"\d+(?:\.\d+)?", lambda m: number(m[0]), s)
    s = re.sub(
        r"(?<![a-zA-Z])WebSockets?(?![a-zA-Z])",
        lambda m: "web socket" + ("s" if m[0].lower().endswith("s") else ""),
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(
        r"(?<![a-zA-Z])(HTTP|WAV|TTS|DSH|GPU|CPU|LLM|AI|PCM)(?![a-zA-Z])", lambda m: " ".join(m[0]), s
    )
    s = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", s)
    return s.strip()
