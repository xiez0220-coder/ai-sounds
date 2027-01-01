"""Read the unchanged human prompt bank. Fail loudly if its version drifted."""

import re
from hashlib import sha256

from aisounds.paths import REPO

CORPUS = REPO / "templates" / "eval-corpus-30.md"
FROZEN = "092b022ba4b7304e6b5aeab30a1ff3ab3cb90cf3e6d5cc257ce891d73781d4c7"


def corpus():
    raw = CORPUS.read_bytes()
    if sha256(raw).hexdigest() != FROZEN and sha256(raw.replace(b"\r\n", b"\n")).hexdigest() != FROZEN:
        raise ValueError("Evaluation corpus must be versioned before changing the score criteria")
    rows = {
        k: (t, e)
        for k, t, e in re.findall(
            r"^\| ([NRMD]\d\d) \| ([^|\n]+) \| ([^|\n]+) \|\s*$", raw.decode("utf-8"), re.MULTILINE
        )
    }
    if list(rows) != [
        f"{name}{i:02d}" for name, n in [("N", 10), ("R", 10), ("M", 5), ("D", 5)] for i in range(1, n + 1)
    ]:
        raise ValueError(f"Expected 30 numbered items; got {len(rows)}")
    return rows


if __name__ == "__main__":
    print(FROZEN, len(corpus()))
