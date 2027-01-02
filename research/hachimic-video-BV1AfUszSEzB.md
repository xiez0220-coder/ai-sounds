# 调研：哈基米开源声音视频与 HachiMic / Qwen3-TTS Turbo

- 标题：《基米的声音怎么合成的喵？本喵把它开源给你喵！》
- UP 主：Gemini哈基米在运营喵（mid: `38764319`）
- BVID：BV1AfUszSEzB
- 视频链接：https://www.bilibili.com/video/BV1AfUszSEzB/
- 发布时间：2026-12-20 22:41:50；时长：89 秒
- 关联仓库：
  - https://github.com/Hajimi0721owo/HachiMic（Apache-2.0；资料日期约 440 stars / 13 forks）
  - https://github.com/Hajimi0721owo/qwen3-tts-turbo（Apache-2.0；资料日期约 23 stars / 1 fork）
- 调研日期：2026-12-30
- 引用编号：[S-14][S-15][S-16][S-17](../docs/archive/06-sources.md)

## 访问范围说明

本次通过 B 站公开 API 获取了视频元数据、完整简介、标签与置顶/高赞评论，并通过 GitHub API 直接核验了 `HachiMic` 与 `qwen3-tts-turbo` 两个仓库的文档、许可文件、模型清单与关键推理加速源码（未拉取 B 站视频音轨）。

## 一、音色来源与合成路线

- **官方说明**：UP 主的初始音色并非真人录音，也不是 GPT-SoVITS 训练产物，而是先用阿里开源的 **Qwen3-TTS VoiceDesign**（`Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign`，Apache-2.0）通过文字描述“捏”出声线，再使用 **Qwen3-TTS Base**（`Qwen3-TTS-12Hz-1.7B-Base`，Apache-2.0）参考已有语音合成口播，并从口播中截取样本。[S-14][S-15][S-17]
- **随附参考音**：仓库附带 4 套 24 kHz 单声道 WAV + 同名 TXT 逐字稿（合计 25.28 秒），使用它们时无需安装 VoiceDesign：
  - `presets/基米-miao.wav`（4.00 秒，默认预设 ID `kimi`）
  - `examples/references/平稳讲解.wav`（8.80 秒）
  - `examples/references/晚安收尾.wav`（5.92 秒）
  - `examples/references/反转吐槽.wav`（6.56 秒）
- **声音使用许可（`presets/LICENSE.md`）**：全球、非独占、免许可费。
  - **允许**：复制、剪辑、复刻音色、合成语音、免费分享；用于视频、播客、游戏、有声故事等作品并获得收益。
  - **需事先书面同意**：出售/出租音色素材、音色包、预设、声纹或模型；提供付费配音平台、会员解锁、按量收费 API 或捆绑付费音色功能；收费代配。

## 二、HachiMic（哈基麦）技术架构与 For AI 设计

HachiMic 定位为**面向 AI Agent（For AI）的本地声音工作室**，无须 API Key、本地回环运行：

| 模块 | 实现与特点 |
|---|---|
| 推理后端 | Mac（Apple 芯片）：MLX 1.7B（4.54 GB）；Windows 11 x64：`cpu-06` / `cuda-06`（Qwen3-TTS 0.6B，2.52 GB）与 `cuda-17`（1.7B，4.54 GB） |
| 可选听写 | `SenseVoiceSmall INT8`（sherpa-onnx，约 240 MB），支持录音自动转写、语音提问与读音核对 |
| Windows 引导 | `voice.cmd` 在无 Python 机器上先用 PowerShell 5.1 做只读预检，再按 SHA-256 校验安装独立 `uv` + Python 3.12 + 锁定依赖（PyTorch `2.10.0+cu128`、Transformers `4.57.3`、`qwen-tts 0.1.1`） |
| 本地服务与安全 | 仅绑定 IPv4 回环；单工作线程串行队列；CLI 每次连接先做随机挑战认证，拒绝代理与重定向；所有命令支持 `--json` 输出 |
| Agent 接入方式 | `verify` / `say` / `speak` / `batch` / `transcribe` 单次调用；网页 `/talk` 短期信箱轮询（`listen` / `reply --turn --listen`）；`examples/codex_voice.py` 实验性 Codex `Stop` Hook 朗读（及社区 PR #5/#7 多 Agent 分音色朗读实践） |
| 全双工边界 | 官方文档明确声明**不要承诺自动监听、无限常驻或全双工**；`/talk` 属于“人工确认发送 + 播报期间按 Esc/按钮手动打断并回传 `played_ms`”的回合式半双工 |

来源：[S-15]

## 三、Windows CUDA 性能实测与本机 RTX 5060 源码核查

### 官方实测（Windows 11 + RTX 3060 Laptop 6 GiB，0.6B BF16）

来自 `qwen3-tts-turbo/docs/validation.md`（热运行中位数，单卡 BF16 + SDPA，种子固定）：[S-16]

| 稿件 | 音频时长 | 原版官方 SDK | Turbo CUDA Graph 加速 | 提速倍数 | 加速 RTF | 试听首个有效块 |
|---|---:|---:|---:|---:|---:|---:|
| 短稿 | 3.84 秒 | 13.00 秒 | 1.66 秒 | 7.82× | 0.43 | 498 ms |
| 长稿 | 9.60 秒 | 32.60 秒 | 4.11 秒 | 7.93× | 0.43 | 506 ms |

- **显存峰值（PyTorch 分配 / 保留）**：原 SDK 约 `2430–2876 MiB`；Turbo 完整合成约 `2504–3968 MiB`；含滑窗流式试听约 `2514–4316 MiB`。完整波形与随机状态和原 SDK 逐字节一致；流式试听为最近 90 帧滑窗近似解码。

### 源码级发现：本机 RTX 5060 Laptop（Blackwell SM 12.0）的硬限制

经直接核查源码：[S-15][S-16]

- `HachiMic/studio/cuda_predictor.py`（每帧 15 步残差码预测图）**未限制 SM 版本**，单卡 BF16 + 锁定版本即可尝试启用。
- 但 `HachiMic/studio/cuda_talker.py`（`build()` 函数，主模型 28 层图及依赖它的 `cuda_preview` 流式试听）和 `qwen3-tts-turbo/src/qwen_tts_turbo/_guard.py`（`check_model()`）均硬编码检查：`torch.cuda.get_device_capability() != (8, 6)`。
- **推断**：本机 RTX 5060 Laptop 为 Blackwell 架构（SM 12.0），在不修改源码的情况下，`qwen3-tts-turbo` 会直接整包透传原 SDK（RTF 偏慢），`HachiMic` 的 `main_graph` 与流式试听会显示 `unsupported`。不过其实现仅依赖标准 PyTorch CUDA Graph 与 SDPA，无 SM 8.6 专属核，后续若需评估可在本地实验放宽 SM 12.0 校验并重跑字节一致性检查。

## 四、对本项目的意义与定位

1. **解决“零版权风险原创音色”难题**：可用 Apache-2.0 的 `Qwen3-TTS-12Hz-1.7B-VoiceDesign` 离线通过文字描述生成专属原创 AI 音色（一次性生成，不拼实时速度），产出 5 秒参考音或 1–10 分钟干净无 BGM 语料，再交给 **GPT-SoVITS v2ProPlus** 做日常超高速推理与可选微调。同时哈基米随附的 4 段 WAV/TXT 也可在许可范围内直接用于零样本流程验证。
2. **TTS 引擎硬件对比结论（本机 RTX 5060 8GB）**：
   - **纯推理速度**：GPT-SoVITS v2ProPlus（4060Ti 官方 RTF ~0.028，推断本机 ~0.03–0.08）远快于 Qwen3-TTS（3060 原 SDK RTF ~3.40、Turbo 加速后 ~0.43，且本机 SM 12.0 默认被锁），对第一阶段响应速度与第二阶段全双工低延迟更有利。
   - **免训练轻松度**：Qwen3-TTS 0.6B 完全免微调、显存峰值 2.5–4.3 GiB 很稳；但 GPT-SoVITS v2ProPlus 在第一阶段先跑 5 秒 zero-shot 同样无训练显存压力。
   - **结论**：坚持 **GPT-SoVITS v2ProPlus 作为日常推理主力**，`Qwen3-TTS VoiceDesign` 作为离线原创捏声工具，`HachiMic` 作为备选引擎对比及工程架构参考。
3. **多 Agent 服务层参考**：HachiMic 的“本机回环 HTTP + 统一 JSON CLI + 串行队列 + 挑战认证 + 音色与宿主解耦”非常适合作为本项目第一阶段（TTS-only 多 Agent 底座）的接口与安全设计参考；但它不替代第二阶段基于 LiveKit Agents / Pipecat 的真全双工前台。
