# 05 · DSH 接入（DSH 只是接入端之一）

> 资料日期：2026-12-30

## 结论

DSH 是本项目**可选的接入端之一**，不是项目的核心或唯一目标。本项目要做的是多 Agent 共享的本地声音底座：DSH、AstrBot、MCP/HTTP/CLI 客户端等都可以用同一套 TTS/全双工能力。

对 DSH 而言，它适合做**后台大脑和工具执行器**，不适合直接充当毫秒级全双工语音前台。DSH 的现有朗读/语音输入能力不进入核心语音层；核心语音环路在 DSH 外部实现，DSH 只在需要文件、工具、长任务或知识时作为可选的适配器被调用。多 Agent 接入方式见 [07-agent-integrations.md](07-agent-integrations.md)。

## DSH 已验证的语音现状

### 官方 Read aloud

- 已评估过上轮会话中安装的 `@deepseek-ai/dsh-read-aloud-bundle`（版本/目录见本机记录）。
- 其 DeepSeek cloud TTS provider 只声明两个音色：`stella`（海星，女声）、`tide`（暗潮，男声）；`mira`（贝壳）被拒绝，错误信息为 `Speech synthesis provider deepseek-tts offers no voice mira`。
- 实测生成：`stella.wav`（5.72 秒，24kHz 单声道）、`tide.wav`（5.24 秒）；测试文本为“主人你好，我是鲸鱼娘。这是一段 DeepSeek 语音合成试听。”
- 产物位置：`%USERPROFILE%\Documents\deepseek-harness\default-workspace\tts_samples\`（`stella.wav`、`tide.wav`、`probe-log.json`）。
- 局限：这是“朗读已完成的助手回复”的按段语音合成，不是实时全双工；不提供原生话轮检测、打断、回声处理。

来源：[S-12]

### 社区 `dsh-ds-tts`

- 社区插件 `dsh-ds-tts`（liceses）声称使用 chat.deepseek.com 的官方朗读接口，支持贝壳/白浪/海星/暗潮四个音色。
- 其最新版本（资料日期时 0.1.1）声明兼容 `>=0.1.7-rc.1 <0.3`；本机 DSH 0.4.0-rc.2 会被兼容检查拦截。
- 它需要专用浏览器登录 chat.deepseek.com，且 `echo` 模式会向 DS 账号会话投递消息并消耗网页端回复/朗读额度。
- 因此不作为本项目的 DSH 集成依赖；仅作为背景资料。

来源：[S-11]

### 贝壳 TTS 唱歌彩蛋（背景）

- “大肥鱼正式出道”视频里的“唱歌”基本可判断为 DeepSeek 朗读 TTS 的唱歌彩蛋/抽卡效果，而非 VOCALOID 声库；社区 `deepseek-tts-downloader` README 记录了带 `♪` 歌词会得到带旋律版本的事实。
- 不足：不能按谱精确控制；并不与 GPT-SoVITS 本地训练路线直接相关，仅用于理解“为什么之前没选贝壳”。

来源：[S-09][S-10]

## 推荐集成架构

```text
用户麦克风
   │ WebRTC
   ▼
LiveKit Agents / Pipecat（前台；VAD/话轮检测/打断/流式）
   ├─ STT → LLM 流式（DeepSeek API 或其它可替换后端）→ GPT-SoVITS TTS 流式/分块
   │
   └─ 复杂任务 → 后台调用
                   ├─ DSH / AstrBot / 其它 Agent 或工具服务（文件、检索、执行任务）
                   └─ 结果回到前台，短暂垫话后继续播报
```

### DSH 侧需要做/尚未做

- DSH 接入是本项目的一个适配器分支；不实现它不影响核心 TTS/全双工能力，也不影响 AstrBot、MCP 或 HTTP/CLI 接入。
- **第一阶段（TTS-only）**：只需要薄适配器/CLI/HTTP 调用第一阶段本地语音服务即可让 DSH 用上本项目音色；不需要改动核心语音层。
- **第二阶段（全双工后台慢脑）**：需要在 DSH 外侧提供一个可调用的接口（HTTP/本地进程/MCP 等）暴露“给任务、拿结果/流式状态”。DSH 的会话是回合制 Agent 循环，会包含模型思考与工具调用延迟，不能放在实时语音的同步路径上。
- 本仓库尚无现成 DSH 工具桥接或播放器；此前调研的 `astrbot_plugin_feiyu_voice` 只提供 AstrBot 插件和通用 HTTP 服务，`HachiMic` 则提供了本机回环 HTTP + JSON CLI 与 Codex `Stop` Hook 示例，可作参考。[S-05][S-15]
- 如后续要在 DSH UI 内“点一下说话”，需要另写 DSH 客户端插件，不在第一阶段核心范围。

## 语音前台的替代方案

如果不想自己搭 LiveKit/Pipecat：

- 先用全双工 API 服务做原型（GPT-Live 1.1 等，来自视频时间线；可用性/价格需另查）[S-01]
- 但若要与 GPT-SoVITS 音色配合，仍需一条可调用本地 TTS 的管线，不能仅靠云端语音 API。

## 来源

[S-01] 视频 · [S-05] 肥鱼声音仓 · [S-09] 大肥鱼出道视频 · [S-10] DeepSeek TTS 下载器 · [S-11] dsh-ds-tts · [S-12] 本机 DSH 调研 · [S-15] HachiMic
