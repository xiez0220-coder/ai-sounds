"""Verified multi-voice discovery and speaking style presets."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .paths import PRIVATE, VOICE, VOICES, load_json, save_bytes
from .security import ID_RE, Problem

MAX_VOICE_BYTES = 16 * 1024**2
DEFAULT_STYLE = "natural"


@dataclass(frozen=True)
class StyleSpec:
    id: str
    label: str
    instruction: str
    cfg_scale: float


STYLES: dict[str, StyleSpec] = {
    "natural": StyleSpec("natural", "自然", "Speak clearly and naturally.", 1.0),
    "gentle": StyleSpec("gentle", "温柔", "Speak gently in a warm, relaxed voice.", 1.0),
    "brisk": StyleSpec("brisk", "明快", "Speak clearly and briskly, with short pauses.", 1.0),
    "calm": StyleSpec("calm", "沉稳慢速", "Speak slowly in a calm, steady, unhurried voice.", 1.0),
    "cheerful": StyleSpec(
        "cheerful", "轻快愉悦", "Speak cheerfully with a bright, upbeat, smiling tone.", 1.5
    ),
    "serious": StyleSpec("serious", "严肃克制", "Speak in a restrained, serious, focused tone.", 1.5),
}


def style_spec(style: str | None = None) -> StyleSpec:
    if style is None:
        return STYLES[DEFAULT_STYLE]
    if not isinstance(style, str) or style not in STYLES:
        raise Problem(422, "invalid_style")
    return STYLES[style]


def style_catalog() -> list[dict]:
    return [{"id": s.id, "label": s.label, "cfg_scale": s.cfg_scale} for s in STYLES.values()]


def cfg_value(spec: StyleSpec) -> int | float:
    return int(spec.cfg_scale) if spec.cfg_scale == int(spec.cfg_scale) else spec.cfg_scale


def default_voice_entry() -> dict:
    return {
        "voice_id": VOICE,
        "name": "清禾",
        "language": "zh-CN",
        "styles": list(STYLES),
        "synthetic": True,
        "scope": "personal-local",
    }


@dataclass(frozen=True)
class Voice:
    voice_id: str
    name: str
    language: str
    synthetic: bool
    digest: str

    def public(self):
        return {
            "voice_id": self.voice_id,
            "name": self.name,
            "language": self.language,
            "synthetic": self.synthetic,
            "styles": list(STYLES),
            "scope": "personal-local",
        }


def _scan_verified(voices_dir: Path | None = None, licenses_dir: Path | None = None):
    v_root = VOICES if voices_dir is None else Path(voices_dir)
    l_root = (PRIVATE / "licenses") if licenses_dir is None else Path(licenses_dir)
    if not v_root.is_dir() or not l_root.is_dir():
        return
    v_base = v_root.resolve()
    l_base = l_root.resolve()

    for candidate in sorted(v_root.iterdir(), key=lambda p: (p.stem != VOICE, p.name)):
        if candidate.suffix != ".breeze":
            continue
        vid = candidate.stem
        if not ID_RE.fullmatch(vid):
            continue
        if candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.parent != v_base or not resolved.is_file():
            continue

        lic = l_root / f"{vid}.json"
        if lic.is_symlink():
            continue
        try:
            lic_resolved = lic.resolve()
        except OSError:
            continue
        if lic_resolved.parent != l_base or not lic_resolved.is_file():
            continue

        try:
            if lic_resolved.stat().st_size > 65536 or not 0 < resolved.stat().st_size <= MAX_VOICE_BYTES:
                continue
            meta = load_json(lic_resolved)
            if not isinstance(meta, dict):
                continue
            expected_sha = meta.get("voice_sha256")
            if not isinstance(expected_sha, str) or len(expected_sha) != 64:
                continue
            if "voice_id" in meta and meta["voice_id"] != vid:
                continue
            with resolved.open("rb") as source:
                blob = source.read(MAX_VOICE_BYTES + 1)
            if not blob or len(blob) > MAX_VOICE_BYTES:
                continue
        except (OSError, ValueError, TypeError):
            continue

        if sha256(blob).hexdigest() != expected_sha.lower():
            continue

        raw_name = meta.get("name")
        name = (
            raw_name.strip()
            if isinstance(raw_name, str) and raw_name.strip()
            else ("清禾" if vid == VOICE else vid)
        )
        raw_lang = meta.get("language")
        language = raw_lang.strip() if isinstance(raw_lang, str) and raw_lang.strip() else "zh-CN"
        synthetic = not bool(meta.get("real_person", False))
        yield Voice(vid, name, language, synthetic, expected_sha.lower()), blob


def discover_voices(
    voices_dir: Path | None = None,
    licenses_dir: Path | None = None,
    *,
    fallback: bool = False,
) -> list[dict]:
    verified = [entry.public() for entry, _ in _scan_verified(voices_dir, licenses_dir)]
    if not verified and fallback:
        return [default_voice_entry()]
    return verified


def snapshot(dest=None, voices_dir=None, licenses_dir=None):
    """Use the very same verified bytes for metadata and native staging."""
    result = []
    for voice, blob in _scan_verified(voices_dir, licenses_dir):
        if not result and voice.voice_id != VOICE:
            return ()
        if dest is not None:
            save_bytes(dest / f"{voice.voice_id}.breeze", blob)
        result.append(voice)
    return tuple(result)


def stage_voices(
    dest_dir: Path,
    voices_dir: Path | None = None,
    licenses_dir: Path | None = None,
) -> list[str]:
    """Verify SHA-256 of all licensed voices and stage them atomically into dest_dir."""
    ids = [v.voice_id for v in snapshot(Path(dest_dir), voices_dir, licenses_dir)]
    if not ids:
        raise RuntimeError("Voice integrity check failed")
    return ids
