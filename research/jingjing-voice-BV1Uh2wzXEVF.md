# 调研：鲸鱼娘终版声音模型（jingjing-voice）与三端语音插件（jingjing-voice-plugins）

- 视频 1：《鲸鱼娘终版声音模型已开源！情绪丰富真实！》
  - UP 主：萌音nya（mid: `548945918`）
  - BVID：BV1Uh2wzXEVF；发布时间：2026-12-28 23:33:40；时长：159 秒
  - 链接：https://www.bilibili.com/video/BV1Uh2wzXEVF/
- 视频 2：《让你的agent学会说话？一句话三端通用，那你也有地方用上鲸鱼娘语音【B站AI创造公开赛】》
  - BVID：BV1Tq2BzsEbJ；发布时间：2026-12-30 05:20:42
  - 链接：https://www.bilibili.com/video/BV1Tq2BzsEbJ/
- 关联仓库：
  - https://github.com/mynya/jingjing-voice（无标准 `LICENSE` 文件；资料日期约 134 stars / 11 forks）
  - https://github.com/mynya/jingjing-voice-plugins（无标准 `LICENSE` 文件；资料日期 v1.2.1）
- 调研日期：2026-12-30
- 引用编号：[S-18][S-19][S-20](../docs/archive/06-sources.md)

## 访问范围说明

本次通过 B 站公开 API 获取两支视频的元数据、简介、标签与高赞/置顶评论，并通过 GitHub API 核验了两个仓库的文件树、`README.md` 与 `refs/text.tsv`（未拉取 B 站视频音轨，尚未深读插件源码实现细节）。

## 一、声音模型与多引擎矩阵（mynya/jingjing-voice）

仓库提供多套参考音（含两套 10 秒多句等响度拼接参考母带 `ref_jing_xie_10s.wav` / `ref_jing_10s.wav`）、推理脚本、部分增量权重，围绕同一角色对比了 4 条 TTS 引擎：

| 方案 | 底模与本机适配 | 特点与工程要点 | 许可边界 |
|---|---|---|---|
| **Breeze TTS 2（当前主推）** | 上游 3B（满血 BF16 约 7.7 GB，建议 12GB+ N 卡）；8GB 卡可用 `Breeze-TTS-2.cpp` + `breeze-tts-2-q8_0.gguf`（约 3.3–3.57 GB，显存约 4.3–5 GB，Vulkan/CUDA） | 长句活人感、自然呼吸停顿、支持 `[笑]`/`[叹气]` 及多种情绪 style；作者实测 `cfg_scale=2` + **10 秒多句拼接参考母带** 可有效防止强情绪下变声 | 上游采用 `BreezeBlue Research and Non-Commercial License`（**仅限研究与非商业用途**） |
| **Qwen3-TTS（清晰版）** | `Qwen3-TTS-12Hz-1.7B-Base`（或 `0.6B-Base` 低内存验证） | 日常聊天咬字稳定；无微调权重，通过 `mood.py`/`render.py`/`clarity.py` 控制参考音与均衡 | Qwen3-TTS 权重为 Apache-2.0 |
| **IndexTTS 2** | `IndexTeam/IndexTTS-2` + 情绪参考音（另含 `r4`/`r8` 实验注意力适配器） | 情绪对照清晰；实验适配器存在吞字或不自然现象 | 须遵守随附 IndexTTS 中英文协议 |
| **GPT-SoVITS v2ProPlus（旧版归档）** | 配套 `s2Gv2ProPlus.pth` + `weights/jing-ab.safetensors` 等 GPT 增量权重 | 无需从零微调即可直接在 GPT-SoVITS v2ProPlus 上复现角色声线 | 上游 GPT-SoVITS 代码 MIT；增量权重与素材见下文授权边界 |

来源：[S-19]

## 二、三端整合插件（mynya/jingjing-voice-plugins）

该仓库面向 Windows x64，将一套本地 **Breeze TTS 2 Q8_0** 模型同时接入了三个客户端，且三端共享模型与音色配置（模型按需加载）：[S-20]

| 客户端 | 播放与集成机制 |
|---|---|
| **Antigravity** | 通过 MCP 工具在回复中展示播放条，手动模式点击后合成 |
| **Codex** | 通过 `SessionStart` 与 `UserPromptSubmit` Hooks 提醒 AI 在回复末尾附 WAV 播放器，自动略去不适合朗读的代码 |
| **DeepSeek Harness（DSH）** | 本机缓存代理，整条回复生成完播放（支持取消/停止/重播），超过 160 字在内部按段合成后拼接为单份 WAV（上限 8000 字） |

- 自动语气：本地按整条回复词句加权匹配情绪，不额外调用大模型。
- 运行前置：Windows x64、10 GiB 空间、支持 Vulkan 的显卡、Python 3.9+；Antigravity 与 DSH 需 Node.js 22.13+。

## 三、授权边界与本项目的隔离使用策略

- **仓库与参考音现状**：两个仓库均**无标准开源 `LICENSE` 文件**，README 明确限定**仅限个人学习与非商业用途**（非商业转载/分享需附原作者 `@萌音nya` 与原仓库地址）；参考音来自鲸鱼娘二创视频片段，且 README 明确提示“公开可下载不代表取得第三方素材的商业授权。权利人可通过 Issue 指明文件名请求更正或移除”。[S-18][S-19][S-20]
- **在本项目中的定位（私有自用 vs 公开仓库彻底隔离）**：
  1. **当前本机个人非商用阶段**：可在本地私有数据目录试用（包括验证 Breeze TTS 2 Q8_0 的情绪效果，或直接测试其 `s2Gv2ProPlus` 现成增量权重），**严禁将音频素材与权重提交进本项目仓库**（通过目录隔离与 `.gitignore` 管控）。
  2. **未来公开本项目时**：公开仓库只包含自有代码、文档与**授权完全干净的可公开音色**（如 `Qwen3-TTS VoiceDesign` 离线自捏原创声线或明确允许公开的开源音色），不打包、不分发本仓库的音频或衍生权重。
  3. **长期工程借鉴**：
     - 迁移“**10 秒多句等响度拼接参考母带**”技巧来提升我们自有合规音色在强情绪下的稳定性；
     - 借鉴 `jingjing-voice-plugins` 同时适配 **Antigravity（MCP）+ Codex（Hooks）+ DSH（本地代理）** 的三端薄适配思路，落实到第一阶段的多 Agent 复用层（P1.4）。
