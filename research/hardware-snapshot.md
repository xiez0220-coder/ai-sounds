# 硬件与依赖快照

- 记录日期：2026-12-30（Asia/Shanghai）
- 引用编号：[S-13](../docs/archive/06-sources.md)
- 来源：本机 PowerShell/WMI、`nvidia-smi`、`wsl --list --verbose`、`Get-Command` 输出

## 硬件

| 项目 | 观测值 |
|---|---|
| GPU | NVIDIA GeForce RTX 5060 Laptop GPU；`nvidia-smi` 显示 8151 MiB 显存 |
| 驱动 | 32.0.15.9201（Win32_VideoController 报告） |
| 系统内存 | 15.8GB 可见 |
| C: 空闲 | 约 82.9GB |
| D: 空闲 | 约 84.7GB |

> 同时存在 Parsec/MuMu/Oray 的虚拟显示适配器；训练时使用 NVIDIA GPU。

## 工具与系统

| 项目 | 观测值 |
|---|---|
| WSL 发行版 | 未安装（`wsl --list --verbose` 报未安装/需要 `wsl --install`） |
| `uv` | PATH 中缺失 |
| `ffmpeg` | PATH 中缺失 |
| `git` | PATH 中缺失 |
| `pnpm` | PATH 中缺失（DSH 内部插件管理器另有 pnpm 可用） |
| Python（用户环境） | Python 3.12 可用（此前音频分析使用过；这不等同于 GPT-SoVITS 所需环境） |

## 对 GPT-SoVITS 路线的影响

- 官方 README 有 Windows 原生安装路径（`install.ps1` + CUDA），所以 **WSL 不是 GPT-SoVITS 的硬前置条件**；但需要补齐 Python 环境、CUDA 轮子、FFmpeg/ffprobe。
- `nvidia-smi` 显示 8GB 级显存，v2ProPlus 微调可能 OOM；官方 README 没有给最低显存保证，需先做 zero-shot，再小数据微调实测。
- 15.8GB 内存下，训练、ASR、浏览器/游戏同时开会比较紧；建议串行运行。
- D 盘空间足够放 GPT-SoVITS 代码、Python 环境和 v2ProPlus 权重（具体依赖版本不同有差异）；训练前保留充足空间。
- 以上是快照，不代表之后不变；正式安装前应重新检查。
