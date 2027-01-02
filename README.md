# AI Sounds

AI Sounds 在 Windows 上提供中文朗读和可打断的语音对话。浏览器、Codex 和隔离版 DeepSeek Harness（DSH）共用本机语音网关。语音识别与合成始终在本机运行，可单独朗读。回答默认由本机模型生成。显式启用远程模型后，系统提示词、当前输入和最近六条消息会发送至所配置的接口。

[使用手册](docs/10-run.md) · [多 Agent 接入与朗读规则](integrations/mcp/AGENT_RULES.md) · [更新日志](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [工程验收](docs/14-overnight.md) · [任务清单](TODO.md) · [复现命令](docs/13-reproduce.md)

## 界面预览

| 实时语音对话 | 文字朗读与风格/倍速试听 |
| --- | --- |
| ![AI Sounds 实时语音对话工作台](docs/assets/studio-talk.png) | ![AI Sounds 文字朗读工作台](docs/assets/studio-read.png) |

## 第一次安装

准备 Windows x64、支持 Vulkan 的显卡驱动、Git、可运行 `python -m pip` 的 Python、`curl.exe`、Node.js 和 npm，以及 Chrome。使用有仓库访问权限的 GitHub 账号克隆。

```powershell
git clone https://github.com/xiez0220-coder/ai-sounds.git
Set-Location .\ai-sounds
```

先读[模型条款](https://huggingface.co/BreezeBlue/Breeze-TTS-2/blob/main/LICENSE)、[资源清单](tools/assets.json)和[安装说明](docs/10-run.md)。确认有权使用后，在项目根目录运行以下命令。安装程序会联网下载引擎和模型，并在本机生成测试音色「清禾」。本项目按个人非商业测试用途配置。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1 -AcceptModelTerms
```

- 安装成功会显示 `AI Sounds is ready`。国内网络下载较慢时可追加 `-Mirror cn`（通过清华 PyPI、npmmirror 与魔搭镜像加速，清单中的模型资源校验 SHA-256，镜像失败时回退上游。PyPI 与 npm 镜像失败时请去掉该选项重试）。无需 DSH 时可追加 `-SkipDsh`。已有环境只做离线检查时，将 `-AcceptModelTerms` 换成 `-VerifyOnly`。
- 如需让 **Antigravity** 或 **Codex** 自动接入本机语音朗读 MCP 与默认朗读规则，安装完成后执行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\setup-mcp.ps1 -Target all
```
- 默认把引擎、模型和依赖放在 `D:\AI-Sounds-Runtime`，把音色、凭据、日志和验收原件放在 `D:\AI-Sounds-Private`。这两处均未上传。新克隆的仓库不包含原机试听样本。
- 没有 D 盘时，在安装前用 `AI_SOUNDS_RUNTIME` 和 `AI_SOUNDS_PRIVATE` 指定两个独立的本地目录，均须位于仓库外。若只在当前 PowerShell 会话中设置变量，请在同一窗口运行启动和停止脚本。

## 日常使用

安装后，在本机项目根目录双击对应文件。只想听朗读时，无需授予麦克风权限。

| 操作 | 启动文件 | 使用方法 |
| --- | --- | --- |
| 文字朗读 | [仅启动朗读.cmd](仅启动朗读.cmd) | 粘贴文字，点「合成朗读」。支持暂停、重播和下载 WAV |
| 语音对话 | [启动语音对话.cmd](启动语音对话.cmd) | 戴好耳麦，点「开始对话」才会请求麦克风。就绪后可以直接插话 |
| 检查设备或样本 | [实机复验.cmd](实机复验.cmd) | 打开菜单，可启动工作台、检查本地样本或核对导出的报告 |
| 关闭服务 | [停止语音服务.cmd](停止语音服务.cmd) | 回收网关和推理进程。只关页面会结束当前通话，网关仍可接收请求 |

网关仅供本机使用，请勿转发端口或分享带连接码的地址。切换启动模式会中断当前请求。朗读前请把关键数字、单位、否定词写成普通文本，预处理会跳过反引号内的行内代码和代码块。

## 当前进度

截至 2027 年 1 月 1 日，主线 **23/27 项完成工程核验**。六个可选任务尚未启动。

| 阶段 | 进度 | 已核验结果与限制 |
| --- | --- | --- |
| [一期 · 本地朗读](docs/11-phase1.md) | 15/15 | 90 次合成均成功。助手按三项量表判定 28/30 可用，真人逐条试听 30/30 通过。两轮双端并发测试均无归属错误 |
| [二期 · 实时对话](docs/12-phase2.md) | 8/12 | 已验证合成输入与静音浏览器下的问答、打断和恢复。耳麦与外放模拟各有 2/20 次短附和误停。真实连续收发、打断、回声与延迟四项仍待实测 |

[夜间工程摘要](docs/validation/summary.json)保留真人试听之前的快照。后续试听只核验播放听感，未进行麦克风和扬声器实机验收。

## 技术与目录

- `aisounds/` 实现本机网关、音频调度、文本处理、多音色/风格管理（`voices.py`）、可配置 LLM 后端（`llm.py`）和实时对话。朗读使用 Breeze-TTS-2.cpp v0.1.7（Vulkan、Q6_K），支持 6 种受控朗读风格与多 `.breeze` 私有音色校验挂载，输出 24 kHz 单声道音频，由网关负责空闲卸载。
- `web/` 提供浏览器工作台，通过 WebRTC 和 Opus 传输音频，支持硬件麦克风选择、实时收音条、音色/风格切换、朗读倍速、音色试听以及顶部「模型设置」弹窗（默认本地 Qwen2.5 1.5B，可按需切换 DeepSeek / Ollama / OpenAI 等兼容接口）。识别使用 CPU 上的 Zipformer 和 SenseVoice，话轮检测使用 LiveKit v1-mini。
- `integrations/mcp/`、`integrations/codex/`、`integrations/dsh/` 包含 Antigravity/Codex 共用的本地 stdio MCP 服务（使用可信仓库 `PYTHONPATH` 和 `python -B -P -m aisounds.mcp_server`）、一键接入脚本 [tools/setup-mcp.ps1](tools/setup-mcp.ps1)、全局朗读规则指南（[AGENT_RULES.md](integrations/mcp/AGENT_RULES.md)）、隔离版 DSH 0.4.0-rc.2 与桌面版 DSH 0.4.x 一键接入脚本。仓库根目录已内置 [AGENTS.md](AGENTS.md)。Codex 与 DSH 的底层调用示例见[命令索引](docs/13-reproduce.md)。
- `tools/`、`tests/` 和 `templates/` 包含安装、验证工具、自动测试、[30 句固定语料](templates/eval-corpus-30.md)与[双工场景](templates/duplex-cases.json)。
- `docs/` 和 `research/` 保存现行手册、验收记录与脱敏结果；早期设计方案与原验收标准已归档至 [docs/archive/](docs/archive/README.md)（含[初期方案](docs/archive/00-original-plan.md)与[原验收标准](docs/archive/09-development-plan.md)）。相对上游原版的完整改进记录见 [CHANGELOG.md](CHANGELOG.md)。

## 运行自动测试

安装后在项目根目录执行。下例使用默认路径和隔离版 Node.js。跳过 DSH 安装时将 `$Node` 改为本机 Node.js 24 的可执行文件路径。单元测试无需启动工作台或接通麦克风。

```powershell
$Rt = if ($env:AI_SOUNDS_RUNTIME) { $env:AI_SOUNDS_RUNTIME } else { 'D:\AI-Sounds-Runtime' }
$Py = "$Rt\env\speech\Scripts\python.exe"
$Node = "$Rt\engines\dsh-0.4\node_modules\node-win-x64\bin\node.exe"
$env:PYTHONUTF8 = '1'
& $Py -B -m pytest -q -p no:cacheprovider
& $Node --test tests/assessment.mjs tests/audio_bus.cjs tests/echo.cjs tests/echo_replay.cjs
```

更多静态检查和批次复核见[复现命令](docs/13-reproduce.md)。历史批次重算需要原机私有目录，提交代码前请检查暂存区，避免提交音频、权重、凭据和个人配置。

## 许可证说明

本仓库自有代码与文档采用 [Apache-2.0 许可证](LICENSE)。**该许可证不覆盖下载的第三方运行组件与模型权重**：

- `Breeze-TTS-2` 权重受 [BreezeBlue Research and Non-Commercial License](https://huggingface.co/BreezeBlue/Breeze-TTS-2/blob/main/LICENSE) 约束（仅限研究与非商业用途）；
- `Breeze-TTS-2.cpp`、`Qwen2.5-1.5B-Instruct`、`sherpa-onnx`、`llama.cpp` 等均按各自上游许可证使用；
- 私有音色文件与参考音频不随仓库分发，使用者须自行确保音色素材合法授权。
