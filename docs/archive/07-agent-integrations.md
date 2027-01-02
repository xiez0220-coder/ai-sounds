# 07 · 多 Agent 接入规划

> 资料日期：2026-12-30
> 状态：规划中，尚未实现任何 Agent 适配器

## 定位

**AI Sounds 是多 Agent 共享的本地声音底座，不是 DSH 专用音色插件。**

- 核心只实现一次：GPT-SoVITS 音色、TTS 服务、全双工语音前台、声学/打断能力。
- 接入端可以有多个：DSH、AstrBot、MCP 客户端、HTTP/CLI 脚本、桌面宠物、其他 Agent 框架。
- DSH 是当前优先验证的接入端之一，但它的会话、插件和朗读机制不进入核心层。

核心原则：**少造轮子（优先复用开源社区方案）、Agent 可替换、语音服务不绑定宿主、不按 Agent 复制模型与音色。**

在接入每个 Agent 前，优先检索并评估社区已有插件/MCP Server/Hook 脚本（如 `HachiMic`、`jingjing-voice-plugins`、`astrbot_plugin_feiyu_voice` 等）；能直接配置复用的不重写，必须自写时只做最薄的协议翻译层。

## 两种接入模式（对应两个项目阶段）

### 模式 A · TTS-only（第一阶段核心，不要求全双工，最容易让多个 Agent 共用）

```text
任意 Agent / 脚本（DSH / AstrBot / Codex / Antigravity / MCP / 桌面宠物）
      │ 文字请求（voice profile、可选语速/风格；预留 stream / cancel）
      ▼
[Agent 无关的本地语音服务] ──► GPT-SoVITS v2ProPlus（引擎可插拔）──► 24 kHz 单声道 PCM16 / WAV
```

适合：回复朗读、通知播报、工具返回音频、批量配音、多 Agent 分音色任务反馈（如 `HachiMic` 社区给 Codex / Dot / Antigravity 分别绑定不同音色的实践）。[S-15]

### 模式 B · 全双工语音前台（第二阶段叠加，前台与后台大脑解耦）

```text
麦克风/扬声器 ⇄ [Voice Front-end: LiveKit / Pipecat]
                       ├─ VAD / 话轮检测 / 打断 / 回声处理
                       ├─ 流式 STT → LLM → GPT-SoVITS TTS
                       └─ Agent/LLM 后端适配器（可替换）
                                  ├─ DeepSeek API（对话）
                                  ├─ DSH（文件、工具、长任务）
                                  └─ AstrBot / 其他 Agent / 自定义工具服务
```

适合：需要实时对话、打断、接话的桌面/浏览器语音助手。前台不依赖哪个 Agent；后台只提供“思考/工具/知识”的适配器。

## 核心接口（规划，尚未实现）

> 以下是接口设计方向，不是已发布 API；实现时应另行写 OpenAPI/文档与权限模型。

### 语音服务（第一阶段需为第二阶段预留的约定）

- 统一音频格式：内部统一 `24 kHz / 单声道 / PCM16`（WAV 落盘与实时 PCM 流一致，避免二期重采样）。
- 合成语音：文字 + `voice_profile` + 可选语速 → 音频；第一阶段可默认按句返回 WAV，但协议与推理线程须预留 `stream`（分块输出）和 `cancel`（取消标记中断当前推理），供第二阶段打断复用。
- 引擎解耦：`voice_profile` 与推理后端分离，主力用 GPT-SoVITS v2ProPlus，保留切换/对比其他引擎（如 Qwen3-TTS）的能力。
- 列出音色/声线：让不同 Agent 能发现可用 `voice_profile`。
- 任务状态/取消/结果下载：单工作线程串行队列兼容 8GB 显卡；TTS、换声、按谱唱歌若采用不同引擎，按能力拆分。
- 鉴权与安全边界：默认仅绑定 IPv4 本地回环；CLI/客户端鉴权可借鉴 `HachiMic` 的随机挑战与只读预检机制；若未来暴露到局域网须独立鉴权与并发限制。[S-15]

### Agent 适配器

- 每个 Agent 一个薄适配器：把该宿主的工具/消息接口翻译成语音服务的请求；不在适配器里复制模型。
- 需要处理：流式状态、取消/打断、并发队列、错误回传、访问控制。
- 支持“后台慢脑”时，应有“给任务→异步取结果/流式状态”的协议；实时前台不阻塞等待长任务。

## Agent 接入矩阵（规划）

| 接入端 | 推荐接入方式 | 当前状态 | 备注 |
|---|---|---|---|
| DSH | DSH 工具/插件或本地缓存代理调用本地语音服务；第二阶段可另作后台慢脑 | 未实现，仅有调研 | 官方 Read aloud 仅 stella/tide（见 [05](05-dsh-integration.md)）；可参考 `jingjing-voice-plugins` 的 DSH 整条播放与 160 字分段代理模式 [S-20] |
| Codex / Antigravity / Claude Code 等本机 Agent | 直接调用统一 CLI（`--json`）或通过 Hook/MCP 触发朗读 | 未实现 | 可借鉴 `HachiMic` 的统一 CLI 与 Codex `Stop` Hook [S-15]，以及 `jingjing-voice-plugins` 的 Antigravity MCP 播放条 + Codex `SessionStart`/`UserPromptSubmit` Hooks 方案 [S-20] |
| AstrBot | AstrBot 插件调用本地语音服务（可参考 `astrbot_plugin_feiyu_voice` 的插件组织方式） | 未实现 | 通用本地服务的自然接入方，不依赖肥鱼声库本身 |
| MCP-capable Agent | 提供 MCP server / 工具，暴露 `speak`、`list_voices` 等 | 未实现 | 可让支持 MCP 的桌面 Agent 共用音色 |
| HTTP / CLI 调用方 | 直接调用本地 HTTP API 或 CLI | 未实现 | 无宿主依赖，适合自动化脚本与测试 |
| 桌面宠物 / 其他前端 | 本地 HTTP/WebSocket 接入 | 可选 | 与全双工前台共享同一语音服务 |
| LiveKit / Pipecat 全双工前台 | **第二阶段**独立前台，Agent 后端通过适配器插入 | 未实现 | 前台不绑定单一 Agent，消费第一阶段本地 TTS 服务 |

参考资料：[S-05]（AstrBot 插件形态参考）、[S-12]（DSH 语音现状调研）、[S-15]（HachiMic 的 CLI/HTTP/多 Agent 接入参考）、[S-20]（`jingjing-voice-plugins` 的 Antigravity + Codex + DSH 三端接入参考）。

## 实施优先级（两阶段）

### 第一阶段（TTS-only 多 Agent 底座，不要求全双工）
1. **通用本地 TTS 服务 + CLI（JSON 输出）**：先解决“任何 Agent 都能调同一个本地音色”，并预留 `24 kHz 单声道 PCM16`、`stream` 与 `cancel`。
2. **至少两个接入方验证复用**：例如 DSH + 一个非 DSH 接入端（优先 CLI/MCP 脚本、Codex/Antigravity 或 AstrBot 插件），验收“同一个音色资产、同一套服务、两种宿主都能调用”。

### 第二阶段（叠加全双工）
3. **全双工语音前台**：LiveKit/Pipecat + 流式 STT/LLM + 消费第一阶段 TTS 服务的流式/取消接口 + 可插拔后台慢脑（DSH 作为可选后台之一）。
4. **扩展更多 Agent**：按需增加桌面宠物或其他框架适配器。

## 非目标 / 不变量

- 不重复造轮子：优先复用开源社区已有的服务入口、MCP Server、Hook 脚本与客户端插件，不从零重写社区已解决的通用基础设施。
- 不做 DSH 专用；不把 DSH 的 Read aloud 或会话机制当作核心依赖。
- 不为每个 Agent 复制一份 GPT-SoVITS 权重、音色或训练数据集。
- 不把 Agent 框架（DSH、AstrBot 等）的专有消息格式泄漏进核心语音服务。
- 任何接入方都不得绕过音色授权、AI 生成声明和滥用限制。

## 待确认的工程问题

- 各 Agent 的工具协议/流式协议不同，需要薄适配器的边界定义。
- 单机 8GB 显存下，TTS、STT、全双工前台同时运行的排队与并发策略。
- 多个 Agent 共享一份音色时的权限与审计（谁调用了哪个 voice profile）。
- 全双工前台的后台大脑适配器优先支持哪些（DeepSeek API / DSH / 其他）。
- 是否先做 MCP 还是 AstrBot 插件作为第一个“非 DSH”验证端。

## 相关文档

- [01-route.md](01-route.md) — 总体架构
- [03-full-duplex.md](03-full-duplex.md) — 全双工实现
- [05-dsh-integration.md](05-dsh-integration.md) — DSH 接入现状
- [06-sources.md](06-sources.md) — 来源
