"""Unit tests for China mirror ordering, fallback, and isolated partial downloads."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace as NS

from tools import provision


def test_provision_mirror_url_ordering_and_fallback(monkeypatch, tmp_path):
    entry = {
        "file": "models/example.gguf",
        "url": "https://primary.example/file.gguf",
        "mirror_cn": "https://mirror.example/file.gguf",
        "size": 12,
        "sha256": "0" * 64,
    }
    assert provision.candidate_urls(entry, "default") == ["https://primary.example/file.gguf"]
    assert provision.candidate_urls(entry, "cn") == [
        "https://mirror.example/file.gguf",
        "https://primary.example/file.gguf",
    ]
    calls = []

    def fake_fetch(url, dest, size, sha):
        calls.append(url)
        if "mirror" in url:
            raise OSError("mirror down")
        return dest

    monkeypatch.setattr(provision, "fetch", fake_fetch)
    dest = tmp_path / "example.gguf"
    assert provision.fetch_with_fallback(entry, dest, "cn") == dest
    assert calls == ["https://mirror.example/file.gguf", "https://primary.example/file.gguf"]


def test_bad_mirror_parts_not_reused(monkeypatch, tmp_path):
    from tools import fetch

    good = b"good"
    calls = []

    def curl(command, **kw):
        url = command[-1]
        calls.append(url)
        Path(command[command.index("--output") + 1]).write_bytes(b"evil" if "mirror" in url else good)
        return NS(returncode=0, stdout=b"206")

    monkeypatch.setattr(fetch.sp, "run", curl)
    entry = {
        "file": "model",
        "url": "https://example.org/file",
        "mirror_cn": "https://mirror.example.org/file",
        "size": 4,
        "sha256": hashlib.sha256(good).hexdigest(),
    }
    dest = tmp_path / "model"
    assert provision.fetch_with_fallback(entry, dest, "cn") == dest
    assert calls == [entry["mirror_cn"], entry["url"]] and dest.read_bytes() == good
