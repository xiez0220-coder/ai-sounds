# 多 Agent 接入与默认朗读规则（Antigravity / Codex / 桌面版 DSH）

本项目内置标准 stdio MCP 服务（`aisounds.mcp_server`），暴露三个本地工具：

- `ai_sounds_speak`：将中文/英文口语文本通过本机音色（默认「清禾」）合成并播放，支持可选 `voice_id` 与 `style`（`natural` / `gentle` / `brisk` / `calm` / `cheerful` / `serious`），网关未启动时自动拉起一期服务，每次输入最多 8000 字符，过滤后按句切为不超过 420 字符的片段，同一进程仅允许一个朗读任务，空闲 180 秒自动卸载显存。
- `ai_sounds_stop`：立即中断当前播放并取消在途合成。
- `ai_sounds_status`：查询本机网关、可用音色/风格与模型加载状态。

> **重要提醒（Codex 用户必看）**：Codex 客户端界面上自带的「朗读」按钮走的是 OpenAI 官方内置语音，**不经过 MCP**。要使用本机「清禾」朗读，请在对话框里让 Codex 朗读，并按下方配置全局 `AGENTS.md` 规则（否则 Codex 未点名工具时可能会自己去调 Windows 系统机械音 `System.Speech`）。

---

## 0. 一键自动配置（推荐）

安装完 AI Sounds 后，在项目根目录运行一键脚本即可自动配置 Antigravity / Codex 的 MCP 服务与全局 `AGENTS.md` 朗读规则（零硬编码路径，首次修改前自动备份为 `.bak-before-ai-sounds`）：

```powershell
# 同时接入 Antigravity 与 Codex（含全局 AGENTS.md 规则）
powershell -NoProfile -ExecutionPolicy Bypass -File ".\tools\setup-mcp.ps1" -Target all

# 先预览将修改的文件（不写入）
powershell -NoProfile -ExecutionPolicy Bypass -File ".\tools\setup-mcp.ps1" -Target all -DryRun

# 仅接入某一个客户端，或跳过全局 AGENTS.md
powershell -NoProfile -ExecutionPolicy Bypass -File ".\tools\setup-mcp.ps1" -Target codex -SkipRules

# 一键卸载清理
powershell -NoProfile -ExecutionPolicy Bypass -File ".\tools\setup-mcp.ps1" -Target all -Remove
```

安装与卸载使用隔离的 Python 3.12 校验 TOML 和 JSON。安装遇到未托管的同名配置会停止，请先备份并手动迁移。卸载只移除带托管标记的条目。旧版脚本生成且完全匹配的 Antigravity 条目可在安装时升级。

手动配置时请将 `<REPO>` 替换为可信仓库绝对路径，`PYTHONPATH` 与 `cwd` 使用同一路径。保留 `-P`，避免跨项目启动时导入工作目录里的同名模块。

---

## 1. 接入 Antigravity（MCP）

在 `~/.gemini/config/mcp_config.json` 的 `mcpServers` 中加入（按实际安装路径修改 `D:\...`）：

```json
{
  "mcpServers": {
    "ai-sounds": {
      "command": "D:\\AI-Sounds-Runtime\\env\\speech\\Scripts\\python.exe",
      "cwd": "<REPO>",
      "args": ["-B", "-P", "-m", "aisounds.mcp_server", "--client", "codex"],
      "env": {
        "PYTHONPATH": "<REPO>",
        "PYTHONUTF8": "1",
        "AI_SOUNDS_RUNTIME": "D:\\AI-Sounds-Runtime",
        "AI_SOUNDS_PRIVATE": "D:\\AI-Sounds-Private"
      }
    }
  }
}
```

保存后重载窗口或新开对话生效。

---

## 2. 接入 Codex（MCP + 可选脚本）

在 `~/.codex/config.toml` 中加入：

```toml
[mcp_servers.ai_sounds]
command = 'D:\AI-Sounds-Runtime\env\speech\Scripts\python.exe'
cwd = '<REPO>'
args = ["-B", "-P", "-m", "aisounds.mcp_server", "--client", "codex"]
startup_timeout_sec = 30

[mcp_servers.ai_sounds.env]
PYTHONPATH = '<REPO>'
PYTHONUTF8 = "1"
AI_SOUNDS_RUNTIME = 'D:\AI-Sounds-Runtime'
AI_SOUNDS_PRIVATE = 'D:\AI-Sounds-Private'
```

保存后重启 Codex 生效。若只想在终端/脚本中临时调用，也可使用 [integrations/codex/speak.ps1](../codex/speak.ps1)。

---

## 3. 配置全局默认朗读规则（推荐）

只配置 MCP 时，Agent 平时可能不会主动优先选用它。建议把下面这段规则写入：

- **Codex 全局规则**：`~/.codex/AGENTS.md`
- **Antigravity 全局规则**：`~/.gemini/config/AGENTS.md`
- （本仓库根目录已内置 [AGENTS.md](../../AGENTS.md)，在仓库内打开时默认生效）

可直接复制以下内容：

```markdown
# 本地语音朗读规则（AI Sounds）

当用户要求「朗读」「念出来」「语音播报」「用清禾读」或停止朗读时，遵循以下规则：

1. **优先调用本地 MCP 工具**：使用 `ai_sounds_speak` 进行本地语音合成与播放（默认使用「清禾」音色，网关未启动时会自动拉起，空闲 180 秒后自动释放显存）。
2. **禁止擅自回退**：不要自行调用 Windows `System.Speech` / SAPI 机械音、PowerShell 语音或云端 TTS 替代；若 `ai_sounds_speak` 报错，直接告知用户错误原因。
3. **停止朗读**：当用户说「停」「别念了」「停止朗读」时，立即调用 `ai_sounds_stop`。
4. **朗读内容提炼**：送入 `ai_sounds_speak` 的文本保持口语化纯文本，跳过代码块、长链接与原始日志。
```

---

## 4. 接入桌面版 DeepSeek Harness（DSH 0.4.x）

桌面版 DSH 0.4.x（含 `@deepseek-ai/dsh-read-aloud-bundle`）支持原生本地 Provider，接入后可直接点击 DSH 消息上的朗读按钮使用本地「清禾」（离线时自动拉起一期网关）。

启用（自动备份原 `cordis.patch.yml`）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\integrations\dsh\toggle-desktop-dsh.ps1" -Enable
```

一键切回 DeepSeek 默认云端朗读：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\integrations\dsh\toggle-desktop-dsh.ps1" -Disable
```

切换后重启桌面版 DSH 生效。
