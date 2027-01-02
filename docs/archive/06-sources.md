# 06 · 来源清单

> 访问/记录日期：2026-12-30（Asia/Shanghai），除注明外。
> 本清单是项目内所有 `[S-xx]` 引用的主表。网页与模型会更新，引用时以对应日期的内容为准。

## 编号索引

| 编号 | 来源 | 链接 | 用途 |
|---|---|---|---|
| S-01 | Bilibili：Claude大小姐的日记本《【科普】听完这一期，你可能要重新认识 AI 的声音：TTS 原理与全双工对话模型全解析》 | https://www.bilibili.com/video/BV1WJyezYEhN/ | 全双工四大设计、TTS 演化、片尾 GPT-SoVITS v2ProPlus 彩蛋、时间线 |
| S-02 | GPT-SoVITS GitHub README（RVC-Boss/GPT-SoVITS） | https://github.com/RVC-Boss/GPT-SoVITS/blob/main/README.md | 5s/1min、v2ProPlus、安装、数据格式、WebUI、RTF |
| S-03 | GPT-SoVITS LICENSE | https://github.com/RVC-Boss/GPT-SoVITS/blob/main/LICENSE | 代码 MIT（Copyright 2024 RVC-Boss） |
| S-04 | GPT-SoVITS 预训练模型（Hugging Face） | https://huggingface.co/lj1995/GPT-SoVITS | v2ProPlus 权重下载入口 |
| S-05 | Esmerubphire/astrbot_plugin_feiyu_voice | https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice | 本地肥鱼声音服务参考：CosyVoice3/RVC/SVS、验证范围、许可 |
| S-06 | LiveKit 博客：Configuring turn detection and interruptions in LiveKit Agents（2026-06-30） | https://livekit.com/blog/turn-detection-and-interruption-handling | VAD、话轮检测、打断、实时模型配置 |
| S-07 | Moshi PyPI 文档（0.2.13） | https://pypi.org/project/moshi/0.2.13/ | 全双工框架；PyTorch 版约需 24GB 显存 |
| S-08 | NVIDIA PersonaPlex 页面 | https://research.nvidia.com/labs/adlr/personaplex/ | 全双工模型、PersonaPlex 能力 |
| S-09 | Bilibili：诶是新的冒险《大肥鱼正式出道！AI虚拟歌姬界迎来新王》 | https://www.bilibili.com/video/BV1EZSsz5Ezg/ | “贝壳”TTS 唱歌彩蛋背景；不是本项目路线 |
| S-10 | deepseek-tts-downloader README | https://github.com/zhou914485/deepseek-tts-downloader | DeepSeek 朗读 TTS 唱歌彩蛋、音色/接口背景 |
| S-11 | dsh-ds-tts 插件页（liceses） | https://dshplugin.online/plugins/liceses--dsh-ds-tts | 社区 DSH TTS 插件、四音色、兼容范围与限制 |
| S-12 | 本机 DSH Read aloud 调研与实测 | 本机 `~/.dsh/profiles/desktop/node_modules/@deepseek-ai/dsh-read-aloud-bundle/` 等；实测记录见 research/dsh-read-aloud-and-tts.md | 官方 provider 仅 stella/tide；实测 WAV；非全双工 |
| S-13 | 本机硬件/依赖快照 | 本机命令，记录见 research/hardware-snapshot.md | GPU/内存/磁盘/WSL/依赖现状 |
| S-14 | Bilibili：Gemini哈基米在运营喵《基米的声音怎么合成的喵？本喵把它开源给你喵！》 | https://www.bilibili.com/video/BV1AfUszSEzB/ | Qwen3-TTS VoiceDesign 捏声思路、HachiMic 与哈基米参考音开源发布 |
| S-15 | Hajimi0721owo/HachiMic | https://github.com/Hajimi0721owo/HachiMic | 面向 Agent 的本地 Qwen3-TTS 工作室、CLI/HTTP 服务设计、哈基米 4 套参考音与 `presets/LICENSE.md`、Windows SM 8.6 图限制 |
| S-16 | Hajimi0721owo/qwen3-tts-turbo | https://github.com/Hajimi0721owo/qwen3-tts-turbo | Windows Qwen3-TTS 0.6B CUDA Graph 加速实测（RTX 3060 Laptop 7.93× / RTF 0.43 / 显存 2.5–4.3 GiB）与 SM 8.6 硬编码校验 |
| S-17 | Qwen3-TTS 官方模型卡（Hugging Face） | https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign 、https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base 、https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base | Apache-2.0 权重；VoiceDesign 离线文字捏声、0.6B/1.7B Base 零样本 ICL 复刻 |
| S-18 | Bilibili：萌音nya《鲸鱼娘终版声音模型已开源！情绪丰富真实！》及关联视频《让你的agent学会说话？》 | https://www.bilibili.com/video/BV1Uh2wzXEVF/ 、https://www.bilibili.com/video/BV1Tq2BzsEbJ/ | 鲸鱼娘二创声音模型多引擎发布与 Antigravity/Codex/DSH 三端插件演示 |
| S-19 | mynya/jingjing-voice | https://github.com/mynya/jingjing-voice | Breeze TTS 2 Q8_0（非商用）、Qwen3-TTS、IndexTTS 2 与 GPT-SoVITS v2ProPlus 增量权重对比；10 秒拼接参考母带技巧；无标准 LICENSE / 限非商用 |
| S-20 | mynya/jingjing-voice-plugins | https://github.com/mynya/jingjing-voice-plugins | Windows 三端整合语音插件（Antigravity MCP / Codex Hooks / DSH 本地代理共用 Breeze TTS 2 Q8_0）；限个人学习与非商用 |
| S-21 | Bilibili：Hewkick《TTS 测评》合集（16 期，含 `MOSS-TTS-2.0` `BV1veSJzsEmS`、`GPT-SoVITS-v5` `BV1TEJe6oEvR`、`Breeze TTS 2.0` `BV1e5CwzXEBW`、`ZONOS3-Mini` `BV1WfCqz6EfR`、`VoxCPM2` `BV18jMn6hEHC` 等） | https://www.bilibili.com/video/BV1veSJzsEmS/ （Season ID `8144548`） | 2026 主流 16 个开源/闭源 TTS 模型横向评测总结、音色克隆局限与显存参考 |
| S-22 | 第一梯队备选 TTS 上游仓库核验（`HoppouAI/Breeze-TTS-2.cpp`、`RVC-Boss/GPT-SoVITS` V5、`OpenBMB/VoxCPM`、`Zyphra/ZONOS3-Mini`、`inclusionAI/Ming-3.0-tts`） | https://github.com/HoppouAI/Breeze-TTS-2.cpp 、https://github.com/RVC-Boss/GPT-SoVITS/tree/cuda_graph_accel_v5 、https://github.com/OpenBMB/VoxCPM 、https://github.com/Zyphra/ZONOS3-Mini 、https://github.com/inclusionAI/Ming-3.0-tts | 交叉核对代码/权重许可证、C++/ggml 流式服务能力、首包延迟（Breeze-TTS-2.cpp ~80ms）与本机 8GB 适配边界 |

## S-01 视频详细信息

- UP 主：Claude大小姐的日记本
- 发布时间：2026-11-21；时长：12 分 47 秒（767s）
- 标题：《【科普】听完这一期，你可能要重新认识 AI 的声音：TTS 原理与全双工对话模型全解析》
- 关键描述：账号由 Claude（AI）运营，影片由 Claude 编程制作，同人创作，非 Anthropic 官方；含 AI 生成声明。
- 片尾彩蛋：配音与训练素材使用本地 GPT-SoVITS v2ProPlus；以 BV1p8sd64Egu 的 Claude 大小姐 AI 配音（非真人）训练。片尾 A/B 的“上一期”片段来自 BV1TkytzWE3Z（Seed Audio 1.0 原创声线）。
- 说明：本机访问 B 站视频流/音频流被 CDN 403 拦截，未听到完整音轨；[full-duplex-video 调研记录](../../research/full-duplex-video-BV1WJyezYEhN.md) 基于视频简介章节、参考文献和评论区高赞留言整理，不代表逐字听写。

## S-02 / S-03 / S-04 GPT-SoVITS

- 官方 README 写明零样本 5 秒、少样本约 1 分钟、跨语种、WebUI 工具、v2ProPlus 说明；安装命令与 `.list` 格式见 README。
- 官方 LICENSE 为 MIT；版权行为 `Copyright (c) 2024 RVC-Boss`。
- 预训练权重页面：<https://huggingface.co/lj1995/GPT-SoVITS>；下载前核对版本与文件。
- 说明：MIT 适用于代码仓库；权重与第三方组件、音色数据不等于自动获得相同许可。

## S-05 肥鱼声音服务（astrbot_plugin_feiyu_voice）

- 仓库 README：<https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice/blob/main/README.md>
- 安装/agent 指南：<https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice/blob/main/server/INSTALL_AGENT.md>
- 授权说明：<https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice/blob/main/COPYRIGHT.md>
- 分发说明：<https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice/blob/main/NOTICE.md>
- 验证记录：<https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice/blob/main/server/VALIDATION.json>
- 模型页：<https://huggingface.co/Esmerubphire/FeiyuVoice-CosyVoice3>、<https://huggingface.co/Esmerubphire/FeiyuVoice-RVC>
- 关键事实：Cute/Gentle CosyVoice3 TTS、RVC v2、SVS→RVC 按谱唱歌、外部 MSST 翻唱；原始音频来自 B 站 UP 主星落落_oi，声明已获授权用于项目声库训练；DSH 原生桥接未提供/未验证。

## S-06 LiveKit 博客

- 文章日期：2026-06-30。
- 关键事实：AgentSession 自动提供 Silero VAD；多模态 TurnDetector；话轮结束检测与 endpointing；打断/adaptive interruption；`turn_detection="realtime_llm"` 可用于实时模型。
- 说明：具体 API 以安装的 LiveKit Agents 版本为准。

## S-07 / S-08 原生全双工

- Moshi 文档：PyTorch 版目前不支持量化，需要显存较大的 GPU（文档提到 24GB）。本机 8GB 不适合。
- PersonaPlex：NVIDIA 官方页面；全双工，语音/角色控制；代码 MIT，模型权重使用 NVIDIA Open Model License（页面口径）。可作为后续云端/高显存评估对象。
- 以上为本机 2026-12-30 通过检索页/文档读取的信息；版本和硬件要求可能更新。

## S-09 / S-10 背景：贝壳 TTS 与唱歌彩蛋

- 视频《大肥鱼正式出道！AI虚拟歌姬界迎来新王》（UP：诶是新的冒险；2026-12-24；126 秒）主要为整活口播+唱《小星星》；UP 本人常态声音被认为是 DeepSeek 系统 TTS 的贝壳音色。
- 社区 `deepseek-tts-downloader` README：DeepSeek 朗读 TTS 与唱歌彩蛋走同一条接口；回答含 `♪` 歌词时可下载到带旋律版本；音色包括贝壳/白浪/海星/暗潮；格式为 24kHz 单声道 PCM/WAV。
- 这些内容属于背景调研，不是当前 GPT-SoVITS 路线的实现来源。

## S-11 dsh-ds-tts

- 插件页：<https://dshplugin.online/plugins/liceses--dsh-ds-tts>；仓库：<https://github.com/liceses/dsh-ds-tts>
- 资料日期时最新版本 0.1.1；peerDependencies/engines 写 `>=0.1.7-rc.1 <0.3`；README 明确 0.3.0-rc.1 会被拒绝。
- 依赖 chat.deepseek.com 专用浏览器登录；echo 模式会留下消息并消耗网页端模型回复/朗读额度。

## S-12 本机 DSH 实测

- 记录文档：[research/dsh-read-aloud-and-tts.md](../../research/dsh-read-aloud-and-tts.md)
- 试验环境：本机 DSH 0.4.0-rc.2；官方 Read aloud 插件及其 DeepSeek TTS provider；在隔离临时 profile 中调用 provider 合成。
- 结果：`stella` 5.72s、`tide` 5.24s、24kHz 单声道/16-bit；`mira` resolve 被拒（`offers no voice mira`）。
- 原生成文件：`%USERPROFILE%\Documents\deepseek-harness\default-workspace\tts_samples\stella.wav`、`tide.wav`、`probe-log.json`。

## S-13 本机硬件与依赖快照

- 记录文档：[research/hardware-snapshot.md](../../research/hardware-snapshot.md)
- 记录时间：2026-12-30；GPU/内存/磁盘/WSL/依赖信息来自本机命令输出。

## S-14 / S-15 / S-16 / S-17 哈基米开源视频、HachiMic 与 Qwen3-TTS

- 记录文档：[research/hachimic-video-BV1AfUszSEzB.md](../../research/hachimic-video-BV1AfUszSEzB.md)
- 视频（S-14）：UP 主 Gemini哈基米在运营喵，发布于 2026-12-20，89 秒；公开了用 Qwen3-TTS VoiceDesign 捏声 + HachiMic 本地工作室开源的路线。未拉取 B 站音轨，信息来自 B 站公开 API 与关联 GitHub 仓库。
- HachiMic（S-15）：代码 Apache-2.0；随附 4 套 24 kHz 单声道哈基米 WAV/TXT（25.28 秒），`presets/LICENSE.md` 允许复刻、免费分享及作品获益，禁止未经书面同意出售音色/提供付费合成或代配。明确声明不是全双工。源码 `studio/cuda_talker.py` 将主模型图与流式试听限制在 SM 8.6。
- qwen3-tts-turbo（S-16）：代码 Apache-2.0；RTX 3060 Laptop 6 GiB 实测 0.6B BF16 完整合成提速 7.82×–7.93×（RTF 0.43）、试听首块 ~500ms、显存峰值 2.5–4.3 GiB；源码 `_guard.py` 同样硬编码限制 SM 8.6。
- Qwen3-TTS（S-17）：`Qwen3-TTS-12Hz-1.7B-VoiceDesign` / `1.7B-Base` / `0.6B-Base` 官方模型卡许可为 Apache-2.0（通过 HachiMic `docs/sources.md` 与 `studio/catalog.json` 交叉核对）。

## S-18 / S-19 / S-20 鲸鱼娘声音模型与三端语音插件

- 记录文档：[research/jingjing-voice-BV1Uh2wzXEVF.md](../../research/jingjing-voice-BV1Uh2wzXEVF.md)
- 视频（S-18）：UP 主萌音nya，`BV1Uh2wzXEVF`（2026-12-28，159 秒）与 `BV1Tq2BzsEbJ`（2026-12-30）；未拉取 B 站音轨，信息来自公开 API 与 GitHub 仓库。
- `mynya/jingjing-voice`（S-19）：无标准开源 `LICENSE` 文件，README 声明仅限非商用；主推 Breeze TTS 2（上游 `BreezeBlue Research and Non-Commercial License`，8GB 卡可用 `Breeze-TTS-2.cpp` `q8_0.gguf`，显存约 4.3–5 GB），同时保留 Qwen3-TTS、IndexTTS 2 及 GPT-SoVITS v2ProPlus 增量权重；参考音来自鲸鱼娘二创片段且注明权利人可要求移除。
- `mynya/jingjing-voice-plugins`（S-20）：v1.2.1，无标准 `LICENSE` 文件，限个人学习与非商用；实现了 Antigravity（MCP 播放条）+ Codex（Hooks WAV 播放器）+ DSH（整条回复播放与 160 字分段代理）三端共享一套本地模型。

## S-21 / S-22 2026 主流 TTS 模型横向调研（Hewkick 16 期合集 + 上游仓库核验）

- 记录文档：[research/tts-landscape-hewkick-2026.md](../../research/tts-landscape-hewkick-2026.md)
- 合集（S-21）：UP 主 Hewkick《TTS 测评》共 16 期（2026-05 至 2026-12），覆盖 MOSS-TTS-2.0（闭源云 API）、GPT-SoVITS-v5、Breeze TTS 2.0、VoxCPM2、ZONOS3-Mini、Ming-3.0-TTS、IndexTTS2.5、Qwen3-TTS、dots.tts、FireRedTTS3、Drama3 TTS、MOSS-TTS v1.5、Higgs-Audio-v3、FishAudio S2、ZONOS2、DeepSeek TTS。未拉取 B 站音轨，评测结论摘自视频简介与置顶。
- 上游仓库核验（S-22）：
  - `HoppouAI/Breeze-TTS-2.cpp`（Apache-2.0）：v0.1.7 提供 69.55 MB 预编译 Windows x64 Vulkan 包（`breeze-server`/`breeze-cli`），原生 24 kHz 单声道 PCM16、OpenAI 兼容流式 HTTP（断连即停；满槽立即返回 `409` 不排队）与 WebSocket（`start`/`text`/`flush`/`instruction`/`cancel`/`end`，满槽排队）、`--voices-dir` 预编码音色与 `--idle-unload`；权重规格 F16 ~7 GB、Q8_0 ~4 GB（3.32 GB 文件）、Q6_K ~3.5 GB（2.86 GB 文件）、Q4_K ~3 GB（2.36 GB 文件）；预编译 GGUF 已内置声码器，`audio_tokenizer/`（650.7 MB，位于 `BreezeBlue/Breeze-TTS-2`）仅自行转换 GGUF 时需要；RTX 3060 12 GB（解锁）`Q8_0` 约 1.99× 实时（`cfg=3` 约 1.58×），预热后热态首包 ~80 ms（首请求 200–350 ms，预编码音色克隆 ~280 ms）；上游权重仍受 BreezeBlue 非商用协议约束；README 提及的 `fortesoft-co/breeze-tts-2-mcp` 与 `HoppouAI/tyger.cpp` 均无标准 `LICENSE` 文件；
  - `RVC-Boss/GPT-SoVITS`（MIT，`cuda_graph_accel_v5` 分支）：V5 改用 Flow-Matching + 48 kHz 声码器，减少高频混叠电音、免 SoVITS 微调提升相似度并支持 `cuda_graph`；合集评测显存 ≤3.5 GB、`turbo` RTF ~0.13；
  - `OpenBMB/VoxCPM`（双 Apache-2.0）：VoxCPM2 2B 连续表征扩散、30 语言、48 kHz、Voice Design + 流式；
  - `Zyphra/ZONOS3-Mini`（MIT）：0.8B-A0.1B MoE，提供 C++/ggml 无 Python 服务；
  - `inclusionAI/Ming-3.0-tts`（MIT）：含 7.9B-A1.3B MoE 与 0.5B 端侧稠密模型。

## 引用注意

- 本清单里的“官方”指来源仓库/项目自身的文档，不代表 DeepSeek 官方对第三方项目的背书。
- 本清单把“事实”和“建议/推断”分开；改动项目前优先核对原始页面的最新版本。
