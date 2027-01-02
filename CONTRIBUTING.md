# 贡献指南（Contributing）

感谢关注与参与 **AI Sounds**！本项目面向 Windows 本机部署，提供离线中文零样本朗读网关、全双工实时语音对话及多 Agent（Antigravity / Codex / Desktop DSH）接入能力。

---

## 1. 目录与数据隔离原则

本项目强制要求**代码目录、运行目录、私有目录三者完全独立**（彼此不可嵌套）：

| 目录 | 环境变量 | 默认路径 | 存放内容 | 是否入库 |
|---|---|---|---|---|
| 代码仓库 | — | 任意本机路径（如 `D:\ai sounds`） | 源码、测试、脚本、公开文档 | 是 |
| 运行目录 | `AI_SOUNDS_RUNTIME` | `D:\AI-Sounds-Runtime` | 隔离 Python/uv、引擎二进制、模型权重、缓存、隔离 DSH | 否 |
| 私有目录 | `AI_SOUNDS_PRIVATE` | `D:\AI-Sounds-Private` | `.breeze` 预编码音色、参考音频、许可副本、本机令牌与原始日志 | 否 |

代码目录主要结构：
- `aisounds/`：核心网关、MCP 服务、上游引擎管理、全双工 WebRTC/STT/话轮与后台任务。
- `web/`：本机浏览器前台（语音对话、实时电平、设备复验与导出）。
- `tools/`：环境初始化、资产核验、离线审计与压测工具。
- `integrations/`：Codex / Desktop DSH / MCP 接入脚本与规则模板。
- `tests/`：Python 与 Node.js 自动化单测（不依赖私有音色或真实声卡）。
- `docs/`：运行与验收文档（[docs/10-run.md](docs/10-run.md)–[docs/14-overnight.md](docs/14-overnight.md)，早期设计归档见 [docs/archive/README.md](docs/archive/README.md)）。

---

## 2. 开发环境搭建

先阅读 [docs/10-run.md](docs/10-run.md) 了解模型许可与硬件要求，然后在仓库根目录执行（国内网络建议加 `-Mirror cn`）：

```powershell
# 首次安装隔离 Python、依赖、引擎资产与合成测试音色
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1 -AcceptModelTerms -Mirror cn

# 已有环境仅复核完整性
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1 -VerifyOnly

# 一键接入 Antigravity / Codex 本地 MCP 与全局朗读规则（支持 -DryRun / -Remove）
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup-mcp.ps1
```

若本机未直接激活隔离环境，可直接通过 `$env:AI_SOUNDS_RUNTIME\env\speech\Scripts\python.exe` 运行检查与测试命令。

---

## 3. 提交前质量门禁

所有 PR 都会在 GitHub Actions（`windows-latest`、Python 3.12、Node.js 24）运行以下检查，请在提交前本地全部跑通：

```powershell
# 1. 代码规范与格式检查（规则见 pyproject.toml，line-length = 108）
python -B -m ruff check .
python -B -m ruff format --check .

# 2. Python 单元测试
python -B -m pytest -q -p no:cacheprovider

# 3. 前端与音频总线 Node.js 单元测试
node --test tests/assessment.mjs tests/audio_bus.cjs tests/echo.cjs tests/echo_replay.cjs
```

更多复现与离线审计步骤可参考 [docs/13-reproduce.md](docs/13-reproduce.md)。

---

## 4. 安全、隐私与合规红线

以下边界不可削弱或绕过：

1. **禁止提交任何私有资产或敏感信息**：不得将 `.breeze`、参考音频（`.wav`/`.mp3`/`.flac` 等）、模型权重（`.gguf`/`.onnx`/`.safetensors` 等）、密钥/令牌（`.env`、`*.key`、`*.token`）或个人运行日志提交到仓库；提交前请核对 `git status` 与 `git diff`。
2. **禁止新增硬编码本机路径**：路径应通过 `aisounds/paths.py`、环境变量（`AI_SOUNDS_RUNTIME` / `AI_SOUNDS_PRIVATE`）或脚本 `$PSScriptRoot` 自动解析，不得写死个人用户名目录。
3. **保持本地网络与 WebRTC 边界**：
   - 网关与推理引擎必须仅绑定本机回环（`127.0.0.1`），保留令牌鉴权、`voice_id` 白名单与管理路由屏蔽。
   - WebRTC 必须保持 `RTCPeerConnection({ iceServers: [] })`，不得引入外部 STUN/TURN 或默认云端回退。
4. **保持私有目录 ACL 边界**：`AI_SOUNDS_PRIVATE` 必须维持当前用户独占 NTFS 权限保护，不要放宽或跳过 `setup.ps1` 的 ACL 校验。
5. **遵守第三方许可**：仅借鉴无明确 LICENSE 仓库的协议思路，不得复制其源码；新增模型或依赖前需核对代码与权重双许可。

---

## 5. PR 提交流程

1. 从 `main` 切出清晰命名的功能或修复分支（如 `feat/...`、`fix/...`、`docs/...`）。
2. 保持改动聚焦、小步提交；若变更了行为、命令行参数或文档路径，请同步更新对应测试与文档链接。
3. 在 Windows 本机跑通全部质量门禁；涉及实时音频、网关或前端交互的改动请补充本机实测说明。
4. 按 [PR 模板](.github/PULL_REQUEST_TEMPLATE.md) 填写变更摘要、验证记录与自查清单后发起 Pull Request。
