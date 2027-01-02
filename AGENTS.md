# AI Sounds · Agent 朗读规则

本仓库自带本地语音 MCP 服务（`python -B -P -m aisounds.mcp_server`，`PYTHONPATH` 指向可信仓库绝对路径），提供 `ai_sounds_speak`、`ai_sounds_stop`、`ai_sounds_status` 三个工具。

当用户要求「朗读」「念出来」「语音播报」「用清禾读」或停止朗读时：

1. **优先调用 `ai_sounds_speak`**：直接通过 MCP 朗读（默认本地「清禾」音色，网关离线时会自动启动一期服务，空闲 180 秒后自动卸载显存）。
2. **不要回退到系统机械音**：不要擅自使用 Windows `System.Speech` / SAPI 或云端 TTS 替代；若 MCP 调用失败，如实向用户报告错误。
3. **停止播报**：用户要求停止时立即调用 `ai_sounds_stop`。
4. **仅朗读口语正文**：传入的 `text` 应为自然口语纯文本，跳过代码块、路径列表与长 URL。

> 跨项目全局生效配置及 Antigravity / Codex / 桌面版 DSH 接入说明见 [integrations/mcp/AGENT_RULES.md](integrations/mcp/AGENT_RULES.md)。
