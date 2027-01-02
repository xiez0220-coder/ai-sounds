"""Fetch a public, immutable HTTPS artifact with parallel range requests and verification.

python tools/fetch.py URL DESTINATION SIZE SHA256 [--workers 6]
Produces DESTINATION after size and SHA256 match. Re-run to resume; see docs/10-run.md.
"""

import argparse
import concurrent.futures
import hashlib
import os
import re
import subprocess as sp
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(url, dest, size, sha, workers=6, block=16 * 1024 * 1024):
    if not re.fullmatch(r"[a-f0-9]{64}", sha) or urlparse(url).scheme != "https" or size <= 0:
        raise ValueError("Require HTTPS, size and upstream SHA256")
    dest = Path(dest).resolve()
    if dest.is_file():
        if dest.stat().st_size == size and digest(dest) == sha:
            print("Verified existing", dest.name, flush=True)
            return dest
        raise FileExistsError("Refusing to overwrite a different file: " + str(dest))
    source = hashlib.sha256(url.encode()).hexdigest()[:16]
    parts = dest.parent / (".parts-" + sha + "-" + source)
    parts.mkdir(exist_ok=True, parents=True)
    proxy = os.getenv("HTTPS_PROXY") or urllib.request.getproxies().get("https")
    cmd = [
        "curl.exe" if os.name == "nt" else "curl",
        "-q",
        "-fsSL",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--connect-timeout",
        "15",
        "--max-time",
        "360",
        "--speed-limit",
        "4096",
        "--speed-time",
        "45",
    ]
    if proxy:
        cmd += ["--proxy", proxy]
    starts = list(range(0, size, block))

    def part(offset):
        file = parts / str(offset)
        length = min(size - offset, block)
        if file.is_file() and file.stat().st_size == length:
            return file
        tmp = file.with_suffix(".part")
        for n in range(7):
            res = sp.run(
                cmd
                + [
                    "--range",
                    f"{offset}-{offset + length - 1}",
                    "--max-filesize",
                    str(length),
                    "-w",
                    "%{response_code}",
                    "--output",
                    str(tmp),
                    "--",
                    url,
                ],
                capture_output=True,
                check=False,
                creationflags=getattr(sp, "CREATE_NO_WINDOW", 0),
            )
            if (
                res.returncode == 0
                and (res.stdout == b"206" or (length == size and res.stdout == b"200"))
                and tmp.stat().st_size == length
            ):
                tmp.replace(file)
                return file
            print(
                f"{dest.name} retry {n + 1} offset {offset} curl={res.returncode} http={res.stdout!r}",
                flush=True,
            )
            time.sleep(min(2**n, 20))
        raise OSError(f"Could not download range at {offset}")

    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(part, i) for i in starts]
        try:
            for n, f in enumerate(concurrent.futures.as_completed(futures), 1):
                f.result()
                if n == 1 or n % 6 == 0 or n == len(futures):
                    print(
                        f"{dest.name} {n}/{len(starts)} parts. Time {time.monotonic() - start:.1f}s",
                        flush=True,
                    )
        except BaseException:
            for f in futures:
                f.cancel()
            raise
    h = hashlib.sha256()
    tmp = parts / "combined.part"
    with tmp.open("wb") as out:
        for offset in starts:
            with (parts / str(offset)).open("rb") as src:
                while buf := src.read(1024 * 1024):
                    h.update(buf)
                    out.write(buf)
    if h.hexdigest() != sha or tmp.stat().st_size != size:
        tmp.unlink(missing_ok=True)
        for offset in starts:
            (parts / str(offset)).unlink(missing_ok=True)
        raise ValueError("Integrity check failed: " + dest.name)
    tmp.rename(dest)
    for offset in starts:
        (parts / str(offset)).unlink()
    if not any(parts.iterdir()):
        parts.rmdir()
    print("Verified", dest.name, sha, flush=True)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("dest")
    parser.add_argument("size", type=int)
    parser.add_argument("sha")
    parser.add_argument("--workers", type=int, choices=range(1, 13), default=6)
    parser.add_argument("--block", type=int, default=16, help="MiB for each segment")
    a = parser.parse_args()
    fetch(a.url, a.dest, a.size, a.sha.lower(), a.workers, a.block * 1024 * 1024)
