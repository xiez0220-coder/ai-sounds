# 调研：DSH 的 TTS 插件与全双工边界

- 调研日期：2026-12-30（本机）
- 引用编号：[S-11][S-12](../docs/archive/06-sources.md)

## dsh-ds-tts（社区插件）

- 插件页：https://dshplugin.online/plugins/liceses--dsh-ds-tts
- 仓库：https://github.com/liceses/dsh-ds-tts
- 定位：用 chat.deepseek.com 的官方朗读音色，支持贝壳（mira）、白浪（echo）、海星（stella）、暗潮（tide）；通过专用浏览器 CDP 投递文本，Node 直连官方 TTS 协议。
- 兼容性：资料日期时版本 0.1.1，peerDependencies/engines 为 `>=0.1.7-rc.1 <0.3`；本机 DSH 0.4.0-rc.2 会被拒绝加载。
- 前置：需使用专用浏览器登录 chat.deepseek.com；默认 `echo` 模式会向 DS 会话投递消息，消耗一次网页端模型回复与朗读额度。
- 结论：不选它作为 DSH 集成路径；若后续真要用四音色，必须等作者适配或自行做兼容评估，并接受登录/额度成本。

## 官方 Read aloud（已安装过、已实测）

- 包：`@deepseek-ai/dsh-read-aloud-bundle`；本机安装后插件管理器报告 `restart-required`（package-moved）。
- 官方 TTS provider `deepseek-tts` 的 voices 只列出：`stella`（海星）、`tide`（暗潮）。
- 实测（隔离 profile 调 provider，24kHz 单声道 16-bit）：
  - `stella.wav`：5.72 秒
  - `tide.wav`：5.24 秒
  - `mira`：被拒绝，错误 `Speech synthesis provider deepseek-tts offers no voice mira`
- 试听文本：“主人你好，我是鲸鱼娘。这是一段 DeepSeek 语音合成试听。”
- 产物：`%USERPROFILE%\Documents\deepseek-harness\default-workspace\tts_samples\`（`stella.wav`、`tide.wav`、`probe-log.json`）。

## 边界

- Read aloud 是逐段朗读已完成的助手回复，不是实时语音对话前台；不具备持续听、话轮检测、打断与回声处理。
- DSH 的 Agent 回合与工具调用延迟不适合放进实时语音同步环。
- 本项目把 DSH 定位为后台慢脑；语音前台另建（LiveKit/Pipecat）。
- 本记录为历史调研/实测；本机 DSH 版本与插件状态之后可能变化，重启/升级后应重新检查。
