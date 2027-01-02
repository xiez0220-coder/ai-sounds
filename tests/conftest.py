"""Keep model credentials and voice discovery independent of developer profiles."""

import hashlib

import pytest

from aisounds import engines, llm, security, voices
from aisounds.paths import VOICE, save_json


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    for key in (llm.ENV_PROVIDER, llm.ENV_BASE_URL, llm.ENV_MODEL, llm.ENV_API_KEY):
        monkeypatch.delenv(key, raising=False)
    private = tmp_path / "isolated"
    for name in ("config", "voices", "licenses", "tmp"):
        (private / name).mkdir(parents=True)
    for module in (llm, security, engines):
        monkeypatch.setattr(module, "CONFIG", private / "config")
    for module in (voices, engines):
        monkeypatch.setattr(module, "PRIVATE", private)
        monkeypatch.setattr(module, "VOICES", private / "voices")
    blob = b"fixture"
    (private / "voices" / f"{VOICE}.breeze").write_bytes(blob)
    save_json(private / "licenses" / f"{VOICE}.json", {"voice_sha256": hashlib.sha256(blob).hexdigest()})
