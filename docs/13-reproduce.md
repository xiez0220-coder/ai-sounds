# 一、二期命令与复验索引

日常操作和实机步骤见[本机手册](10-run.md)，历史结果及判断依据见[一期记录](11-phase1.md)、[二期记录](12-phase2.md)和[验收标准](archive/09-development-plan.md)。只核对现有证据时，设置变量后直接到「复核已有批次」。

## 环境与约定

在项目根目录用 PowerShell 逐项执行。以下按默认安装配置。自定义安装时将前两行换为对应的 `$env:AI_SOUNDS_RUNTIME` 和 `$env:AI_SOUNDS_PRIVATE`。

```powershell
$Rt = 'D:\AI-Sounds-Runtime'
$Data = 'D:\AI-Sounds-Private'
$Py = "$Rt\env\speech\Scripts\python.exe"
$Node = "$Rt\engines\dsh-0.4\node_modules\node-win-x64\bin\node.exe"
$Checks = "$Data\checks"
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$OutputEncoding = [Text.UTF8Encoding]::new($false)
```

- 下文批次目录均相对 `$Checks`，如 `dual-*`。传参用完整目录名，无需盘符。默认查批次内 `result.json`，有 `progress.json` 只代表已有进度。核对完成标记、失败项和分母后再接下一步。
- 模型、浏览器与并发实验建议串行执行，避免争用显存。浏览器测试使用静音 Chrome 和合成输入。真人复验、`--listen` 和 `--play` 会使用实际音频设备，单独进行。
- 终端也可能显示原文、路径或连接码。`$Data` 内的凭据、音色、WAV、日志、截图和逐条记录留在本机，分享前只取脱敏统计。服务仅用于可信本机回环。

## 部署与检查

已安装时运行首行。全新部署先按手册确认模型条款和依赖，再用第二行联网安装。`-SkipDsh` 跳过隔离宿主，此时 JS 单测可把 `$Node` 改为本机 Node 24 的路径。`-Diagnostics` 额外安装或核验早期对比组件。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1 -VerifyOnly
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1 -AcceptModelTerms
```

显示 `AI Sounds is ready` 后做单测。以下底层步骤通常已由安装器完成，仅在单独核查或分步重建时选用。

```powershell
& $Py -m tools.provision --verify-only
$asset = Get-Content .\tools\assets.json -Raw -Encoding UTF8 | ConvertFrom-Json
$vad = $asset | Where-Object file -eq 'models/silero_vad.onnx'
& $Py -m tools.fetch $vad.url (Join-Path $Rt $vad.file) $vad.size $vad.sha256
& $Py -m tools.voice design --seed 2027
& $Py -m tools.voice encode --seed 2027
& $Py -m aisounds.dsh prepare
```

`provision` 去掉 `--verify-only` 会下载、校验和解包清单资源，可加 `--diagnostics`。`fetch` 示例只取清单中的 VAD 文件并验摘要，可用 `--workers 6 --block 16` 指定并发数和分块 MiB。仅在合成测试音色未建档时执行 `voice` 两步，先检查 `$Data\voices\ref`，再生成 `voices\qinghe.breeze`、`licenses\qinghe.json` 和 `checks\a02.json`。清禾限本机个人非商业测试。`prepare` 只更新隔离目录 `engines\dsh-0.4` 的适配器与 `speech.yml`。

```powershell
& $Py -m pytest -q -p no:cacheprovider
& "$Rt\env\speech\Scripts\ruff.exe" check --no-cache aisounds tools tests
& "$Rt\env\speech\Scripts\ruff.exe" format --check --no-cache aisounds tools tests
& $Node --test tests/assessment.mjs tests/audio_bus.cjs tests/echo.cjs tests/echo_replay.cjs
```

这些检查在终端汇报结果。失败时先按测试名定位，再进行集成测试。

## 启动、调用与退出

双击 `启动语音对话.cmd`、`仅启动朗读.cmd` 或 `停止语音服务.cmd` 可执行对应操作。CLI 示例先启动一期，再验证两种宿主。切换阶段会中断当前请求。

```powershell
& $Py -m aisounds.launch --phase 1 --no-browser
& $Py -m aisounds.server status
& $Py -m aisounds doctor --json
& $Py -m aisounds voices --json
$rid = [guid]::NewGuid().ToString('N')
$rid
'测试本地朗读。' | & $Py -m aisounds --client codex speak --stdin --voice-id qinghe --request-id $rid --json
'测试第二个宿主。' | & $Py -m aisounds.dsh speak --stdin
```

两条 `speak` 默认只在 `$Data\outputs` 生成 WAV。客户端可选 `--client codex` 或 `--client dsh`。真实 DSH 注册链用 `aisounds.dsh`。需要取消时，在另一窗口设置 `$Py`，用 `$rid = Read-Host '在途请求标识'` 输入上面打印的值，再运行 `& $Py -m aisounds --client codex cancel $rid --json`。

- `& $Py -m aisounds.launch --phase 2` 打开工作台。仅在私密终端需要手动连接时加 `--print-code`。`& $Py -m aisounds.launch --stop` 退出。
- 前台调试可单独运行 `& $Py -m aisounds.server serve --phase 2 --idle-seconds 180`，另一窗口用 `& $Py -m aisounds.server stop` 结束。指定端口可给 `launch` 和 `server` 加 `--port`，客户端同步设置 `$env:AI_SOUNDS_PORT`，默认 17860。

## 复核已有批次

下列命令按本次交付清单选择批次。只需核对整份报告时直接到下一节，避免刷新逐项报告。新跑实验后用终端打印的批次名替换相应变量。审计可能刷新同名派生报告。缺少原始批次时保留缺证结论，不要给新数据改名冒充历史批次。

```powershell
$runs = Get-Content -LiteralPath '.\docs\validation\runs.json' -Raw -Encoding UTF8 | ConvertFrom-Json
$reg = $runs.regression
$dual = $runs.dual
$gw = $runs.gateway
$qing = 'bank-20270101-005940'
$hui = 'bank-20270101-015414'
$lat = $runs.latency
$scene = $runs.scenes
$soak = $runs.endurance
& $Py -m tools.audit_dual $dual
& $Py -m tools.audit_phase1 --gateway $gw --dual $dual
& $Py -m tools.audit_frontend --stt $runs.stt --stream $runs.stream
& $Py -m tools.audit_latency $lat
& $Py -m tools.audit_latency $lat --windowed
& $Py -m tools.audit_scenes $scene
& $Py -m tools.audit_endurance $soak
& $Py -m tools.audit_delivery --jobs $runs.jobs --devices $runs.devices --ui $runs.ui --launch $runs.launch
```

| 工具 | 输出与下一步 |
|---|---|
| `audit_dual` | 批次内 `ownership.json`。与原始成功数并列查归属和取消。加 `--progress` 仅读在途进度，写 `ownership-progress.json` |
| `audit_phase1` | `$Checks\phase1-audit.json`。按失败编号追查。可指定网关和完整双端批次，回归基准及其他历史证据固定 |
| `audit_frontend` | 终端输出 E01、E03、E04、F01。核对当前依赖、回环、识别、话轮和首音。传输记录固定为 `rtc-20270101-003223` |
| `audit_latency` | 用 CPU 复算每模式 30 题，原方法写 `audit.json`，能量窗法写 `audit-windowed.json`。先看 `predeclared`，再分模式查首音归属和失败题 |
| `audit_scenes` | `scene-audit.json`。分开看门槛 `numeric_met`、记录一致性 `evidence_ok` 和附加检查 `strict`。早期批次缺少部分探针，缺测不能判通过 |
| `audit_endurance` | 终端输出每模式 `rtc_15min`、`strict`、`flagged_rows` 和空闲检查。命令见下文「输入、双工与长稳」 |
| `audit_delivery` | 终端输出 G01–G04。核对后台事件、朗读 WAV、设备向导、界面和启动回退。自动点击不计真人验收 |

### 从原始证据重算交付摘要

`docs/validation/runs.json` 固定本机选用的批次。`summary.json` 只收录分组计数、时长、校验摘要和结论，不写入对话原文、录音、设备名或令牌。它保留的是这次交付时的状态。后续[真人匿名试听](11-phase1.md)以通过或不通过记录，30/30 通过。结果保存在原机私有批次的 `review-human-passfail.json` 中，与菜单的三项评分分开。两者都不回写本次快照。

```powershell
& $Py -m tools.release_report --check
$LASTEXITCODE
```

- 先核对 `source.all_compared_runs_current`。工具比对延迟、场景、长稳与异常恢复批次的应用及网页文件散列。单独的旧基线保留原有版本边界。
- `progress` 区分工程核验、实物待验与需重查。`simulated_checks` 只适用于合成输入。E02 同时检查实际工作模式和去预热后的时长、收发连续性。F02、F03 两类重叠各需 20 次起音时有声，回声 10 次需有非零信号并覆盖观测窗口。F04 同时核对冻结的端点、30 轮归属、录制时和重算时的指标。附加逐题检查单列。连续通话中的 `answers_ok` 表示完整收到回答且链路检查符合要求。转写与题目是否一致按原始识别文字单独核对，见[二期记录](12-phase2.md)。
- 不带参数只重算。`--check` 还会逐项核对磁盘上的摘要。返回 0 表示本机重算一致、工程检查、模拟门槛、空闲与恢复检查均满足。返回 1 表示存在未达到的项目或代码变动，返回 2 表示证据、清单或摘要无法核对。额外诊断与实物结果须另看，即使返回 0 也不能宣布两期全验收。
- 如需替换本机摘要，先保留原版并复查批次归属，再运行 `& $Py -m tools.release_report --save`，随后用 `--check` 回读。缺失私有证据的电脑只能查看留存摘要，不能凭此重算。

## 重跑一期

```powershell
& $Py -m tools.corpus
& $Py -m tools.benchmark smoke
& $Py -m tools.benchmark tune
& $Py -m tools.diction
& $Py -m tools.benchmark regression --seed 42 --cfg 1
$reg = Read-Host '新 regression 批次名'
& $Py -m tools.inspect_audio $reg --all
```

先核对语料摘要和总数 30。`smoke-*` 验证基本合成，`tune-*` 比较 CFG 1 和 2，`diction-*\diction.json` 对照读法。`benchmark` 加 `--raw` 可关闭文本规范化另做对照。下游使用默认规范化、CFG 1 的完整 `regression-*`，保留 90 条热态音频、`blind` 和揭盲映射。`inspect_audio` 写 `asr-*.json`，省略 `--all` 仅筛首轮，`--alternative` 需要诊断模型，`--verbose` 显示逐句转写。

匿名评分单独操作，先听完再揭盲。`& $Py -m tools.review $reg --listen` 会外放，`q` 暂停。满 30 条锁定 `review-human.json` 并生成 `revealed-human.json`。再次汇总用 `& $Py -m tools.review $reg --report human`。助手评分另存，仅在有独立盲评记录时导入 JSON 数组，每项依次为匿名编号、三项 1–5 整数评分数组、关键错误布尔值、备注。

```powershell
$ballot = Read-Host '私有助手评分 JSON 文件路径'
Get-Content -LiteralPath $ballot -Raw -Encoding UTF8 | & $Py -m tools.review $reg --import-assistant
& $Py -m tools.review $reg --report assistant
```

网关和双端联测使用完整回归集，不依赖主观评分。

```powershell
& $Py -m tools.gateway_check
& $Py -m tools.dsh_integration
& $Py -m tools.dual_load --regression $reg
$dual = Read-Host '新 dual 批次名'
& $Py -m tools.audit_dual $dual
```

依次检查 `gateway-*` 的异常、隔离与唤醒，`dsh-e2e-*` 的本地回答与 `answer.wav`，`dual-*` 的 50 对请求及取消。完整联测约半小时。加 `--quick` 只做 3 对预检。归属复核同时依赖 `$Data\outputs` 内的 CLI 文件。

## 重跑二期

### 传输、识别与生成

```powershell
& $Py -m tools.rtc_loop --regression $reg --seconds 910
& $Py -m tools.stt_check --regression $reg
& $Py -m tools.stream_check
```

`rtc-*` 用既有音频检查双向 Opus、丢包与下溢。`stt-*` 保留识别和停顿阈值对比，`stream-*` 保留生成时点及 `answer-*.wav`，后两项交给 `audit_frontend`。早期诊断命令 `& $Py -m tools.media_check --seconds 5` 依赖 LiveKit Server，成功时写 `transport-*.json`。本机曾无法保证其只监听回环，常规复验跳过这项，保留监听限制。

### 输入、双工与长稳

复用已有输入时，先按「复核已有批次」设置 `$reg`、`$qing`、`$hui`。新建时两种来源各生成 80 条私有测试 WAV 和 `bank-*\result.json`。`mic_bank` 调用清禾，`sapi_bank` 要求 Windows 已装 Huihui Desktop，输出至内存后转成 24 kHz 单声道 PCM16，仅用作独立测试输入。

```powershell
& $Py -m tools.mic_bank --seed 1729
$qing = Read-Host '新清禾 bank 批次名'
& $Py -m tools.sapi_bank
$hui = Read-Host '新 Huihui bank 批次名'
```

先固定输入终点，再跑首音测试。`--freeze` 在输入批次写 `latency-reference.json`，事后补记不算预先固定。`--mode` 可选 `headset`、`speaker`、`both`。

```powershell
& $Py -m tools.audit_latency $hui --freeze
& $Py -m tools.duplex_check smoke --bank $hui --mode headset
& $Py -m tools.duplex_check subset --bank $hui --mode speaker --cases 'Q01,I01,B01,P01,E01'
& $Py -m tools.duplex_check latency --bank $hui --mode both
$lat = Read-Host '新 latency 批次名'
& $Py -m tools.audit_latency $lat --windowed
& $Py -m tools.duplex_check scenes --bank $hui --mode both --align-onset --early-overlap
$scene = Read-Host '新 scenes 批次名'
& $Py -m tools.audit_scenes $scene
& $Py -m tools.endurance --bank $hui --mode both --seconds 910 --idle-check
$soak = Read-Host '已完成的 endurance 批次名'
& $Py -m tools.audit_endurance $soak
```

- `smoke-*` 跑五类各一题，`subset-*` 定点重放。`latency-*` 每模式 30 轮。`scenes-*` 每模式含插话 20、附和 20、停顿 10、回声 10，保留逐题事件。
- `& $Py -m tools.duplex_check scenes --mode both --bank $hui --align-onset` 让注入前的等待时间扣除 WAV 起音前的静音和 12 毫秒调度提前量，保留完整音频。若本轮回答已进入停顿，仍需等下一次有声区段。不加任何起音参数时保留最初的等待方式。核对 `plan.json` 的 `align_onset` 及逐题 `requested_delay_ms`。是否实际重叠仍按音频线程计量。
- `& $Py -m tools.duplex_check scenes --mode both --bank $hui --early-overlap` 预先限定在第一段有声输出后 260–380 毫秒安排起音，按题号循环使用 7 档、每档相差 20 毫秒。该参数包含 `--align-onset`，不改 WAV 或原始等待方案。纯回声题保留原时点，按原始事件判断实际覆盖。输出为新的整批 `scenes-*`，用 `audit_scenes` 独立重算，不从其他批次拼题。
- `endurance-*` 持续实际推理。本次使用单独的 Huihui 输入。另加 `--bank $qing` 可以轮换输入，`--seconds` 按每种模式计，允许 40–10800 秒。双模式示例需半小时以上，另留空闲卸载和唤醒时间。检查 `strict`、`idle`、`closed`，异常中止查 `aborted.json`。

### 追加口语指令测试

```powershell
& $Py -m tools.phrase_check --prepare-only
$phrases = Read-Host '新建的 phrases 输入批次名'
& $Py -m tools.phrase_check --prepared $phrases --mode both
```

第一行用 Windows 本机 Huihui 生成 15 条独立口语输入。最后一行在静音浏览器中另建 `phrases-*` 运行批次。每个模式按停播、续播和改问各 5 条查看 `result.json`。`behavior_ok` 检查行为，`passed` 另要求起音时正播放原回答。停播确认后还要观察至少 1 秒，改问只检查新回复归属和首音。遇到缺测或失败请保留原记录，按编号回读原始事件。

### 起音与回声回放

```powershell
& $Py -m tools.onset_check
& $Py -m tools.onset_check --context-ms 740 --holdout --primary-only
& $Node .\tools\echo_replay.cjs --baseline --save
& $Node .\tools\echo_replay.cjs --save
& $Py -m tools.echo_probe --bank $hui --regression $reg --cases 'I01,B05'
& $Py -m tools.echo_probe --bank $hui --regression $reg --cases 'I01,B05' --clean
```

`onset-*` 在 CPU 离线比较起音处理。默认上下文为 100 毫秒。第二行在固定确认集取 740 毫秒上下文，仅测起音前预留 300 毫秒的输入。按音源查 `primary.json` 和 `result.json`。Node 版在 `echo-replay-*` 保存旧版与现版结果，仅在 Node 版本及协议摘要一致时比较残留回声和近端语音。两类离线工具依赖指定的历史私有批次。浏览器版 `probe-*` 对比有回声和 `--clean` 零回声注入，检查 WAV 和识别差异，省略 `--cases` 使用默认题组。

### 后台、界面与实机

```powershell
& $Py -m tools.jobs_check --bank $qing
& $Py -m tools.device_check --bank $qing
& $Py -m tools.ui_check
& $Py -m tools.launch_check
```

依次得到 `jobs-*`、`devices-*`、`ui-*`、`launch-*`，用四个完整批次名运行 `audit_delivery`。实机另按[设备复验步骤](10-run.md#在自己的耳麦或扬声器上复验)进行，分别保存耳麦与扬声器导出 JSON，刷新页面前完成导出。

### 主动取消与异常恢复

```powershell
& $Py -m tools.queued_cancel_check
& $Py -m tools.recovery_check
& $Py -m tools.stt_check --regression $reg --dialogue
```

第一行用独立网关做排队取消、零音频检查和连接复用。检查 `queued-cancel-*` 下 `result.json` 的 `passed`、`cancel_ack_ms`、`queued_pcm_bytes` 和 `cleanup`。第二行启动静音 Chrome，查看 `recovery-*` 的 `result.json`。它实测延迟授予虚拟麦克风、预热中途挂断、无效输入和下一轮恢复。两处竞态通过主动注入页面消息重现，不计入声学测量。第三行使用通话版最终识别器复跑 30 句，查看 `stt-*` 的 `dialogue` 和 `context_ms`，再用 `audit_frontend` 核对结果。去掉 `--dialogue` 可复跑原始解码基线。

### 在静音浏览器里预演整套复验

```powershell
& $Py -m tools.guide_session --bank $hui --quick
& $Py -m tools.guide_session --bank $qing
$guide = Read-Host '需要检查的 guide 批次名'
& $Py -m tools.audit_device_export "$Checks\$guide\guide-synthetic-export.json"
& $Py -m tools.audit_guide $guide
```

第一行短测用 Windows Huihui 覆盖 9 道题。第二行完整预演用清禾合成输入，便于和主批次的 Windows 输入分开复核。要用另一音色跑同一流程，替换相应的语料库变量，保留独立批次。完整预演在第一通做耳麦模式 90 题，至少连接 905 秒。在第二通做扬声器模式 60 题。页面按既定顺序每题只走一次。脚本只能根据按钮是否启用选择评分。没有人听取并评价。`guide-*` 下的 `result.json` 分开列出尝试、提交、失败、计时缺口和漏题。`guide-synthetic-export.json`、`guide-synthetic-audit.json` 明确标注模拟，禁止用于真人或实物签收。原始下载留在 `raw` 子目录。退出码 0 代表脚本检查均满足，1 代表完成但有缺口，2 代表未完成。查看 `aborted.json` 及最后一次 `progress.json` 可定位中止点。

最后一行 `audit_guide` 只读检查逐题 SHA-256、会话归属、实际模式、自动统计及导出前后的一致性。返回 0 只表示证据可以相互印证。查看 `all_150_submitted`、`failed`、`measurement_gaps`、`numeric_thresholds_met` 和 `machine_checks_ok` 才能区分提交数、缺口和自动检查结果。短测没有完整门槛结论，进程是否重启由长稳检查另行核对。`current_core_sources_match` 比对预演工具、网页和应用源码。旧记录各部分可以相互印证，但若源码已变，不能作为当前版本的复测结果。

### 人工试听与本地导出检查

双击根目录的[实机复验](../实机复验.cmd)或执行 `& $Py -m tools.acceptance`。进入菜单不会打开声卡。选 1 启动工作台，选 2 按原顺序继续匿名试听，选 3 核对一份文件，选 4 只做完整性检查。选择 2 会实际播放音频并把真人评分写入私有批次。手工步骤见[本机手册](10-run.md)。

```powershell
& $Py -m tools.acceptance --status
$export = (Read-Host '一份本机设备复验 JSON 的完整路径').Trim('"')
& $Py -m tools.acceptance --export $export
& $Py -m tools.audit_device_export $export
```

最后两行只读同一份本机 JSON，分别在窗口输出中文摘要和脱敏明细。单个文件最多 2 MiB。检查同一次通话的时长、首测、末测和重测记录。`export_complete` 仅表示两种模式所需资料都在这份记录中。旧版缺少逐次通话编号。工具无法证明佩戴、房间声学、外设类型或主观听感，返回 0 仅表明已读取。若输出不完整，请保留原文件并按缺失项复测。

## 中止与辅助模块

`dual_load`、`rtc_loop`、`stream_check`、`mic_bank`、`duplex_check`、`endurance`、`onset_check`、`echo_probe`、`device_check`、`phrase_check`、`guide_session` 会检查本批次的 `STOP` 文件。另开窗口设置 `$Checks`，只在目标批次目录内创建空文件。等进程退出后保留现场，未完成批次不计通过。

```powershell
$run = Read-Host '正在运行的批次目录名'
if ($run -match '^[a-z]+-\d{8}-\d{6}$' -and (Test-Path -LiteralPath "$Checks\$run" -PathType Container)) {
    New-Item -ItemType File -Path "$Checks\$run\STOP"
}
```

`aisounds` 其余模块由客户端和服务加载。`integrations\dsh` 的三个 JS 插件由隔离宿主加载。`tools.harness`、`tools.browser`、`tools.monitor`、`tools.duplex_lab`、测试专用 `tools.lab_service`、`virtual_mic.js` 和 `echo_meter.js` 随实验启动。`web` 下的页面与音频线程脚本由网关提供。均无需单独部署或启动。
