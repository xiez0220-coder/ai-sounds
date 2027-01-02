# 01 · 选定路线与两阶段架构（2026-12-31 重评版）

> 资料日期：2026-12-31

## 选择

基于 2026 主流 16 个 TTS 模型的横向对比（[tts-landscape-hewkick-2026.md](../../research/tts-landscape-hewkick-2026.md)）与最新本机可行性重评（[08-feasibility.md](08-feasibility.md)），本项目采用**两阶段渐进 + 可插拔引擎路线**：

- **第一阶段（Phase 1 · 不要求全双工，净工时 29h）**：**首选复用 `Breeze-TTS-2.cpp`（v0.1.7 Windows x64 Vulkan，默认主测 `Q6_K`，按需对照 `Q8_0` / 保底 `Q4_K`） + 私有/公开隔离管理的音色资产 + 最薄的本机鉴权网关与 JSON CLI + 多 Agent 双端验收**；同系多语种与特殊音色核心备选升级为 **`GPT-SoVITS v5`（`turbo`/`dev`，代码 MIT，启用前须单独核对预训练权重与第三方组件许可）**（不再从旧版 `v2ProPlus` 起步）。
- **第二阶段（Phase 2 · 叠加全双工，净工时 54h）**：在第一阶段语音底座之上，接入 **LiveKit Agents / Pipecat 级联式全双工语音前台 + 可替换后台 Agent 慢脑（DeepSeek、DSH、AstrBot 等）**，流式 TTS 直接对接 `breeze-server` WebSocket（增量 `text` + `cancel`）。

项目定位是**个人非商用、未来可能开源公开的多 Agent 共享本地声音底座**。TTS 与语音核心只实现一次，DSH、Antigravity、Codex、AstrBot、MCP/HTTP/CLI 客户端等作为并列接入端；音色资产与代码仓库物理隔离，当前可在本机私有目录灵活试用非商用音色，未来公开时切换为明确可公开的音色或原创捏声。

## 核心工程原则：少造轮子，优先复用开源社区方案

- **先搜后写**：每一层（TTS 推理与服务接口、音色预处理、多 Agent 接入插件/MCP/Hooks、第二阶段全双工管线）在动手写代码前，先调研并评估开源社区现有成熟方案。
- **优先组合而非重写**：
  - 推理与本地服务层：一期直接复用 `Breeze-TTS-2.cpp` 预编译单体服务 `breeze-server`（原生 24 kHz PCM16、流式 HTTP/WebSocket、断连/`cancel` 取消、并发队列、`--voices-dir` 与 `--idle-unload`），不自研 Python 队列、重采样器或 Web 工作室；
  - 多 Agent 接入层：优先参考并复用社区已验证模式（`HachiMic` JSON CLI、`jingjing-voice-plugins` 的 Antigravity MCP / Codex Hooks / DSH 代理模式（无 LICENSE，仅借鉴思路、不复制代码）、DSH 原生 host-local Provider）；
  - 第二阶段全双工层：直接基于 LiveKit Agents / Pipecat 等成熟框架组合，不手写底层 WebRTC/VAD/打断调度引擎。
- **只写最薄的胶水层**：只补上游缺失的最小安全与解耦层（屏蔽管理路由、按客户端分令牌、白名单 `voice_id`、统一 JSON CLI 与可换后端接口），并注明上游来源与许可。

## 为什么重评后调整为这条路线

1. **硬件与投入产出比（本机 RTX 5060 Laptop 8GB / 4965 MiB 可用新增显存 / 5.2 GiB 可用内存）**：
   - **`Breeze-TTS-2.cpp`（v0.1.7 Vulkan，一期首选主力）**：69.55 MB 纯 C++ 预编译包，零 Python/Conda/CU128/FFmpeg 依赖；**默认先测 `Q6_K`（2.9 GB 文件 / 上游参考显存 ~3.5 GB）**以留出更稳的余量并在带宽受限的本机显卡上取得更好速度（`Q8_0` 上游参考 ~4 GB 仅作质量上限对照，也省去一次拉全三档 8.6 GB 的下载耗时），支持 `--idle-unload` 自动释放显存；上游 RTX 3060 参考值约 1.58×–2.41× 实时、热态首包 ~80 ms（**仅作上游参考，非本机承诺**）；自带 **Voice Design 捏声 + 克隆 + 情绪导演 + `[笑]`/`[叹气]`**，且原生 24 kHz PCM16 + WebSocket `cancel` 同时满足一期与二期需求。[S-21][S-22]
   - **`GPT-SoVITS v5`（`turbo`/`dev`，核心备选 X01）**：相比旧版 `v2ProPlus`，第三方评测报显存最高约 **3.5 GB**、`turbo` RTF ~0.13、免 SoVITS 微调相似度大增且支持 `cuda_graph`，并保留 **代码 MIT（权重与第三方组件许可须启用前另核）、中英日韩粤多语种与二次元/尖锐音色克隆** 优势。若 Breeze 本机异常或需要多语种/特殊音色，直接切换 `v5`。[S-21][S-22]
   - **其他模型归位**：`VoxCPM2`（2B，**代码与权重双 Apache-2.0 可商用**）与 `ZONOS3-Mini`（0.1B 激活，MIT）列为观察项（X04）；`Qwen3-TTS` 因 Windows 加速主图锁 SM 8.6，仅保留作离线 VoiceDesign 备选（X02）；`MOSS-TTS-2.0` 与 `DeepSeek TTS` 为闭源云 API，8B/35B 大模型超 8 GB 显存，均明确排除。[S-15][S-16][S-21]
2. **首批验证投入大幅压缩**：原来跑通 `v2ProPlus` 首批三句需要 14 小时（含 Conda/CU128/FFmpeg/多权重配置），改用 `Breeze-TTS-2.cpp` 压缩至 **5 小时（A01–B03）**；一期总净工时由 58 小时降至 **29 小时**。
3. **两阶段解耦与合规清晰**：`Breeze-TTS-2.cpp` 代码为 Apache-2.0、上游权重为 Research & Non-Commercial，完全契合当前“个人非商用”定位；外层薄网关把底层引擎抽象干净，未来公开发布时只公开 Apache-2.0 代码、文档与可公开/原创音色配置，用户可按需自下 Breeze 权重，或按需切换 `VoxCPM2`（双 Apache-2.0 可商用）/ `GPT-SoVITS v5`（须另核权重许可）。

## 分阶段架构

```text
 第一阶段（Phase 1 · 不要求全双工，净工时 29h）：多 Agent 共享的本地 TTS 底座
   Codex / DSH / Antigravity / AstrBot / MCP / 脚本
             │ 统一本机回环 HTTP / JSON CLI（令牌鉴权 + 白名单 voice_id）
             ▼
   [最薄的本机受控网关]（屏蔽管理路由、引擎可插拔、透传断连取消）
             │
             ├─ 主力：breeze-server（Breeze-TTS-2.cpp v0.1.7 Vulkan）
             │         • 原生 24 kHz 单声道 PCM16 / WAV
             │         • --voices-dir 指向仓库外私有目录（D:\AI-Sounds-Private\voices）
             │         • --idle-unload 空闲自动卸载显存
             │         • 内置 Voice Design / 克隆 / 情绪导演 / 流式 HTTP & WebSocket
             └─ 备选（X01/X04）：GPT-SoVITS v5（多语种/特殊音色/MIT）或 VoxCPM2（双 Apache-2.0）

 第二阶段（Phase 2 · 叠加全双工，净工时 54h）：可打断全双工语音前台 + 前后台双脑
   麦克风（先耳麦）──► LiveKit / Pipecat ──► 本地 VAD + CPU 中文话轮 v1-mini
                                                │
                                                ├─ 用户还在说：继续听（播放不停麦）
                                                ├─ 真打断：清播放器缓冲 + 发 WS cancel 停播
                                                └─ 话轮结束：增量 STT → 流式 LLM → [WS 直喂 breeze-server]
                                                                                     │
                                                                                     ▼
                                                                               24 kHz PCM16 播报
              后台慢脑 = 可替换 Agent/LLM 适配器（DeepSeek / DSH / AstrBot / 其他）
```

## 第一阶段必须为第二阶段预留的 4 项接口约定

1. **统一音频格式**：全程统一 `24 kHz / 单声道 / PCM16`（`breeze-server` 原生输出，零重采样；若切换至原生 48 kHz 的 `GPT-SoVITS v5`/`VoxCPM2`，由网关后端适配器用现成库统一降采样至 24 kHz，宿主侧不变）。
2. **保留 `stream` 与 `cancel` 能力**：HTTP 断连即停生成，WebSocket 支持增量 `text` 与 `cancel`，供二期打断直接复用。
3. **音色资产与推理引擎解耦（且私有音色与公开仓库隔离）**：私有音色放仓库外 `D:\AI-Sounds-Private`（`.gitignore` 强隔离）；薄网关对外暴露统一 `voice_id` 抽象，切换引擎不改宿主。
4. **严格宿主无关**：不把 DSH、Codex、Antigravity、AstrBot 任一宿主的专有协议写进核心层。

## 阶段与验收口径

详见 [08-feasibility.md](08-feasibility.md)、[09-development-plan.md](09-development-plan.md) 与 [TODO.md](../../TODO.md)：

| 阶段 | 任务范围 | 净工时 | 关键闸门 / 验收 |
|---|---|---:|---|
| P0（已完成） | 资料、硬件复核、16 模型横向调研与授权框架 | — | 已完成 |
| P1.1 音色与隔离 | A01–A02 | 2 | 代码/运行/私有目录物理隔离，测试音色授权清楚 |
| P1.2 本机引擎实测 | B01–B05 | 9 | **B03（5h）三句可听**；**B05（11h）30 句回归 ≥27/30、显存余量 ≥1 GiB**（不过则切 X01 `GPT-SoVITS v5`） |
| P1.3 轻量网关与 CLI | C01–C04 | 10 | 仅绑定 `127.0.0.1`、屏蔽管理路由、JSON CLI、断连取消与冷唤醒回归通过 |
| P1.4 双端验收 | D01–D04 | 8 | **D04（29h）Codex + DSH/Antigravity 各 50 单成功率 ≥99/100，任务归属零串音/零 OOM**（一期默认串行合成 + 宿主各自播放） |
| P2.1–P2.3 全双工 | E01–G04 | 54 | 耳麦端到端 P50 ≤1 s、打断静音 P95 ≤300 ms、后台只读任务不阻塞对话 |

## 相关来源

[S-01] 全双工科普视频 · [S-02] GPT-SoVITS README · [S-06] LiveKit 话轮/打断指南 · [S-07] Moshi 文档 · [S-12] 本机 DSH 调研 · [S-13] 本机硬件快照 · [S-14] 哈基米开源视频 · [S-15] HachiMic · [S-16] qwen3-tts-turbo · [S-17] Qwen3-TTS 模型卡 · [S-18][S-19][S-20] 鲸鱼娘声音模型与三端插件 · [S-21][S-22] 2026 主流 16 个 TTS 模型横向调研与上游核验
