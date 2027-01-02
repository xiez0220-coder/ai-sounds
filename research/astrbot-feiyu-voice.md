# 调研：astrbot_plugin_feiyu_voice

- 仓库：https://github.com/Esmerubphire/astrbot_plugin_feiyu_voice
- 调研日期：2026-12-30
- 引用编号：[S-05](../docs/archive/06-sources.md)
- 仓库概况（资料日期）：公开仓库，约 255 stars / 18 forks；创建于 2026-10-25，最近 push 2026-11-03；GitHub license 显示 Other/NOASSERTION。

## 定位

一个 **AstrBot 插件 + 本地 HTTP 声音服务**，可由 AstrBot、DeepSeek/DSH 的 HTTP/终端工具或其他 Bot 调用。不是 DSH 原生插件。

## 技术栈（README）

| 部分 | 技术 |
|---|---|
| 说话 TTS | `Fun-CosyVoice3-0.5B-2512` 的肥鱼模型；`cute`/`gentle` 两条声线；24kHz 输出 |
| 换声 | RVC v2、40kHz、HiFi-GAN；ContentVec 768 维、RMVPE、FAISS 索引 |
| 按谱唱歌 | MIDI/ABC + 中文歌词 → SoulX-Singer SVS → 肥鱼 RVC |
| 翻唱整曲 | 外部 MSST 等分离人声/伴奏 → RVC → 混音；服务无内置一键分离/混音 |
| 服务 | FastAPI、持久化任务、串行推理队列、Bearer 鉴权、上传/异步任务/下载 |

## 模型与授权

- Hugging Face TTS 模型页 `usedStorage` 约 7.45GB；RVC 模型约 142MB（API 资料日期数据）。
- 原始音频来自 B 站 UP 主 **星落落_oi**；仓库声明训练素材已获其授权用于项目声库训练（COPYRIGHT）。
- 仓库 NOTICE：本地撰写源码**没有统一许可**；Applio/SoulX-Singer 保留各自上游许可；RVC 模型标 `license: other` 并附 NOTICE。
- 这是**另一套肥鱼声库**，不是 DeepSeek 官方“贝壳”音色。

## 验证与局限

- VALIDATION.json：作者在 WSL + RTX 5090 Laptop 上跑过真实 HTTP 的 speech（cute/gentle）、voice-conversion、singing。
- 按谱 singing 需额外下载 SoulX-Singer 权重并配置已对齐参考；仓库不附带。
- DSH 原生工具桥接/播放器未提供、未验证；整曲翻唱依赖外部工具编排。
- AMD ROCm 尚无实体 A 卡验收；Intel XPU 为实验性，有贡献者报告。

## 对本项目的参考与结论

- 可借鉴它的“TTS / 换声 / 按谱唱歌分层”和“串行队列 + 通用 HTTP 服务”组织方式。
- 但它不作为本项目的 TTS 引擎：本项目已选 GPT-SoVITS v2ProPlus；它的音色/权重/许可也不是我们可直接复用的。
- 它侧面印证：**RVC 本身不会唱**；唱歌由 SVS 层先合成，再由 RVC 换音色。这和本项目把 GPT-SoVITS 定位为 TTS 层是同一思路。
- 本机 8GB 显存、16GB 内存、无 WSL；若将来想试它，建议先只启动一项能力（如 TTS 或 RVC），不要一上来全装。
