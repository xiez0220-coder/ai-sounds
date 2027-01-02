# 调研：大肥鱼出道视频与“贝壳”TTS 唱歌

- 标题：《大肥鱼正式出道！AI虚拟歌姬界迎来新王》初音未来，请迎接你们的新对手！
- UP 主：诶是新的冒险
- BVID：BV1EZSsz5Ezg
- 链接：https://www.bilibili.com/video/BV1EZSsz5Ezg/
- 时长：126 秒；发布时间：2026-12-24
- 调研日期：2026-12-30
- 引用编号：[S-09][S-10](../docs/archive/06-sources.md)

## 调研结论（推断）

视频的角色“王活 / 鲸鱼 Huo”是 AI 大肥鱼人设，口播与唱段用同一类系统 TTS 声线。结合：

- UP 主日常声音被其他创作者描述为系统音色；
- 社区 `deepseek-tts-downloader` README 说明 DeepSeek 官方朗读接口在回答含 `♪` 歌词时可输出带旋律的唱歌版本；
- 社区实测和评论区反馈“有旋律但音高不稳、需要多次抽卡”；

可以**推断**该视频的唱段主要是 DeepSeek 官方朗读 TTS 的“贝壳”音色在唱歌彩蛋模式下生成，再经剪辑/混音；这不是 VOCALOID 声库，也不是本项目要走的 GPT-SoVITS 路线。

> 说明：该判断是研究推断，UP 主未公开制作手记；不属于本项目执行依据。

## 与本项目的关系

- 它解释了“为什么不能用 DSH Read aloud 直接复现”：官方 Read aloud 只暴露 stella/tide（海星/暗潮），且是朗读接口；贝壳唱歌彩蛋在 chat.deepseek.com 侧，不是 DSH 官方 Read aloud 的可选项。
- 本项目的目标是用可训练的本地 GPT-SoVITS 做可控制、可复用的音色，与“TTS 偶发唱歌”是两条路线。
