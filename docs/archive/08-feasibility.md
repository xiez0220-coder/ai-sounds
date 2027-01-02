# 08　AI Sounds 可行性评估（2026-12-31 重评版）

2026-12-31　｜　[开发规划](09-development-plan.md) · [任务清单](../../TODO.md) · [原始路线](01-route.md) · [2026 TTS 横向调研](../../research/tts-landscape-hewkick-2026.md)

**重评结论：建议启动一期，首选落地引擎由 `GPT-SoVITS v2ProPlus` 调整为 `Breeze-TTS-2.cpp`（v0.1.7 Windows x64 Vulkan），默认主测量化档设为 `Q6_K`（留出更稳的显存余量；`Q8_0` 仅作质量上限对照，`Q4_K` 作降档保底），第一笔投入从 14 小时压缩至 5 小时（A01–B03 三句试听 + 显存/首包实测）。**

若 `Breeze-TTS-2.cpp` 在本机 RTX 5060 上稳定达标，一期可直接复用其原生 24 kHz PCM16、流式 HTTP/WebSocket、并发队列与 `cancel` 能力，只做极薄的本地鉴权/CLI/多 Agent 适配层，一期净工时由 58 小时压减至 **29 小时**；若本机实测不达标（或需要日语/二次元尖锐音色），则立即触发备选 **`GPT-SoVITS v5`（`turbo`/`dev`，代码 MIT，启用前须单独核对预训练权重与第三方组件许可）**，不再回退旧版 `v2ProPlus`。

本次依据为目录审阅、本机只读检查（2026-12-30 16:39，12-31 14:50 复核）、16 模型横向调研与上游仓库/发布包核对（12-31 二次核对 README、`docs/server.md`、`docs/models.md`、`docs/performance.md`、GitHub Releases 与 Hugging Face 文件列表，并修正了 B01 下载项、速度验收口径、社区仓库许可、X01 采样率与本机工具缺口）。尚未在本机下载权重或合成音频；**文中所有首包延迟（如上游 RTX 3060 上的 ~80 ms）、RTF、GGUF 体积与显存估算均属上游参考值，不是本机结论或性能承诺**（GGUF 文件体积不等于含 KV Cache、分词器与驱动开销的实际峰值显存），一切以本机 B03–B05 实测为准。

## 1　哪些目标值得现在做

| 目标 | 判断 | 主要依据与不确定性 | 验证失败后的选择 |
|---|---|---|---|
| Windows 原生零样本与情绪推理 | **高可行，5 小时内可验** | `Breeze-TTS-2.cpp` v0.1.7 提供 69.55 MB 预编译 Windows Vulkan 包，零 Python/Conda/CU128/FFmpeg 依赖；**默认先测 `Q6_K`（2.9 GB 文件 / 上游参考显存 ~3.5 GB）**，适配本机 4965 MiB 新增显存预算并留足波动余量；本机显存带宽约与 RTX 3060 同级，较小量化档速度也更占优（`Q8_0` 上游参考 ~4 GB，同样放得下，仅作质量上限对照），并免除一次下载全部三档 8.6 GB 的等待 | 显存仍紧则降档 `Q4_K` 或测 `--te-cpu`；若质量上限需对比再按需加测 `Q8_0`；若 Vulkan 异常或需多语种/尖锐音色，切换评估 `GPT-SoVITS v5`（X01） |
| 一套模型让两个以上 Agent 朗读 | **高可行** | `breeze-server` 原生提供 OpenAI 兼容 `POST /v1/audio/speech` 与 WebSocket，`--voices-dir` 统一管理音色；且社区已有 `jingjing-voice-plugins`（Antigravity MCP / Codex Hooks / DSH 代理，**无 LICENSE，仅可私用参考**）与 `HachiMic` CLI（Apache-2.0）先例 | 先用薄 CLI 跑通 Codex + 第二个宿主（DSH 或 Antigravity），独立验证 DSH 原生 Provider；一期默认“服务端串行合成 + 宿主各自播放”（见 09 规划边界说明） |
| 低延迟流式与中途取消 | **高可行（需本机实测首包）** | `breeze-server` 原生输出 24 kHz 单声道无头 PCM16；HTTP 断连即停生成；WebSocket 原生支持增量 `text`、自动断句、`instruction` 改情绪与 `cancel`（上游 RTX 3060 预热后首包 ~80 ms，服务启动后首个请求 200–350 ms，预编码音色克隆 ~280 ms；**不作本机承诺**） | 实测确认本机 RTX 5060 首包与取消释放；若流式不稳定先退回 HTTP 整句/分段朗读 |
| 8 GB 本机微调 | **一期不再需要（降为低优可选）** | `Breeze TTS 2.0` 支持 10 秒多句拼接参考母带 + 情绪导演 + 内置 Voice Design；`GPT-SoVITS v5` 也大幅提升了免 SoVITS 微调相似度 | 优先靠参考音母带与 Voice Design 解决；仅在明确使用 `GPT-SoVITS` 且参考音调优无效时再考虑 X06 |
| 二期全双工中文对话 | **原型可行，延迟需实测验证** | `breeze-server` WebSocket 已提供增量喂入与 `cancel` 协议接口，二期重心收拢到 LiveKit/Pipecat 的 VAD、中文话轮、增量 STT 与回声处理 | 先限制到耳麦、单会话、CPU 识别与本地话轮；明确列出外放未达标场景 |
| 未来公开发布 | **代码与权重许可严格分离** | `Breeze-TTS-2.cpp` 代码为 Apache-2.0，上游权重为 Research & Non-Commercial；私有测试音色隔离在仓库外 | 公开时只发布自有 Apache-2.0 胶水代码、适配器、文档与空配置；自带原创/公开音色；若需“代码+权重双可商用”则评估 `VoxCPM2`（双 Apache-2.0），用 `GPT-SoVITS v5` 前须单独核对权重许可；**无 LICENSE 的社区仓库（`jingjing-voice-plugins`、`breeze-tts-2-mcp`、`tyger.cpp`）代码一律不得并入公开仓库** |

## 2　本机是否准备好

2026-12-30 16:39（本地）实测快照（部署前重新采样）：

| 项目 | 此次观测 | 对重评方案的影响 |
|---|---|---|
| 系统与处理器 | Windows 11 x64，Ryzen 9 8945HX，16 核 32 线程 | `Breeze-TTS-2.cpp` 只需 AVX2 + 现成显卡 Vulkan 驱动，零编译零 Python 依赖；二期可将 VAD/话轮/轻量 STT 放 CPU |
| GPU | RTX 5060 Laptop，计算能力 12.0，驱动 592.01。总计 8151 MiB，空闲 5989 MiB（12-31 14:50 复核：已用 1925 MiB / 空闲 5975 MiB；`vulkaninfo` 仅枚举到该独显，无核显误选风险） | 留 1024 MiB 余量后，**新增负载预算约 4965 MiB**。实际峰值显存高于 GGUF 体积（上游参考：`Q8_0` ~4 GB、`Q6_K` ~3.5 GB、`Q4_K` ~3 GB；含驱动与缓存的本机峰值以 B02 实测为准），**首选 `Q6_K` 作默认主测档**，留出更稳的余量；`Q4_K` 作降档保底，`Q8_0` 仅按需作上限对照 |
| 内存与磁盘 | 内存 15.8 GiB，空闲约 5.2 GiB（12-31 复核约 4.4 GiB）。C、D 盘分别空闲约 82.3、84.6 GiB | C++ 原生进程内存开销远低于 PyTorch 生态；模型与数据统一放 D 盘（`D:\AI-Sounds-Runtime`、`D:\AI-Sounds-Private`） |
| 工具 | Python 3.12、Node 26 可见；PATH 缺 Conda、FFmpeg、uv、nvcc、**git**（12-31 复核仍缺） | **首选 `Breeze-TTS-2.cpp` 不再依赖 Conda/PyTorch/FFmpeg**，可直接开工；薄 CLI/代理直接用现有 Python 3.12 或 Node 26；**A01 执行复核**发现 Codex 会话内可调用随附 Git，已完成初始化和忽略规则检查。普通终端的 PATH 可能不同 |
| 本地宿主 | Codex 桌面版已安装（`OpenAI.Codex` 26.1218），但 12-31 复核 **`codex` CLI 不在 PATH**；DSH 已有 `dsh-text-to-speech 0.4.0-rc.1` 包（源码已确认 `register(provider)`、`sampleRate`、`'host-local'`、`'pcm-s16le'`）；本机同时有 Antigravity | 三端齐备，一期先验 Codex + DSH（或 Antigravity）双端复用；**D01 前须先确认 Codex 会话能调用本机命令**（桌面版内置终端，或另装 CLI 并加入 PATH） |

## 3　影响实现的上游细节（已核验源码与发布包）

### 主力候选：`HoppouAI/Breeze-TTS-2.cpp`（v0.1.7，Apache-2.0 代码 + 非商用权重）

核对自 [Releases v0.1.7](https://github.com/HoppouAI/Breeze-TTS-2.cpp/releases)、[README.md](https://github.com/HoppouAI/Breeze-TTS-2.cpp/blob/main/README.md)、[docs/server.md](https://github.com/HoppouAI/Breeze-TTS-2.cpp/blob/main/docs/server.md) 与 [docs/websocket.md](https://github.com/HoppouAI/Breeze-TTS-2.cpp/blob/main/docs/websocket.md)：[S-22]

1. **零依赖预编译发布**：提供 `breeze-tts-2-v0.1.7-windows-x64-vulkan.zip`（69.55 MB），内置 `breeze-cli`、`breeze-server`、`breeze-convert`、`breeze-quantize`。另需从 Hugging Face [HoppouAI/Breeze-TTS-2.cpp](https://huggingface.co/HoppouAI/Breeze-TTS-2.cpp) 下载 GGUF 权重：**B01 默认先只下载 `breeze-tts-2-q6_k.gguf`（2.86 GB）**。预编译 GGUF 已内置声码器（上游 `docs/models.md`：转换器把 `audio_tokenizer/` 烘焙进 GGUF，各量化档声码器逐位一致），**无需另下 `audio_tokenizer/`**——它只在自行从 [BreezeBlue/Breeze-TTS-2](https://huggingface.co/BreezeBlue/Breeze-TTS-2) 底模转换时才需要（该目录也不在 HoppouAI 仓库中）；仅在 `Q6_K` 质量不够时按需加下 `Q8_0`（3.3 GB）做上限对照，或显存不足时下 `Q4_K`（2.4 GB），避免一次拉全三档（约 8.6 GB）的冗余下载耗时。
2. **原生 24 kHz 与零重采样**：HTTP 与 WebSocket 均直接输出 **24 kHz 单声道有符号 PCM16 小端（无头）**，与项目服务约定完全一致，省去跨块重采样与切点爆音排查。
3. **显存与空闲回收友好**：支持 `--lazy`（冷启动不占显存）、`--idle-unload SECONDS`（空闲自动卸载释放 GPU）和 `POST /v1/unload`；若显存仍紧张可从默认 `Q6_K` 降档 `Q4_K`（避免 `-dd` 实验变体，超过 45 秒会发糊），或测试 `--te-cpu`（省 ~1 GB 显存，但加 0.7–1.3s 延迟且不可与 `--parallel` 并用）。
4. **预编码音色与首包延迟**：用 `--save-voice` 将参考音预编码为 `.breeze` 文件存于 `--voices-dir`（放仓库外私有目录），可省去每次克隆时的参考编码耗时（上游称克隆首包由 ~900 ms 降至 ~280 ms；~80 ms 为预热服务的热态首包）。注意结合 [鲸鱼娘调研](../../research/jingjing-voice-BV1Uh2wzXEVF.md) 经验：用 **10 秒多句等响度拼接参考母带** + `cfg_scale=2`（普通日常用 `1.0`）可显著防强情绪变声。
5. **原生流式与取消机制**：
   - HTTP `POST /v1/audio/speech`（兼容 OpenAI JSON）边生成边流式吐 PCM，**客户端断开即停止生成**；满槽时返回 `409`；
   - WebSocket（默认 HTTP 端口 + 1）用文本帧传 JSON 控制（`start`/`text`/`flush`/`instruction`/`cancel`/`end`），二进制帧传 PCM16，天然适配二期 LLM 流式喂入与打断；
   - 注意 `--parallel` 并发规则：带引导（`cfg_scale > 1`）的流占 2 个槽位，但 `--parallel 1` 下单条带引导的流仍可运行（上游 `docs/performance.md` 明确）；HTTP 满槽**立即返回 `409`、不排队**，WebSocket 则排队等待——因此网关的串行队列需自行实现（或走 WebSocket）。8 GB 显卡一期建议从 `--parallel 1` 起测。
   - `cfg_scale > 1` 会把整条管线跑两遍，吞吐约降 20–25%，且超过 3 会发刺；**仅情绪句/拟声标签句用 `2`，日常朗读保持 `1.0`**。
6. **必须补齐的安全与协议边界**：
   - `breeze-server` 默认仅绑 `127.0.0.1`（不传 `--cors`、不传 `0.0.0.0`），但**没有按客户端分令牌鉴权**，且直接暴露 `/v1/voices`（增删改）、`/v1/load`、`/v1/unload` 等管理端点；**禁止启用 `--before-load`** 执行外部命令。
   - 因此一期薄封装层（`C01–C04`）只需在 `breeze-server` 前放一层轻量本地网关/CLI（约数百行，用现有 Python/Node 即可）：隔离上游管理路由、校验客户端令牌、白名单映射已授权 `voice_id`、输出统一 JSON 并支持断连取消——无需重造推理引擎、队列与重采样。
7. **硬限制（触发切换备选的条件）**：开源版仅支持**中英**（不含日韩）；上游权重限**研究与非商业用途**。
8. **本机速度预期（推算，待 B04 实测）**：上游 RTX 3060 12 GB（已解锁 tensor core 限制）单流实时倍率为 `Q4_K` 2.41×（cfg 1）/ 1.74×（cfg 3）、`Q8_0` 1.99× / 1.58×。RTX 5060 Laptop 为 128-bit 显存，带宽与 3060 同级，且笔记本受功耗/温度墙影响，**预计 `Q6_K` 在 cfg 1 时约 2×（RTF ≈ 0.5，贴线），cfg 2 时约 1.5×（RTF ≈ 0.65）**。因此 09 的速度验收改为“流式不断档（RTF 中位数 ≤ 0.8）+ 首包 P95”为硬门槛，RTF ≤ 0.5 仅作 cfg 1 的参考目标。

### 核心备选：`GPT-SoVITS v5`（`cuda_graph_accel_v5` 分支，代码 MIT；权重许可另核）

- 若 `Breeze-TTS-2.cpp` 在本机 RTX 5060 出现 Vulkan 异常，或需要日语/多语种/二次元尖锐音色，**直接评估 `GPT-SoVITS v5`（`turbo`/`dev`）**（第三方评测报显存 ≤3.5 GB、`turbo` RTF ~0.13，免 SoVITS 微调相似度大增且支持 `cuda_graph`），不再从旧版 `v2ProPlus` 重头搭建。[S-21][S-22]
- **采样率注意**：v5 声码器原生输出 **48 kHz**，与项目统一的 24 kHz PCM16 约定不一致。若触发 X01，网关的后端适配器须统一降采样至 24 kHz 单声道（复用现成重采样库，如 `soxr`/`libsamplerate`，不自写滤波器），X01 工时已相应 +1 小时。
- **许可注意**：MIT 仅覆盖 GPT-SoVITS 代码仓库，**不等同于预训练权重及第三方组件同许可**；若触发 X01 评估或未来考虑商用/分发，必须先逐项补做权重与依赖许可核对。
- 原 `v2ProPlus`（锁定提交 `6d51ffc`）仅保留作兼容历史社区权重的归档参考，不再作为一期默认主线。

## 4　音色、客户端和二期依赖

- **测试音色与长期音色分开决定（私有目录隔离）**：
  - 短期冒烟（B01–B03）：可用 [HachiMic 参考音](https://github.com/Hajimi0721owo/HachiMic/blob/a94a86daede3f6c75086a75ed7f744fb7e78aa3a/examples/references/README.md)（「晚安收尾」5.92s /「平稳讲解」8.80s /「反转吐槽」6.56s，遵守 `presets/LICENSE.md`），或在仓库外私有目录用 `Breeze-TTS-2.cpp` 内置 **Voice Design** 直接捏一条全新原创参考音并保存为 `.breeze`（零第三方素材版权问题！）；个人非商用阶段也可在私有目录临时对比社区参考音（严禁入库）。
  - 未来公开仓库前（X05）：确保仓库仅含自有代码、文档与明确可公开的原创/开源音色配置。
- **多 Agent 适配优先复用社区经验（注意许可）**：
  - 许可核对（12-31，GitHub API）：`jingjing-voice-plugins`、上游 README 推荐的 `fortesoft-co/breeze-tts-2-mcp` 及 `HoppouAI/tyger.cpp` **均无 LICENSE 文件**——默认保留全部版权，当前只能私下运行或参考设计思路，**代码不得复制进本项目仓库**（尤其未来公开时）；`HachiMic`（Apache-2.0）可在保留署名与 NOTICE 的前提下复用。
  - 优先参考 `jingjing-voice-plugins`（[S-20]：Antigravity MCP 播放条 + Codex Hooks WAV 播放器 + DSH 160 字分段本地代理）与 `HachiMic` CLI（[S-15]：统一 `--json` + 挑战认证）。
  - **Codex**：先用薄 CLI 在会话内主动朗读并播放 WAV；Hooks 自动朗读放可选任务 X03。
  - **DSH / Antigravity**：隔离测试 DSH 的 `ctx.textToSpeech.register`（host-local Provider，原生接 `AbortSignal` 与 `pcm-s16le`，与 `breeze-server` 24 kHz PCM16 零转换契合）；若 2 小时内无法装载，改为 DSH 调 CLI 或以 Antigravity MCP 作为第二个验证宿主。
- **二期全双工依赖**：
  - 本地 LiveKit（开发）+ CPU 版中文话轮检测 `v1-mini` + 本地 VAD/阈值（LiveKit 自适应打断依赖云端，默认关闭）；流式 TTS 直接对接 `breeze-server` WebSocket（增量 `text` + `cancel`）。若 LiveKit 在 Windows 不稳，再对照 Pipecat。

## 5　2026 候选 TTS 模型筛选总表（按 4965 MiB 显存预算与少造轮子口径）

完整 16 模型明细见 [2026 TTS 横向调研](../../research/tts-landscape-hewkick-2026.md)（以下上游数据均不作验收依据，启用前须本机实测）：

| 分层 | 模型 | 核心判断 | 项目定位与触发时机 |
|---|---|---|---|
| **一期首选主力** | **Breeze TTS 2.0 + `Breeze-TTS-2.cpp`**（默认 **`Q6_K`**；按需对照 `Q8_0` / 保底 `Q4_K`） | 69.5 MB 单体 C++/Vulkan，零 Python 依赖；原生 24 kHz PCM16 + 流式 HTTP/WS + `cancel` + `--idle-unload` + Voice Design；上游 3060 预热后首包 ~80 ms、1.58×–2.41× 实时（非本机承诺；本机预计 cfg 1 约 2×）；仅中英、权重限非商用 | **立即执行（B01–B05）** |
| **同系/多语种核心备选** | **GPT-SoVITS v5**（`dev` / `turbo`，`cuda_graph_accel_v5`） | 第三方评测报显存 ≤3.5 GB、`turbo` RTF ~0.13（非本机实测）；代码 MIT（**权重与第三方组件许可须启用前另核，勿等同可商用权重**）；支持中英日韩粤及二次元/尖锐音色 | **按需触发（X01）**：当 Breeze 本机异常，或需要多语种/特殊音色时切换 |
| **双 Apache-2.0 可商用 / 端侧观察项** | **VoxCPM2**（2B，**代码与权重双 Apache-2.0**）、**ZONOS3-Mini**（`0.8B-A0.1B`，MIT） | VoxCPM2 是候选里权重许可最干净的多语种/48 kHz 全能方案，但 2B 在 4965 MiB 预算下偏紧；ZONOS3-Mini 端侧极快有 ggml 服务，但长句漂移 | 未来公开若需**纯可商用权重**或二期超轻端侧备选时单独立项（X04） |
| **特定辅助 / 历史归档** | `GPT-SoVITS v2ProPlus`、`Qwen3-TTS`、`IndexTTS 2.5`、`Ming-3.0-TTS`（0.5B）、`dots.tts`、`FireRedTTS3` | `v2ProPlus` 退居旧权重兼容归档；`Qwen3-TTS` 仅保留作离线 VoiceDesign 备选（X02，因 Windows 主图锁 SM 8.6）；其余综合性价比不如前三项 | 不进入主线 |
| **明确排除** | **MOSS-TTS-2.0**、DeepSeek TTS；Drama3（35B）、MOSS v1.5（8B）、Higgs-Audio-v3（4B）、FishAudio S2、ZONOS2 | 前两者为**闭源云 API**（MOSS-TTS-2.0 无情感可控且特殊音色相似度低）；后五者超本机 8 GB 显存预算或已被替代 | 排除出本地引擎列表 |

## 6　决定是否继续投入的三个闸门

| 复核时点 | 累计净工时 | 要回答的问题 | 决策 |
|---|---:|---|---|
| **B03** | **约 5 小时** | `Breeze-TTS-2.cpp`（默认 `Q6_K`）能否在本机 RTX 5060（Vulkan）正常启动、满足显存余量并稳定合成三句中文？ | 无法启动、显存不足或听感严重异常 → 先降档 `Q4_K`（或仅在显存充裕且嫌糊时对照 `Q8_0`），仍不过则立刻切 **X01（`GPT-SoVITS v5`）** |
| **B05** | **约 11 小时** | 30 句回归听感、首包延迟、WebSocket 取消、空闲卸载与显存余量是否达标？ | 达标 → 启动精简版共享服务（C01–C04）；若仅整句稳、流式不稳，可先推进一期朗读并记入二期风险 |
| **D04** | **约 29 小时** | 两个真实宿主（如 Codex + DSH/Antigravity）能否共享单实例、停止、恢复并严格隔离私有数据？ | 全部通过 → 交付一期本地试用版，并决策是否启动二期全双工 |

详细量测方法及通过阈值见 [开发规划](09-development-plan.md)。
