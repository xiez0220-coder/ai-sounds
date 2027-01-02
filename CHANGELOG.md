# 更新日志（CHANGELOG）

本文档记录当前版本相对上游基线仓库 [`xiez0220-coder/ai-sounds`](https://github.com/xiez0220-coder/ai-sounds)（commit `deb6517`，2027-01-01）的全部新增功能、实机修复与开源工程改进。

---

## 相对上游原版（`deb6517`）的核心对比

| 维度 | 上游原版（`deb6517`） | 当前版本 |
| --- | --- | --- |
| **开源协议与社区模板** | 无根目录 `LICENSE` / CI / 贡献指南 | 新增 Apache-2.0 [LICENSE](LICENSE)（明确区分模型权重协议）、GitHub Actions Windows CI、[CONTRIBUTING.md](CONTRIBUTING.md) 与 Issue/PR 模板 |
| **国内网络安装** | 仅上游 Hugging Face / PyPI / npm | `setup.ps1 -Mirror cn` / `provision.py --mirror cn` 支持清华 PyPI、npmmirror、魔搭 ModelScope 镜像加速，资源清单下载校验 SHA-256 并支持回退，包管理器不自动回退 |
| **Windows + 代理 WebRTC** | 仅绑定 `127.0.0.1`，开启 Mihomo 等 TUN 代理时 Edge 约 15 秒断连 | 修复 `aisounds/rtc.py` 多网卡与 TUN 兼容（`local_addresses()` / `host_addresses()`），实机 Edge 验证 `local_only: True` |
| **麦克风与朗读控制** | 固定系统默认麦克风，单音色、无风格/倍速切换 | 新增硬件麦克风下拉选择与实时收音电平条；支持多音色发现、6 种朗读风格、对话中热切换、0.75×–1.5× 播放倍速与音色试听 |
| **对话 LLM 后端** | 仅固定本地 `Qwen2.5-1.5B` | 默认保持 100% 离线本地 `Qwen2.5-1.5B`，新增可配置 OpenAI 兼容接口（DeepSeek / Ollama / OpenAI 等），带 Web「模型设置」弹窗与连接测试 |
| **多 Agent 生态接入** | 仅提供底层 CLI 与隔离版 DSH 示例 | 新增内置 stdio MCP 服务（`aisounds.mcp_server`）、一键接入脚本 `tools/setup-mcp.ps1`、桌面版 DSH 0.4.x 原生 Provider 与仓库/全局 `AGENTS.md` 朗读规则 |
| **文档与截图** | 10 篇早期设计稿与现行手册混放，无界面截图 | 归档 `docs/00`–`09` 至 `docs/archive/`（全站 168 条链接零失效），补充控制台双模式实机截图 |
| **测试浏览器兼容** | `tools/browser.py` 硬编码 Chrome | 自动按 `chrome -> msedge -> bundled chromium` 回退，原生支持仅安装 Edge 的 Windows 11 机器 |
| **自动化测试规模** | 601 个 Python 测试 + 71 个 Node 测试 | **725 个 Python 测试（+124）+ 71 个 Node 测试 + 12 项 PowerShell 5.1 回归** + Playwright 4 视口（`1366/1024/390/320`）全通过 |

---

## 详细变更记录

### 一、实机语音与浏览器体验修复

- **修复 Windows + Edge WebRTC 在代理 TUN 环境下的 15 秒断连**：
  - [aisounds/rtc.py](aisounds/rtc.py)：新增 `local_addresses()`（广播 `127.0.0.1` 及本机私有局域网 IPv4，排除 `198.18.0.0/15` TUN 段）与 `host_addresses()`（覆盖全部本机网卡及回环地址），解决 Edge 跨网卡向 `127.0.0.1` 发 UDP 触发 `WinError 10049` 以及 `stats().local_only` 误报 `False` 的问题。
- **麦克风选择与实时收音可视化**：
  - [web/index.html](web/index.html)、[web/app.js](web/app.js)、[web/style.css](web/style.css)：新增 `#micDevice` 麦克风设备选择器（自动记住选择并响应 `devicechange`，避免误选 VoiceMeeter 等虚拟通道）以及由 `AnalyserNode` 驱动的 `#micMeter` / `#micFill` 实时收音音量条。
- **Playwright 测试浏览器自动回退 Edge**：
  - [tools/browser.py](tools/browser.py)：优先尝试 Chrome，不可用时自动回退至 Microsoft Edge (`msedge`) 或 Playwright 内置 Chromium，支持 `AI_SOUNDS_BROWSER_CHANNEL` 覆盖。

### 二、多 Agent 生态集成与一键接入

- **标准 stdio MCP 服务**：
  - 新增 [aisounds/mcp_server.py](aisounds/mcp_server.py)（复用 `aisounds` 和已有依赖），提供 `ai_sounds_speak`（支持可选 `voice_id` 与 `style`、最多 8000 字符，按句分段且每段最多 420 字符、网关离线自动拉起一期服务、空闲 180 秒自动释放显存）、`ai_sounds_stop` 与 `ai_sounds_status`。
- **一键配置脚本（Antigravity & Codex）**：
  - 新增 [tools/setup-mcp.ps1](tools/setup-mcp.ps1)：自动解析本机仓库、运行目录与私有目录路径，零硬编码配置 `~/.gemini/config/mcp_config.json`、`~/.codex/config.toml` 及全局 `AGENTS.md` 默认朗读规则；支持 `-Target all|antigravity|codex`、`-DryRun`、`-SkipRules`、`-Remove`，严格 UTF-8 无 BOM 写入并首次自动生成 `.bak-before-ai-sounds` 备份。
- **桌面版 DeepSeek Harness（DSH 0.4.x）原生朗读接入**：
  - 新增 [integrations/dsh/desktop-provider.mjs](integrations/dsh/desktop-provider.mjs) 与 [integrations/dsh/toggle-desktop-dsh.ps1](integrations/dsh/toggle-desktop-dsh.ps1)，支持 `-Enable` / `-Disable` 一键切换并在 DSH profile 目录写入动态路径配置 `ai-sounds-desktop.json`（源码零硬编码路径）。
- **默认朗读规则与辅助脚本**：
  - 新增 [AGENTS.md](AGENTS.md)、[integrations/mcp/AGENT_RULES.md](integrations/mcp/AGENT_RULES.md) 与 [integrations/codex/speak.ps1](integrations/codex/speak.ps1)。

### 三、开源化与社区基础设施

- **协议与模型边界**：
  - 新增根目录 Apache-2.0 [LICENSE](LICENSE)，在 [README.md](README.md) 明确区分仓库自有代码与第三方模型/运行库协议。
- **国内镜像加速与严格校验**：
  - [tools/assets.json](tools/assets.json)：为 `breeze-tts-2-q6_k.gguf`、`qwen2.5-1.5b-instruct-q4_k_m.gguf`、`licenses/BreezeBlue.txt` 增加 SHA-256 与上游完全一致的 ModelScope `mirror_cn` 镜像地址。
  - [tools/provision.py](tools/provision.py) 与 [tools/setup.ps1](tools/setup.ps1)：新增 `--mirror cn` / `-Mirror cn`，同步切换清华 PyPI 与 npmmirror，仅模型等清单资源自动回退上游并校验 SHA-256。分片缓存按来源和摘要隔离。
- **持续集成与协作规范**：
  - 新增 [.github/workflows/ci.yml](.github/workflows/ci.yml)（`windows-latest`，Python 3.12 + Node 24，自动执行 `ruff check`、`ruff format --check`、`pytest`、`node --test`）。
  - 新增 [CONTRIBUTING.md](CONTRIBUTING.md)、[.github/ISSUE_TEMPLATE/bug_report.yml](.github/ISSUE_TEMPLATE/bug_report.yml)、[.github/ISSUE_TEMPLATE/feature_request.yml](.github/ISSUE_TEMPLATE/feature_request.yml) 与 [.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md)。
- **文档整理与实机截图**：
  - 将 10 篇 2026-12-31 历史设计稿（`00-original-plan.md` 至 `09-development-plan.md`）归档至 [docs/archive/](docs/archive/README.md)，同步更新 `TODO.md`、`docs/11`–`14`、`research/*.md` 及 [tools/audit_phase1.py](tools/audit_phase1.py) 引用。
  - 新增工作台实时对话与文字朗读实机截图（[docs/assets/studio-talk.png](docs/assets/studio-talk.png)、[docs/assets/studio-read.png](docs/assets/studio-read.png)）。

### 四、可配置 LLM 后端与多音色/风格管理

- **可配置 OpenAI 兼容 LLM 后端**：
  - 新增 [aisounds/llm.py](aisounds/llm.py)，配合 [aisounds/brain.py](aisounds/brain.py)、[aisounds/dialogue.py](aisounds/dialogue.py)、[aisounds/gateway.py](aisounds/gateway.py)：
    - 默认保持 100% 本地离线 `Qwen2.5-1.5B`。E01 区分本地与外部模型，并检查本机 ICE 候选、实际连接和浏览器配置。
    - 支持在 Web 控制台「模型设置」（`#llmDialog`）或通过 `AI_SOUNDS_LLM_*` 环境变量配置 OpenAI 兼容 Chat Completions 接口（内置 DeepSeek、本地 Ollama、OpenAI 快捷预设）。
    - 新增仅限本机控制台访问的 `GET /v1/llm`、`POST /v1/llm`（通话中返回 `409 session_in_use`）、`POST /v1/llm/test`；在二期 `GET /v1/health` 补充 `llm` 摘要并保持 TTS `cloud_fallback: false`。
    - 安全边界：远程模型会收到系统提示词、当前输入和最近六条消息。非回环接口要求 HTTPS。密钥按协议、主机、有效端口隔离，环境密钥不落盘。手动保存的 API Key 原子写入受单用户 NTFS ACL 保护的 `D:\AI-Sounds-Private\config\llm.json`，接口仅返回脱敏提示（如 `sk-...abcd`），日志不记录密钥与响应体，请求强制 `allow_redirects=False` 且不破坏 `dialogue.py` 无网络调用的静态审计规则。
- **多音色自动发现与 6 种朗读风格 / 倍速控制**：
  - 新增 [aisounds/voices.py](aisounds/voices.py)，联动 [aisounds/engines.py](aisounds/engines.py)、[aisounds/security.py](aisounds/security.py)、[aisounds/upstream.py](aisounds/upstream.py)、[aisounds/broker.py](aisounds/broker.py)、[aisounds/client.py](aisounds/client.py)、[aisounds/mcp_server.py](aisounds/mcp_server.py) 与 `web/`：
    - fail-closed 自动扫描私有 `voices/*.breeze` 并逐一校验 `licenses/<id>.json` 中的 `voice_sha256` 后挂载到 Breeze，运行中的引擎沿用挂载快照，文件变更待引擎重启生效。缺少有效的默认 `qinghe` 时拒绝挂载。
    - 内置 6 种受控朗读风格：`natural`（自然）、`gentle`（温柔）、`brisk`（明快）、`calm`（沉稳慢速）、`cheerful`（轻快愉悦）、`serious`（严肃克制）。
    - `POST /v1/speak`、`/v1/stream`、`/v1/dialogue`（含通话中实时 `{"type": "voice", ...}` 切换）、CLI `--style` 与 MCP `ai_sounds_speak` 全面支持音色与风格参数。
    - Web 控制台支持音色/风格选择、文字朗读 0.75×–1.5× 倍速与一键「试听」，在 `1366/1024/390/320` 四个视口及严格 CSP 下零溢出通过。

---

## 新增测试覆盖

- [tests/test_mcp_stdio.py](tests/test_mcp_stdio.py) 与 [tests/test_setup_mcp.ps1](tests/test_setup_mcp.ps1) 覆盖管道中断、长文本、鉴权失败和 Windows PowerShell 5.1 临时目录安装与卸载。
- [tests/test_mcp_and_rtc.py](tests/test_mcp_and_rtc.py)：WebRTC 本地网卡/TUN 过滤、stdio MCP 工具分发、`provision.py` 国内镜像回退逻辑。
- [tests/test_llm_config.py](tests/test_llm_config.py)：LLM URL 校验、规范化、脱敏、本地回环 Mock SSE 流式问答、密钥保留/清除、通话中 409 拒绝与鉴权隔离。
- [tests/test_voices.py](tests/test_voices.py)：音色 SHA-256 fail-closed 发现与挂载、6 种风格参数透传、`/v1/voices`、`/v1/speak`、`/v1/dialogue` 热切换、CLI `--style` 与 MCP 风格转发。

---

## 实机核验状态与说明

- **本机已核验项（Windows 11 x64，Ryzen 9 8945HX，RTX 5060 Laptop 8 GB Vulkan 1.4）**：
  - `Breeze-TTS-2.cpp v0.1.7`（`Q6_K`）实测峰值显存增量约 `+3.7 GB`，`cfg=1.0` 合成速度约 `2.43x–2.70x` 实时（RTF `0.37–0.41`，首包 `94–98 ms`），`cfg=2.0` 约 `2.19x`。
  - 无头 Edge WebRTC 实际连接与 E01 组件审计通过（`local_only: True`，`candidate_types: ('host', 'prflx')`，`external_ice_servers: False`）。
  - 全部 `725` 个 Python 单元测试（含 `tests/conftest.py` 环境隔离与 4 个外部 LLM 变量预设复测）、`71` 个 Node 单元测试、`12` 项 Windows PowerShell 5.1 回归测试、`ruff check` / `ruff format --check`、`python -m tools.ui_check`（Playwright 4 视口 × 双模式 + 一期模式）与 `tools/setup.ps1 -VerifyOnly -Mirror cn` 全部通过（0 警告、0 失败）。
- **仍待人工声学复验项（未自动宣称通过）**：
  - 原 `docs/12-phase2.md` 中要求真实耳麦与外放环境下由真人完成的 4 项声学复验（15 分钟连续双向收发、真实耳麦 90 题、真实扬声器 60 题与回声实测）仍需使用者按 [docs/10-run.md](docs/10-run.md) 中的「设备复验」向导实机完成并导出报告。

---

## 向上游提交 PR 的建议拆分

以下六个 PR 按依赖顺序合并。网关、会话、前端和共享测试夹具按功能分块提交，每一步都需独立通过导入检查、测试收集及对应回归。

1. 开源基础、许可证和基础 CI。
2. 安装工具、镜像回退和分片校验。
3. WebRTC 候选限制、麦克风和 E01 媒体审计。
4. 多音色、风格、挂载快照及网关、CLI 和前端对应改动。
5. MCP、Codex、DSH、安装脚本及 Windows PowerShell 回归任务。
6. 可配置 LLM、模型设置弹窗、环境隔离、流式协议和 E01 模型模式记录。
