# 02 · GPT-SoVITS v2ProPlus 实操资料

> 官方仓库：https://github.com/RVC-Boss/GPT-SoVITS
> 资料日期：2026-12-30；以下“官方”均指仓库 README/LICENSE 或其中链接

## 一、能力与关键参数（官方 README）

| 项目 | 官方说明 |
|---|---|
| 零样本 TTS | 输入 **5 秒**人声参考音频即可做 TTS（zero-shot） |
| 少样本 TTS | 仅需约 **1 分钟**训练数据做微调，提升相似度和真实感（few-shot） |
| 跨语种 | 支持英语、日语、韩语、粤语、中文；可在与训练集不同语言上推理 |
| WebUI 工具 | 人声分离、自动切分训练集、中文 ASR、文本标注 |
| v2ProPlus | 属于 v2Pro 系列；README 称其显存略高于 v2、表现超过 v4，同时保持接近 v2 的硬件成本和速度 |
| 推理速度参考 | README 实测 RTF：4060Ti 约 0.028，4090 约 0.014（RTF≠端到端对话延迟） |

来源：[S-02]

## 二、预训练模型与版本

官方 README 的 V2Pro 升级说明列出需要下载的权重：

- `v2Pro/s2Dv2Pro.pth`
- `v2Pro/s2Gv2Pro.pth`
- `v2Pro/s2Dv2ProPlus.pth`
- `v2Pro/s2Gv2ProPlus.pth`
- `sv/pretrained_eres2netv2w24s4ep4.ckpt`

放置到 `GPT_SoVITS/pretrained_models` 对应目录；下载源见：
https://huggingface.co/lj1995/GPT-SoVITS

官方 README 当前还包含 V3/V4/V5 的说明和分支；本项目按要求固定在 **v2ProPlus**，不要混用其他版本的权重。README 中的 Windows 整合包链接名带 `v3lora-20250228`，安装前核对版本，避免把整合包版本误当 v2ProPlus。来源：[S-02][S-04]

## 三、安装（官方给出的 Windows 路径）

README 测试环境包含 Python 3.10 + PyTorch 2.5.1 + CUDA 12.4、Python 3.11 + PyTorch 2.7.0 + CUDA 12.8 等组合；Windows 安装命令为：

```powershell
conda create -n GPTSoVits python=3.10
conda activate GPTSoVits
pwsh -F install.ps1 --Device CU128 --Source HF-Mirror
```

说明：

- README 的 `install.ps1` 支持 `--Device CU126|CU128|CPU`、`--Source HF|HF-Mirror|ModelScope`、`--DownloadUVR5`。
- 本机是 RTX 5060 Laptop（Blackwell 架构、8GB 显存），建议优先考虑 CUDA 12.8 组合；具体轮子以安装脚本和实际环境为准。
- 需要 PowerShell 7 才有 `pwsh`；如果机器只有 Windows PowerShell 5.1，用对应入口或先安装 PowerShell 7。
- 需要 FFmpeg/ffprobe；README 提供了下载位置和 conda 安装方式。[S-02]

> 本机实测：目前没有 WSL 发行版，也没有 UV/FFmpeg/git 在 PATH；不过 GPT-SoVITS 官方支持 Windows 原生运行，WSL 不是必要条件。[S-13]

## 四、数据格式与准备流程（官方）

TTS 标注 `.list` 格式：

```text
vocal_path|speaker_name|language|text
```

语言码：`zh`（中文）、`ja`（日语）、`en`（英语）、`ko`（韩语）、`yue`（粤语）。

WebUI 微调流程（README）：

1. 填写音频路径
2. 切成小片段
3. 降噪（可选）
4. ASR 识别
5. 校对识别文本
6. 到训练页做微调

### 工程建议（不是官方要求）

- 目标音色先准备 **1–10 分钟**：官方最低约 1 分钟；数据越多、越干净，通常在相似度和稳定性上更好，但先小步验证。
- 单人、干净、无背景音乐/混响/明显剪辑；用 WebUI 的 UVR5、切片、降噪与 ASR 预处理。
- 先做 5 秒 zero-shot 确认音色和流程，再决定是否值得微调。
- 记录每次用的数据、参考音、版本、显存峰值与随机种子，见 [experiment-log 模板](../../templates/experiment-log.md)。

## 五、v2ProPlus 在本机的可行性判断

**本机快照（2026-12-30）**：RTX 5060 Laptop，`nvidia-smi` 显示 8151 MiB 显存；内存 15.8GB；C 盘约 82.9GB 空闲、D 盘约 84.7GB 空闲；WSL 未安装。[S-13]

- **结论**：可以尝试，但 8GB 显存对 v2ProPlus 微调偏紧。官方 README 没有给最低显存保证；社区有 8GB 显卡跑 GPT-SoVITS 微调的案例，但 v2ProPlus 的显存峰值需实测。
- 若 OOM：先关闭浏览器/游戏/其他模型，减小 batch、缩短片段长度；仍不行则考虑更轻版本或租用云端 GPU。
- 16GB 内存也比较紧，训练与 ASR 最好错开运行。
- 推理 RTF 很快不等于实时对话快：STT、LLM 首 token、TTS 首段和网络都要算进端到端延迟。

## 六、许可边界

- **代码**：MIT License（Copyright 2024 RVC-Boss）——允许使用、修改、再分发，需保留版权与许可声明。[S-03]
- **预训练权重**：来自第三方 Hugging Face 仓库，README 未把“MIT”当然地扩展到所有权重和第三方资产；下载页/各组件许可需单独核对。
- **训练数据/目标音色**：由你自行准备，必须另外确认采集、训练、发布和商用条款。见 [04-voice-licensing.md](04-voice-licensing.md)。

## 七、下一步操作清单

1. 选目标音色并填 [voice-source-checklist](../../templates/voice-source-checklist.md)。
2. 装 Python/CUDA 环境、GPT-SoVITS v2ProPlus、权重和 FFmpeg。
3. 跑 5 秒参考音 zero-shot，保存试听 WAV。
4. 准备 1–10 分钟数据，WebUI 切片/ASR/校对。
5. 微调；记录显存、耗时与听感。
6. 再决定是否做流式 TTS 封装、接 LiveKit/Pipecat。

## 来源

[S-02] GPT-SoVITS GitHub README · [S-03] LICENSE · [S-04] Pretrained models · [S-13] 本机硬件快照
