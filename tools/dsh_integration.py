"""A real headless DSH answer and one-shot registry read-aloud test, local models only.
python -m tools.dsh_integration. Result: private checks/dsh-e2e-*/result.json and answer.wav.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from datetime import datetime

from aisounds import dsh
from aisounds.engines import Engine
from aisounds.paths import CHECKS, save_bytes, save_json
from aisounds.sound import at_16k, metrics, wav
from tools.harness import Harness


async def run_agent(llm, folder):
    # No filesystem, shell, web or subagent tools are enabled for this fixed question.
    settings = {
        "apiKeyEnv": "AI_SOUNDS_LLM_KEY",
        "displayName": "AI Sounds Local",
        "api": "openai-completions",
        "baseURL": llm.http + "/v1",
        "models": [{"id": "local", "input": ["text"], "contextWindow": 16384, "maxTokens": 90}],
        "timeoutMs": 30000,
    }
    disabled = [
        "llm-deepseek",
        "llm-deepseek-account",
        "tool-plugin-manager",
        "tool-fs",
        "tool-fs-search",
        "tool-pwsh",
        "tool-bash",
        "tool-jobs",
        "tool-web",
        "tool-skill",
        "tool-todo",
        "tool-goal",
        "tool-subagent",
        "tool-subagent-control",
        "tool-subagent-fork",
        "tool-agent-team",
        "session-title-llm",
        "upstream-skills",
        "session-telemetry-otel",
        "web-search-deepseek",
        "web-deepseek-api",
        "web-fetch-http",
        "remote-access",
        "assistant-marketplace",
    ]
    default = (
        await asyncio.to_thread(
            subprocess.check_output,
            [dsh.NODE, dsh.CLI, "--profile", "headless", "--dump-default-config"],
            env=dsh.environment(),
            cwd=dsh.HOME / "work",
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    ).decode("utf8")
    ids = set(re.findall("^- id: ([a-z0-9-]+)$", default, re.MULTILINE))
    patch = [{"id": k, "disabled": True} for k in disabled if k in ids]
    patch.extend(
        [
            {"id": "agent-default-model", "config": {"provider": "local-voice", "model": "local"}},
            {"id": "llm-pi-ai", "config": {"providers": {"local-voice": settings}}},
        ]
    )
    path = folder / "agent.yml"
    save_json(path, patch)
    env = dsh.environment()
    env["AI_SOUNDS_LLM_KEY"] = llm.key
    command = [
        dsh.NODE,
        dsh.CLI,
        "--profile",
        "headless",
        "--patch",
        path,
        "--permission-mode",
        "read-only",
        "--approval-policy",
        "never",
        "-",
    ]
    p = await asyncio.create_subprocess_exec(
        *map(str, command),
        cwd=dsh.HOME / "work",
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        raw = "请用一句简短中文回答，不调用工具。三加五等于多少？只回复完整的一句话。"
        out, err = await asyncio.wait_for(p.communicate((raw + "\n").encode()), 70)
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()
    diagnostic = err.replace(llm.key.encode(), b"[masked]")
    save_bytes(folder / "host.txt", diagnostic)
    if p.returncode or not out.strip():
        raise RuntimeError(f"DSH answer missing ({p.returncode})")
    answer = out.decode("utf-8-sig").strip()
    if len(answer) > 150 or not any(x in answer for x in "八8"):
        raise ValueError("Check local model reply")
    if llm.key in answer:
        raise ValueError("Unexpected answer")
    return answer


async def main():
    tag = datetime.now().strftime("dsh-e2e-%Y%m%d-%H%M%S")
    print(tag, flush=True)
    folder = CHECKS / tag
    folder.mkdir()
    dsh.prepare()
    async with Harness(tag) as h:
        llm = Engine("llm", tag, context_size=16384)
        try:
            await llm.start(h.http)
            answer = await run_agent(llm, folder)
            print("Local DSH answer", answer, flush=True)
            data, pcm = await dsh.render(answer, h.port)
            report = metrics(pcm)
            save_bytes(folder / "answer.wav", wav(pcm))
            stopped, _ = await dsh.render(
                "这是一条很长的回复，用于确认取消仍然有效。" * 5, h.port, abort=True
            )
            assert stopped["stopped"] and not stopped["late"] and report["signal_ok"]
            from aisounds.recognition import FinalRecognizer

            transcript = FinalRecognizer()(at_16k(pcm))
            ok = any(x in transcript for x in "八8")
            result = {
                "version": dsh.VERSION,
                "agent": answer,
                "transcript": transcript,
                "audio": report,
                "registry": data,
                "cancel": stopped,
                "passed": ok,
            }
            save_json(folder / "result.json", result)
            print(result)
            assert ok
        finally:
            await llm.stop()


if __name__ == "__main__":
    asyncio.run(main())
