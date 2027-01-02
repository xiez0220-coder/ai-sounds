# AI Sounds 初期路线与技术调研

以下保留 2026-12-31 的选型背景、估时与来源索引。旧硬件、显存预算、候选引擎和社区命令以当时的调研记录为准。当前安装、运行和验收结果见[项目首页](../../README.md)。例如，现用版本由网关管理空闲卸载。

**开发入口**　[可行性评估（12-31 重评）](08-feasibility.md) · [开发规划与验收](09-development-plan.md) · [待办表（27 项 / 83h）](../../TODO.md) · [Excel 进度表](../AI-Sounds-Tasks.xlsx) · [2026 TTS 16 模型横向调研](../../research/tts-landscape-hewkick-2026.md)

> **2026-12-31 重评更新**：结合 16 个主流 TTS 模型横向对比与“少造轮子”原则，一期首选落地引擎由 `GPT-SoVITS v2ProPlus` 调整为预编译纯 C++ 的 **`Breeze-TTS-2.cpp`（v0.1.7 Windows Vulkan，默认主测 `Q6_K`，按需对照 `Q8_0` / 保底 `Q4_K`）**，**首批三句试听从 14 小时压至 5 小时（A01–B03），一期净工时从 58 小时压至 29 小时**。同系多语种/特殊音色核心备选升级为 **`GPT-SoVITS v5`（`turbo`/`dev`，代码 MIT，权重许可须启用前另核）**。
> [Excel 进度表](../AI-Sounds-Tasks.xlsx) 与 [30 句固定评测语料](../../templates/eval-corpus-30.md) 已同步更新为 2026-12-31 重评基线（27 项主线 / 83h + 6 项可选 / 35h）。

面向多 Agent 的本地多引擎音色与分阶段语音底座

> DSH 只是接入端之一；核心语音能力不绑定任何单一 Agent。
> **项目定位**：个人非商用，未来可能公开项目仓库（代码与文档）。
> **两阶段推进**：第一阶段构建多 Agent 共享的本地 TTS 底座（不要求全双工），第二阶段再叠加可打断全双工语音前台。
> **音色隔离策略**：当前本地私有自用阶段可灵活试用非商用音色（严格隔离在仓库外 `D:\AI-Sounds-Private` / `.gitignore`）；未来公开发布前切换为明确可公开的音色或自捏原创 AI 声线。
> **工程原则（少造轮子）**：优先调研并复用成熟的开源社区方案（引擎、服务端、客户端插件/适配层、全双工框架），仅在社区方案缺失、不兼容或存在许可冲突时才编写最薄的胶水/适配层。

- 建立日期：2026-12-30（2026-12-31 完成 16 模型横向重评）

### 2026-12-31 计划路线

| 层 | 阶段 | 选定方案 | 说明 |
|---|---|---|---|
| 说话 TTS（一期首选） | 第一阶段 | **`Breeze-TTS-2.cpp`**（v0.1.7 Windows Vulkan，默认 **`Q6_K`**；按需 `Q8_0`/`Q4_K`） | 69.5 MB 单体 C++ 零 Python 依赖；原生 24 kHz PCM16 + 流式 HTTP/WS + `cancel` + `--idle-unload` + 内置 Voice Design；`Q6_K` 2.9 GB 上游参考显存 ~3.5 GB（非本机承诺）；仅中英、权重限非商用 [S-21][S-22] |
| 说话 TTS（核心备选） | 按需（X01） | **`GPT-SoVITS v5`**（`turbo`/`dev`，`cuda_graph_accel_v5`） | 第三方评测报显存 ≤3.5 GB、`turbo` RTF ~0.13；代码 MIT（**权重许可须启用前另核，勿等同可商用权重**）；支持中英日韩粤与二次元/尖锐音色 [S-21][S-22] |
| 商用/端侧观察项 | 按需（X04） | **`VoxCPM2`**（2B，**代码与权重双 Apache-2.0**）/ **`ZONOS3-Mini`**（0.1B 激活，MIT） | 未来需完全可商用权重（多语种 48 kHz）或超轻端侧速度时单独立项 [S-21][S-22] |
| 离线捏声（可选） | 第一阶段（X02） | `Breeze-TTS-2.cpp` 内置 Voice Design / `Qwen3-TTS VoiceDesign`（Apache-2.0） | 离线文字描述捏原创 AI 声线，彻底避开第三方版权灰区 [S-14][S-17][S-22] |
| 共享服务与接入层 | 第一阶段 | 最薄本机鉴权网关 + JSON CLI + 宿主适配器 | 复用 `breeze-server` 推理与队列，仅补令牌校验、白名单 `voice_id`、管理路由隔离；借鉴 `HachiMic` CLI [S-15] 与 `jingjing-voice-plugins` 三端适配思路（后者无 LICENSE，不复制代码） [S-20] |
| 全双工前台 | **第二阶段** | LiveKit Agents（Pipecat 为备选）级联式语音管线 | 本地 VAD + CPU 中文话轮 `v1-mini` + 增量 STT + 流式 LLM 直喂 `breeze-server` WebSocket + 真打断 [S-06][S-22] |
| 对话/推理大脑 | **第二阶段** | 可替换 Agent/LLM 后端（DeepSeek API 流式 + 异步只读后台工具 DSH/AstrBot 等） | 不把任一 Agent 的回合式循环放进毫秒级语音环 |
| 音色来源 | 第一阶段前置 | 私有自用与公开仓库物理隔离；测试可用 HachiMic 授权样本或 Breeze Voice Design 捏声，未来公开前按 [授权表](../../templates/voice-source-checklist.md) 清查 | 私有音频、`.breeze` 与权重均放 `D:\AI-Sounds-Private` / `D:\AI-Sounds-Runtime` |

### 2026-12-31 调研结论与旧硬件记录

- **2026 主流 16 模型横向筛选结论（针对本机 4965 MiB 可用新增显存；以下性能均属上游/第三方参考，非本机承诺）**：
  - `Breeze-TTS-2.cpp` v0.1.7 开箱自带预编译 Windows Vulkan 包、原生 24 kHz PCM16、流式 HTTP/WS、`cancel`、预编码音色（上游 RTX 3060 预热后首包 ~80 ms，预编码音色克隆 ~280 ms）和 `--idle-unload`，最契合“少造轮子”原则；默认主测 `Q6_K`（2.86 GB，已内置声码器）留足余量；本机显存带宽约同 RTX 3060，预计 cfg 1 约 2× 实时（当时的估算）；其上游权重限非商用、仅中英，实际使用须遵守模型许可，未来公开项目时只公开 Apache-2.0 代码与空配置。[S-21][S-22]
  - `GPT-SoVITS v5`（`turbo`/`dev`）第三方评测报显存 ≤3.5 GB、`turbo` RTF ~0.13、免 SoVITS 微调相似度大增，保留代码 MIT（权重许可须启用前另核）、多语种与特殊/二次元音色优势，全面优于旧版 `v2ProPlus`，作为核心备选（X01；原生 48 kHz，接入时由网关降采样至 24 kHz）。[S-02][S-21][S-22]
  - `MOSS-TTS-2.0` 与 `DeepSeek TTS` 为闭源云 API（前者虽 5 万字 1 元但无情感可控且特殊音色相似度低），`Drama3`（35B）、`MOSS v1.5`（8B）、`Higgs-Audio-v3`（4B）、`FishAudio S2`、`ZONOS2` 超出 8 GB 预算或已被替代，均排除出本地候选。[S-21]
- **历史硬件快照（2026-12-30 16:39）**：Ryzen 9 8945HX + RTX 5060 Laptop（8151 MiB 总显存 / 5989 MiB 空闲，留 1024 MiB 余量后新增预算约 **4965 MiB**）+ 15.8 GiB 内存（空闲约 5.2 GiB）+ D 盘空闲 84.6 GiB；无 WSL、无 Conda/FFmpeg/git 在 PATH（A01 已确认 Codex 会话可用随附 Git）；12-31 14:50 复核显存空闲 5975 MiB、Vulkan 仅枚举该独显，Codex 仅有桌面版（`codex` CLI 不在 PATH，D01 前确认）；进一步放大了纯 C++ `Breeze-TTS-2.cpp` 的零依赖优势。[S-13]
- **社区工程参考**：`HachiMic`（Apache-2.0）提供优秀的 JSON CLI、随机挑战认证与 4 段条款清晰的哈基米参考音（`presets/LICENSE.md`），但其 Windows 主图加速硬锁 SM 8.6（本机 SM 12.0 吃不到完整加速）；`mynya/jingjing-voice-plugins` 展示了 Antigravity（MCP）+ Codex（Hooks）+ DSH（本地代理）三端共享一套 `Breeze TTS 2` 模型的实战经验；**但它与上游推荐的 `breeze-tts-2-mcp`、`tyger.cpp` 均无 LICENSE 文件，只能私用/借鉴思路，代码不得并入本仓库**。[S-14][S-15][S-16][S-18][S-19][S-20]
- **全双工与 DSH 边界**：全双工统一放第二阶段（`HachiMic` `/talk` 与 DSH 官方 Read aloud 均非全双工）；DSH 官方 Read aloud 仅提供 `stella`/`tide`，本项目 DSH 通过薄适配器或原生 host-local Provider 接入。[S-01][S-06][S-12][S-15]

## 文档索引

| 文档 | 内容 |
|---|---|
| [docs/08-feasibility.md](08-feasibility.md) | **最新可行性评估（12-31 重评）**：本机复核、16 模型筛选、`Breeze-TTS-2.cpp` 上游核验与三大闸门 |
| [docs/09-development-plan.md](09-development-plan.md) | **最新开发规划与验收（12-31 重评）**：83 小时两阶段排期、薄网关接口、双端演示与量化验收口径 |
| [TODO.md](../../TODO.md) | 主线 27 项和可选 6 项的状态与验收要求 |
| [docs/01-route.md](01-route.md) | 两阶段架构、少造轮子原则与一期为二期预留的 4 项约定 |
| [docs/02-gpt-sovits-v2proplus.md](02-gpt-sovits-v2proplus.md) | GPT-SoVITS v2ProPlus 历史调研归档（新评估请优先参考 v5） |
| [docs/03-full-duplex.md](03-full-duplex.md) | 第二阶段全双工原理、三种实现路线、LiveKit/Pipecat 与指标 |
| [docs/04-voice-licensing.md](04-voice-licensing.md) | 私有/公开隔离策略、VoiceDesign 原创捏声、哈基米与社区模型授权边界 |
| [docs/05-dsh-integration.md](05-dsh-integration.md) | DSH 的定位、TTS 现状与两阶段接入方式 |
| [docs/06-sources.md](06-sources.md) | 全部来源清单（`[S-01]`–`[S-22]`）、链接、访问日期与核验摘要 |
| [docs/07-agent-integrations.md](07-agent-integrations.md) | 多 Agent 接入模式、适配器矩阵与两阶段优先级 |

## 调研记录

- [research/tts-landscape-hewkick-2026.md](../../research/tts-landscape-hewkick-2026.md) — 2026 主流 16 个 TTS 模型横向调研（Hewkick 合集与上游仓库核验）
- [research/hachimic-video-BV1AfUszSEzB.md](../../research/hachimic-video-BV1AfUszSEzB.md) — 哈基米开源声音视频、`HachiMic` 与 `qwen3-tts-turbo` 调研记录
- [research/jingjing-voice-BV1Uh2wzXEVF.md](../../research/jingjing-voice-BV1Uh2wzXEVF.md) — 鲸鱼娘声音模型（`jingjing-voice`）与 Antigravity/Codex/DSH 三端插件调研记录
- [research/full-duplex-video-BV1WJyezYEhN.md](../../research/full-duplex-video-BV1WJyezYEhN.md) — 全双工科普视频笔记
- [research/dafeiyu-debut-video-BV1EZSsz5Ezg.md](../../research/dafeiyu-debut-video-BV1EZSsz5Ezg.md) — “大肥鱼出道”视频与贝壳 TTS 唱歌彩蛋调研
- [research/astrbot-feiyu-voice.md](../../research/astrbot-feiyu-voice.md) — 肥鱼本地声音服务仓库调研
- [research/dsh-read-aloud-and-tts.md](../../research/dsh-read-aloud-and-tts.md) — DSH 的 TTS 插件与实测记录
- [research/hardware-snapshot.md](../../research/hardware-snapshot.md) — 本机硬件与依赖快照

## 模板

- [templates/eval-corpus-30.md](../../templates/eval-corpus-30.md) — B05 / X01 冻结的 30 句固定评测语料、预期读法与去标签主观评分表
- [templates/voice-source-checklist.md](../../templates/voice-source-checklist.md) — 选定音色前的来源/授权/质量检查表
- [templates/experiment-log.md](../../templates/experiment-log.md) — 每次部署、基准、延迟测试的记录模板

## 明确不做 / 暂缓

- **不重复造轮子**：直接复用 `Breeze-TTS-2.cpp` 推理/流式/重采样/队列与社区适配思路，不从零重写同类基础设施。
- 第一阶段**不要求全双工**；全双工前台统一放进第二阶段。
- 不并行铺开多套 TTS 引擎；先用 5 小时跑通 `Breeze-TTS-2.cpp`（A01–B03），不过再切 `GPT-SoVITS v5`（X01）。
- 不做 DSH 专用项目；不为每个 Agent 各维护一套模型和音色。
- 私有测试音色与非商用权重严禁提交进未来公开仓库；绝不未经授权克隆真人用于冒充或误导。
- 不把闭源云 API（MOSS-TTS-2.0、DeepSeek TTS）或 24GB 级原生全双工模型（Moshi）作为本地核心依赖。
