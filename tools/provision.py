"""Prepare pinned local assets. python -m tools.provision [--verify-only] [--diagnostics].
Only uses entries in tools/assets.json. Does not overwrite modified files or enrol a voice.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import stat
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from aisounds.paths import PRIVATE, REPO, RUNTIME, VOICE, VOICES, load_json, verify_roots
from tools.fetch import digest, fetch


def inside(root, name):
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or "\\" in name or ":" in name or ".." in path.parts:
        raise ValueError("unsafe asset member")
    raw = root.joinpath(*path.parts)
    dest = raw.resolve()
    if dest != raw or not dest.is_relative_to(root) or dest == root:
        raise ValueError("asset path leads outside its root")
    return dest


def member(source, path, size, verify):
    existing = path.is_file()
    if verify and not existing:
        raise FileNotFoundError(path)
    if size < 0 or size > 1300 * 1024**2:
        raise ValueError("invalid member size")
    if existing:
        if size != path.stat().st_size or digest(path) != hashlib.file_digest(source, "sha256").hexdigest():
            raise ValueError("different file, will not overwrite: " + path.name)
        return
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix="asset-", suffix=".part", delete=False
        ) as dst:
            tmp = Path(dst.name)
            while block := source.read(1024 * 1024):
                dst.write(block)
            if dst.tell() != size:
                raise ValueError("truncated asset")
        if os.name == "nt":
            tmp.rename(path)
        else:
            os.link(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def unpack(archive, root, verify):
    count = 0
    if archive.suffix == ".zip":
        with ZipFile(archive) as z:
            for data in z.infolist():
                if data.is_dir():
                    continue
                if stat.S_ISLNK(data.external_attr >> 16):
                    raise ValueError("archive link")
                with z.open(data) as src:
                    member(src, inside(root, data.filename), data.file_size, verify)
                count += 1
    elif archive.name.endswith(".tar.bz2"):
        with tarfile.open(archive, mode="r|bz2") as z:
            for info in z:
                if info.isdir():
                    continue
                if not info.isfile():
                    raise ValueError("archive link or special file")
                with z.extractfile(info) as src:
                    member(src, inside(root, info.name), info.size, verify)
                count += 1
    else:
        raise ValueError("unsupported asset type")
    if not count:
        raise ValueError("empty asset")
    return count


def candidate_urls(entry, mirror="default"):
    """Return ordered HTTPS URLs for an asset entry (mirror first if requested, then primary)."""
    urls = []
    if mirror == "cn" and entry.get("mirror_cn"):
        urls.append(entry["mirror_cn"])
    urls.append(entry["url"])
    return urls


def fetch_with_fallback(entry, dest, mirror="default"):
    last_error = None
    for idx, url in enumerate(candidate_urls(entry, mirror)):
        try:
            return fetch(url, dest, entry["size"], entry["sha256"])
        except (OSError, ValueError) as exc:
            last_error = exc
            if idx + 1 < len(candidate_urls(entry, mirror)):
                print(
                    f"Mirror failed for {dest.name} ({type(exc).__name__}), falling back to primary",
                    flush=True,
                )
    raise last_error


def provision(verify=False, diagnostics=False, mirror="default"):
    verify_roots(create=not verify)
    entries = load_json(REPO / "tools/assets.json")
    files = unpacked = 0
    for a in entries:
        if a.get("diagnostic") and not diagnostics:
            continue
        root = PRIVATE if a.get("private") else RUNTIME
        p = inside(root, a["file"])
        if verify:
            if not p.is_file():
                raise FileNotFoundError(p)
            if p.stat().st_size != a["size"] or digest(p) != a["sha256"]:
                raise ValueError("Asset mismatch: " + p.name)
        else:
            fetch_with_fallback(a, p, mirror)
        files += 1
        if a.get("extract"):
            unpacked += unpack(p, inside(root, a["extract"]), verify)
    voice = VOICES / (VOICE + ".breeze")
    if voice.exists():
        license_file = load_json(PRIVATE / "licenses" / (VOICE + ".json"))
        if digest(voice) != license_file["voice_sha256"]:
            raise ValueError("Voice mismatch")
        print("Verified voice", VOICE)
    print("Assets", files, "extracted files", unpacked, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--diagnostics", action="store_true")
    ap.add_argument("--mirror", choices=["default", "cn"], default="default")
    args = ap.parse_args()
    provision(args.verify_only, args.diagnostics, args.mirror)
