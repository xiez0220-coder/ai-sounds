# 调研：2026 主流 TTS 模型横向评估（Hewkick《TTS 测评》16 期合集 + 上游仓库核验）

- 主视频：《MOSS-TTS-2.0 评测：斩杀线来了你们聊，迈向性价比的帕累托前沿》（BVID：`BV1veSJzsEmS`，2026-12-27）
- 所属合集：B 站 UP 主 **Hewkick**（mid: `105344359`）《TTS 测评》（Season ID：`8144548`，共 16 期，2026-05 至 2026-12）
- 调研日期：2026-12-30
- 引用编号：[S-21][S-22](../docs/archive/06-sources.md)

## 访问范围与口径说明

- 本次通过 B 站公开 API 拉取了合集全部 16 期视频的元数据、简介与置顶总结，未拉取 B 站音轨（主观听感结论均归属 UP 主评测口径，不替代本机盲听）。
- 对其中具备本地 8GB 显卡运行潜力的候选模型，进一步通过 GitHub API 核验了仓库许可、架构特性与官方 README 数据。
- 本机硬件约束以 [docs/08-feasibility.md](../docs/archive/08-feasibility.md) 的最新实测快照为准：**RTX 5060 Laptop 8151 MiB（空闲约 5989 MiB，留 1024 MiB 余量后新增显存预算约 4965 MiB）、系统内存 15.8 GiB（空闲约 5.2 GiB）、Windows 11 x64 原生**。以下所有速度与显存数据均属上游/评测参考，**不作为本项目验收依据**，正式采用前须走本机 B04–B06 实测流程。

---

## 一、主视频核查：MOSS-TTS-2.0（`BV1veSJzsEmS`）

- **模型版本与性质**：`MOSS-TTS-2.0-Pro-Preview`，**闭源云端 API**（非本地开源权重；OpenMOSS 另有开源的 `MOSS-TTS-Nano` 100M / `MOSS-TTS-Realtime` 等独立分支，不在本期评测范围）。
- **UP 主评测要点**：
  - 性价比极高（5 万字约 1 元），几乎无电音，长文本稳定，适合播客与有声书；
  - 常规人声与方言口音克隆效果很好；
  - **明显短板**：① 不支持情感可控，偶有棒读；② 受离散码本路线限制，对现实少见的特殊音色（如夹子音、过于尖锐的二次元声线、口齿不清或极端情感样本）克隆相似度很低；③ 偶发极小概率断句异常。
- **对本项目判断**：**排除出本地核心候选**（闭源云 API 违背本地可控与不自动回退云端原则，且无情感可控、特殊音色偏弱）；最多仅作极低成本云端长文本备份。

---

## 二、合集全部 16 个模型全景分级评估

### 第一梯队：契合本机 4965 MiB 新增显存预算、值得纳入评估/备选的 4 个本地开源方案

| 模型与合集视频 | 上游仓库与代码/权重许可 | 关键规格与参考性能 | 对本项目的优势 | 对本项目的短板与风险 | 推荐角色 |
|---|---|---|---|---|---|
| **`Breeze TTS 2.0` + `Breeze-TTS-2.cpp`**<br>`BV1e5CwzXEBW`（2026-12-06） | [breezeblue-ai/breeze-tts](https://github.com/breezeblue-ai/breeze-tts)（Apache-2.0）；[HoppouAI/Breeze-TTS-2.cpp](https://github.com/HoppouAI/Breeze-TTS-2.cpp)（Apache-2.0）；**上游权重：Research & Non-Commercial** | C++ / GGUF / Vulkan & CUDA；`Q8_0` 约 3.3–3.57 GB（显存 4.3–5 GB），`Q4_K` 更轻；RTX 3060 v0.1.6 实测 `Q8_0` **1.99× 实时**（`cfg=3` 为 **1.58×**）、`Q4_K` **2.41×**，**热态首包 ~80 ms**，支持 `--parallel 3` 并发 | 极度契合“少造轮子”：纯 C++ 无 Python 依赖，开箱自带流式 HTTP/WebSocket 服务；声音设计与“活人感”强，支持 `[笑]`/`[叹气]` 与情绪控制；80 ms 首包极具二期全双工潜力；已有 `jingjing-voice-plugins` 三端接入先例 | `Q8_0` 约 4.3–5 GB 贴近本机 4965 MiB 预算上限（可能需测 `Q4_K` 留余量）；开源版仅支持中英；**权重限非商用**（未来公开项目只能公开代码，权重由用户按非商用条款自行下载） | **高情绪与低延迟流式头号备选**（对应 `X04`；若主线流式或情绪不达标可重点对比） |
| **`GPT-SoVITS v5`（`dev` / `turbo`）**<br>`BV1TEJe6oEvR`（2026-10-17） | [RVC-Boss/GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS)（`cuda_graph_accel_v5` 分支；代码 MIT，权重页独立核对） | 评测报显存最高仅 **3.5 GB**；`turbo` 蒸馏版 **RTF ~0.13**（`dev` ~0.34）；支持 `cuda_graph` 与 `flash_attention` | 与当前主线 `v2ProPlus` 同宗、显存远低于 4965 MiB 预算；官方称免 SoVITS 微调相似度大幅提升、新声码器减高频混叠电音；支持中英日韩粤跨语种，擅长克隆二次元/尖锐等特殊音色 | 情感可控仍弱于 Breeze/VoxCPM2；分支处于持续演进中，本机 CUDA 12.8 与流式/取消边界须同 `v2ProPlus` 一样实测锁定 | **主线 `v2ProPlus` 的最直接升级评估项**（建议若 B06 零样本听感不足，先对比 `v5` 再考虑高风险 8GB 微调 `X02`） |
| **`VoxCPM2`（2B）**<br>`BV18jMn6hEHC`（2026-07-10） | [OpenBMB/VoxCPM](https://github.com/OpenBMB/VoxCPM)（**代码与权重双 Apache-2.0，可商用**） | 2B 连续表征扩散自回归（Tokenizer-Free）；原生 **48 kHz**；支持 30 语言 + 中文多方言；4090 RTF ~0.3（接 Nano-vLLM / vLLM-Omni 可达 ~0.13） | **许可最干净**（未来公开或商用零负担）；非离散码本路线；同时具备 Voice Design 捏声、可控克隆、终极克隆与流式能力 | 2B 参数在本机 4965 MiB 新增显存预算下**偏紧**（需实测量化或空闲显存）；Windows 下高速流式推理部署门槛高于 `Breeze-TTS-2.cpp` | **未来若需完全可商用/多语种全能底座的观察备选** |
| **`ZONOS3-Mini`（`0.8B-A0.1B` MoE）**<br>`BV1WfCqz6EfR`（2026-12-11） | [Zyphra/ZONOS3-Mini](https://github.com/Zyphra/ZONOS3-Mini)（**MIT**） | MoE 架构，激活参数仅 **0.1B**；提供 C++/ggml 无 Python 服务（CUDA/Vulkan/CPU）与 WebGPU | 端侧响应极快（评测称“点完几乎立刻出声”），适合轻量化 func call 与二期极低延迟验证；MIT 许可干净 | 长音频存在音色漂移与后期情感衰减；夹子音与跨语言相似度一般，情感/音色可控性较弱；ggml 后端构建依赖 Rust 工具链 | **二期超轻端侧速度备选** |

### 第二梯队：有特定亮点但综合优先级低于第一梯队（5 个）

| 模型与合集视频 | 仓库与许可 | 评测与仓库要点 | 不作为优先项的原因 |
|---|---|---|---|
| **`Qwen3-TTS`**<br>`BV1RKLn6XEwA`（2026-05-17） | `QwenLM/Qwen3-TTS`（Apache-2.0） | 零样本与 VoiceDesign 捏声成熟；UP 主指出其微调学习率极敏感（需 `1e-8~1e-7`） | Windows 原生推理慢，且 `qwen3-tts-turbo`/`HachiMic` 主图硬锁 SM 8.6（本机 SM 12.0 吃不到完整加速）；**继续仅用于离线 VoiceDesign 捏声（`X01`）** |
| **`IndexTTS 2.5`**<br>`BV1ZK8m6BELi`（2026-08-23） | `index-tts/index-tts`（非标准开源协议） | 情绪分离控制能力强、社区成熟 | 协议非标准开源；综合“活人感”、显存效率与开箱流式服务不如 `Breeze-TTS-2.cpp` |
| **`Ming-3.0-TTS`**<br>`BV1ktU7zoERB`（2026-12-20） | `inclusionAI/Ming-3.0-tts`（MIT） | 除 `7.9B-A1.3B` MoE 外提供 **`0.5B` 端侧稠密版**；支持粤语/川渝话与声音事件 | 7.9B 本地跑不动；尖锐音色电音较重；0.5B 效果入门且 Windows/Agent 生态较薄 |
| **`dots.tts`（2B）**<br>`BV14w3b6REQq`（2026-07-31） | `studio-dots-ai/dots.tts`（Apache-2.0） | 小红书开源 2B 模型（评测仅测 base，未含 SOAR/MeanFlow） | 2B 显存偏紧，社区 Windows 部署与流式工具链弱于第一梯队 |
| **`FireRedTTS3`**<br>`BV17yaq6SERn`（2026-09-30） | `FireRedTeam/FireRedTTS3` | 支持音色设计与方言 | 含约 1B 编解码器显存压力大；尖锐音色电音明显；长文本噪音积累；偶发男女声混淆 |

### 第三梯队：明确排除（7 个）

| 模型与合集视频 | 排除原因 |
|---|---|
| **`MOSS-TTS-2.0`**（`BV1veSJzsEmS`） | 闭源云 API；无情感可控；特殊/二次元音色相似度低 |
| **`DeepSeek TTS`**（`BV16fsV6qEAF`） | 闭源云 API；不支持音色克隆与情感控制，仅二三线水平 |
| **`Drama3 TTS`**（`BV1Qzxy6yE1e`） | 基于 `Qwen3.5-35B-A3B`，需 `sglang-omni` 大显存部署，8GB 不可行；长文本音色漂移 |
| **`MOSS-TTS v1.5`**（`BV1ydNU6oE32`） | 8B 大模型，远超本机 4965 MiB 新增显存预算 |
| **`Higgs-Audio-v3`**（`BV17YEZ6rEZk`） | 4B 模型，评测标注需 16GB 显卡优化运行，8GB 不可行 |
| **`FishAudio S2`**（`BV1f5Gy69EiH`） | 需 `torch.compile` + 限 KV Cache 才压至 16GB 以下，不适合 8GB |
| **`ZONOS2`**（`BV1Gypt64EnQ`） | `7.7B-A0.87B` MoE，客观与主观均已被同门更轻的 `ZONOS3-Mini` 超越 |

---

## 三、对当前开发节奏（08-feasibility / 09-development-plan）的衔接建议

遵循 [docs/08-feasibility.md](../docs/archive/08-feasibility.md) **“备选技术不并行铺开、先用 14 小时跑通 A01–B04”** 的原则：

1. **主线不中途改道**：先按既定计划完成 A01–B04/B06（锁定 `GPT-SoVITS v2ProPlus` 基线），拿到本机第一手实测数据，避免未开工先陷入多模型安装泥潭。
2. **有序触发的备选升级路径**：
   - 若 B06 零样本相似度和听感不理想：优先评估同系 **`GPT-SoVITS v5`（`turbo`/`dev`，评测显存 ≤3.5 GB）**，再决定是否投入高风险 8GB 微调（`X02`）；
   - 若进入 `X04`（情绪表现与低延迟流式对比）：直接对比 **`Breeze-TTS-2.cpp`（重点测 `Q4_K` 与 `Q8_0` 在 4965 MiB 预算内的余量及 ~80 ms 首包实测）**；
   - 若未来公开发布需要“连权重都完全 Apache-2.0/MIT 且免非商用限制”的多语种或超快端侧替代：按需评估 **`VoxCPM2`**（2B，需实测 8GB 显存）或 **`ZONOS3-Mini`**（0.1B 激活）。
