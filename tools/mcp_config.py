"""Edit only managed MCP entries, validating all outputs before replacing any file."""

import argparse
import json
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

BEGIN = "# --- ai-sounds-mcp-begin ---"
END = "# --- ai-sounds-mcp-end ---"
MARKER = "AI_SOUNDS_MCP_MANAGED"


def codex(raw, entry, remove):
    parsed = tomllib.loads(raw)
    servers = parsed.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise TypeError("invalid mcp_servers")
    managed = re.compile(r"(?ms)^" + re.escape(BEGIN) + r"\r?\n.*?^" + re.escape(END) + r"(?:\r?\n|\Z)")
    matches = list(managed.finditer(raw))
    if len(matches) > 1:
        raise ValueError("ambiguous MCP markers")
    if not matches and remove:
        return raw
    if matches:
        if "ai_sounds" not in servers:
            raise ValueError("invalid MCP markers")
        del servers["ai_sounds"]
        if not servers:
            parsed.pop("mcp_servers")
    elif "ai_sounds" in servers:
        raise ValueError("unmanaged ai_sounds table, migrate it manually")
    base = managed.sub("", raw)
    other = tomllib.loads(base)
    if other.get("mcp_servers") == {} and matches:
        other.pop("mcp_servers")
    if other != parsed:
        raise ValueError("managed block contains unrelated TOML")
    if remove:
        return base

    def quote(value):
        return json.dumps(value, ensure_ascii=False)

    block = [
        BEGIN,
        "[mcp_servers.ai_sounds]",
        "command = " + quote(entry["command"]),
        "cwd = " + quote(entry["cwd"]),
        "args = " + quote(entry["args"]),
        "startup_timeout_sec = 30",
        "",
        "[mcp_servers.ai_sounds.env]",
    ]
    block.extend(f"{key} = {quote(value)}" for key, value in entry["env"].items())
    out = base + ("\r\n" if base and not base.endswith("\n") else "") + "\r\n".join([*block, END, ""])
    parsed.setdefault("mcp_servers", {})["ai_sounds"] = dict(entry, startup_timeout_sec=30)
    if tomllib.loads(out) != parsed:
        raise ValueError("unexpected change to TOML")
    return out


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def antigravity(raw, entry, remove):
    doc = json.loads(raw, object_pairs_hook=unique) if raw.strip() else {}
    if not isinstance(doc, dict) or not isinstance(doc.get("mcpServers", {}), dict):
        raise TypeError("invalid MCP document")
    servers = doc.setdefault("mcpServers", {})
    old = servers.get("ai-sounds")
    managed = isinstance(old, dict) and isinstance(old.get("env"), dict) and old["env"].get(MARKER) == "1"
    if remove:
        if not managed:
            return raw
        del servers["ai-sounds"]
    else:
        if "ai-sounds" in servers and not managed:
            # Upgrade only the exact registration produced by the previous installer.
            legacy_env = {k: v for k, v in entry["env"].items() if k != MARKER}
            legacy = {
                "command": entry["command"],
                "args": [x for x in entry["args"] if x != "-P"],
                "env": legacy_env,
            }
            if old != legacy:
                raise ValueError("unmanaged ai-sounds entry, migrate it manually")
        servers["ai-sounds"] = entry
    return json.dumps(doc, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def replace(path, original, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            if (path.read_bytes() if path.exists() else None) != original:
                raise ValueError("configuration changed during setup")
            if original is not None:
                backup = path.with_name(path.name + ".bak-before-ai-sounds")
                if not backup.exists():
                    with backup.open("xb") as dest:
                        dest.write(original)
            tmp.replace(path)
        finally:
            stream.close()
            tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    for name in ("home", "runtime", "private"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("codex", "antigravity", "remove", "dry-run"):
        parser.add_argument("--" + name, action="store_true")
    args = parser.parse_args()
    repo = str(Path(__file__).resolve().parents[1])
    if os.pathsep in repo:
        raise ValueError("repository path contains Python search path separator")
    entry = {
        "command": sys.executable,
        "cwd": repo,
        "args": ["-B", "-P", "-m", "aisounds.mcp_server", "--client", "codex"],
        "env": {
            "PYTHONPATH": repo,
            "PYTHONUTF8": "1",
            "AI_SOUNDS_RUNTIME": str(args.runtime),
            "AI_SOUNDS_PRIVATE": str(args.private),
            MARKER: "1",
        },
    }
    changes = []
    for enabled, rel, render in (
        (args.codex, ".codex/config.toml", codex),
        (args.antigravity, ".gemini/config/mcp_config.json", antigravity),
    ):
        if not enabled:
            continue
        path = args.home / rel
        original = path.read_bytes() if path.exists() else None
        raw = (original or b"").decode("utf-8-sig")
        content = render(raw, entry, args.remove)
        if raw != content:
            changes.append((path, original, content))
    for path, original, content in changes:
        if not args.dry_run:
            replace(path, original, content)
        print("[DryRun]" if args.dry_run else "[OK]", path)


if __name__ == "__main__":
    main()
