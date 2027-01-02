import { installReview } from './verify.js'
const $ = id => document.getElementById(id)
const label = (id, text) => { $(id).textContent = text }
const show = (id, visible) => { $(id).hidden = !visible }
const on = (id, action) => $(id).addEventListener('click', action)
const warn = (text = '') => { label('alert', text); show('alert', !!text) }
const emit = detail => window.dispatchEvent(new CustomEvent('ai-sounds', {detail}))
const id = () => crypto.randomUUID()
const pad = n => String(n).padStart(2, '0')
let token = sessionStorage.getItem('local-access') || ''
let phase = 0, call = null, textRequest = null, audioUrl = '', live = false, energy = 0
let draft = null, answer = null, currentJob = null
const finishedJobs = new Set()
const errors = {
  invalid_invite: '连接码已使用或过期，请重新打开工作台。',
  unauthorized: '会话已失效，请重新打开工作台。',
  answer_unavailable: '此轮回答没有完成，请重试，或切到文字朗读。',
  warmup_failed: '模型预热失败，请检查本机运行目录，或先使用文字朗读。',
  queue_full: '语音合成队列已满，请稍后重试。',
  job_running: '这项检查正在运行。',
  unknown_job: '本次对话中找不到该任务。',
  job_denied: '仅支持查看项目清单和校验模型。',
  bad_prompt: '请发送可朗读的文字，网址和代码块会被跳过。',
  session_task_limit: '本次对话的后台检查已达上限，请重新连接。',
  cancelled: '合成已取消。',
  session_in_use: '另一个窗口正在通话，请先结束那边的对话。',
  NotAllowedError: '浏览器没有麦克风权限。请允许本机访问，或切到文字朗读。',
  NotFoundError: '没有找到麦克风，请检查设备连接。',
  NotReadableError: '麦克风暂时不可用，请检查其他占用它的应用。'
}
const explain = e => errors[e.name] || errors[e.message] || '本机连接异常。请确认本机服务在运行后重试。'

async function request(path, body, signal) {
  const headers = {}
  if (path !== 'exchange') headers.Authorization = 'Bearer ' + token
  if (body) headers['Content-Type'] = 'application/json'
  const r = await fetch('/v1/' + path, {
    method: body ? 'POST' : 'GET', headers, signal, cache: 'no-store',
    body: body ? JSON.stringify(body) : undefined, redirect: 'error'
  })
  if (!r.ok) {
    const data = await r.json().catch(() => ({}))
    if (r.status === 401 && path !== 'exchange') {
      token = ''
      sessionStorage.removeItem('local-access')
      disconnect()
      show('auth', true)
      show('workspace', false)
      health(false)
    }
    throw new Error(data.error || 'failed')
  }
  return r
}

function health(online) {
  $('health').dataset.online = online
  $('health').lastElementChild.textContent = online ? '本机在线' : '未连接'
}

function status(title, hint, active = false) {
  label('headline', title)
  label('hint', hint)
  document.body.dataset.live = active
  live = active
  draw()
}

function listening() {
  if (!call?.ready) return
  if (call.muted) status('麦克风已静音', '可以打字提问，或点击取消静音。')
  else status('我在听', '说完稍等片刻，也可以在回答时插话。')
}

function resetView() {
  status('准备好，随时开聊', '开始后才会使用麦克风，讲话时可以随时打断。')
  label('duration', '00:00')
  label('jobHint', '连接后可在对话中执行只读检查。')
}

function controls() {
  const connected = !!call, ready = !!call?.ready
  $('mode').disabled = connected
  if ($('micDevice')) $('micDevice').disabled = connected
  show('connect', !connected)
  show('hangup', connected)
  for (const k of ['mute', 'interrupt']) show(k, ready)
  refreshReview()
  for (const k of ['prompt','send']) $(k).disabled = !ready
  for (const k of ['listJob','checkJob']) $(k).disabled = !ready || !!currentJob
  for (const k of ['cancelJob','jobProgress']) show(k, ready && !!currentJob)
  $('mute').setAttribute('aria-pressed', String(!!call?.muted))
  $('mute').lastElementChild.textContent = call?.muted ? '取消静音' : '静音'
}

function mode(read) {
  if (!phase || (!read && phase !== 2)) return
  if (read) disconnect()
  else {
    stopReading()
    $('player').pause()
  }
  warn()
  document.body.dataset.mode = read ? 'read' : 'talk'
  $('tabTalk').setAttribute('aria-pressed', String(!read))
  $('tabRead').setAttribute('aria-pressed', String(read))
  for (const key of ['reader', 'readerControls']) show(key, read)
  for (const key of ['conversation','jobs','talkActions','deviceRow','duration']) show(key, !read)
  if (read) status('文字朗读', '输入文本，生成清禾的普通话语音。')
  else if (!call) resetView()
  controls()
}

async function login(code) {
  warn()
  try {
    if (code) {
      token = (await (await request('exchange', {code})).json()).session
      sessionStorage.setItem('local-access', token)
    }
    if (!token) throw new Error('missing')
    const h = await (await request('health')).json()
    phase = h.phase
    label('facts', '本机版本 ' + h.version + ' · ' + h.model + ' · 空闲 ' + h.idle_seconds + ' 秒后卸载语音引擎')
    $('tabTalk').disabled = phase !== 2
    $('tabTalk').title = phase === 2 ? '' : '当前运行一期朗读服务'
    show('auth', false)
    show('workspace', true)
    health(true)
    mode(phase !== 2)
  } catch (e) {
    show('workspace', false)
    show('auth', true)
    health(false)
    if (e.message !== 'missing') warn(explain(e))
  }
}

let scrolling = false
function scroll() {
  if (scrolling) return
  scrolling = true
  requestAnimationFrame(() => {
    scrolling = false
    const log = $('log')
    log.scrollTop = log.scrollHeight
  })
}

function line(name, text, kind = '') {
  show('empty', false)
  const row = document.createElement('div')
  row.className = 'line ' + kind
  const title = document.createElement('small'), p = document.createElement('p')
  title.textContent = name
  p.textContent = text
  row.append(title, p)
  $('log').append(row)
  scroll()
  return p
}

function clearDraft() {
  draft?.parentElement?.remove()
  draft = null
  show('empty', !$('log').querySelector('.line'))
}

function jobEvent(data) {
  if (finishedJobs.has(data.job_id)) return
  warn()
  if (data.status === 'running') {
    currentJob = data.job_id
    $('jobProgress').value = data.percent
    label('jobHint', data.label + ' · ' + data.percent + '%')
  } else {
    finishedJobs.add(data.job_id)
    const name = data.label + (data.history_only ? ' · 之前的任务' : '')
    line(name, data.result)
    if (currentJob === data.job_id) currentJob = null
    if (!currentJob) label('jobHint', data.history_only ? '上轮结果已记入对话记录。' : data.result)
  }
  controls()
}

const send = (type, params = {}) => {
  const c = call
  if (c?.ws?.readyState !== WebSocket.OPEN) return
  c.ws.send(JSON.stringify({type, ...params}))
  if (c.ready && (type === 'stop' || type === 'clear')) {
    c.stops++
    c.meter?.port.postMessage('mute')
  }
}

function disconnectedMessage(c) {
  if (c !== call) return
  disconnect()
  warn(c.hello ? '对话连接已断开，麦克风已释放。可以重新连接或使用文字朗读。' : errors.session_in_use)
}

function disconnect() {
  const c = call
  if (!c) return
  send('hangup')
  call = null
  for (const t of c.mic?.getTracks() || []) t.stop()
  for (const t of c.sendStream?.getTracks() || []) t.stop()
  c.ws?.close()
  c.pc?.close()
  if (c.sink) { c.sink.pause(); c.sink.srcObject = null }
  c.audio?.close().catch(() => {})
  clearInterval(c.ping)
  clearInterval(c.clock)
  clearTimeout(c.timer)
  clearTimeout(c.reconnect)
  currentJob = null
  finishedJobs.clear()
  draft?.parentElement?.remove()
  answer = draft = null
  energy = 0
  controls()
  resetView()
  emit({type: 'disconnected'})
}

function attachOutput(c, track) {
  const stream = new MediaStream([track])
  // Chromium must consume the remote track. The worklet is the only audible path.
  const sink = c.sink = new Audio()
  sink.muted = true
  sink.srcObject = stream
  sink.play().catch(() => {})
  const audio = c.audio
  const meter = c.meter = new AudioWorkletNode(audio, 'output-meter', {outputChannelCount: [1]})
  meter.onprocessorerror = () => disconnectedMessage(c)
  c.source = audio.createMediaStreamSource(stream)
  meter.port.onmessage = ({data}) => {
    if (call !== c) return
    if (data.type === 'level') { energy = Math.min(1, data.rms * 9); return }
    const now = performance.now(), at = now + (data.frame / audio.sampleRate - audio.currentTime) * 1000
    emit({...data, at, sampleRate: audio.sampleRate, observed: now})
  }
  c.source.connect(meter).connect(audio.destination)
  if (c.guard) meter.connect(c.guard, 0, 1)
}

const staleDuringStop = new Set([
  'activity', 'partial', 'ignored', 'final', 'thinking', 'delta', 'synthesized', 'hold', 'resume'
])
async function handle(c, data) {
  if (c !== call) return
  // One ordered idle acknowledgement per stop or clear. Ignore late text
  // and play commands already in flight at the moment of the local mute.
  if (c.stops && staleDuringStop.has(data.type)) return
  if (data.type === 'idle' && c.stops) c.stops--
  if (data.type === 'answer') {
    await c.pc.setRemoteDescription({type: 'answer', sdp: data.sdp})
    return
  }
  switch (data.type) {
    case 'hello':
      c.hello = true
      send('offer', {sdp: c.pc.localDescription.sdp, mode: $('mode').value})
      break
    case 'ready':
      c.ready = true
      clearTimeout(c.timer)
      c.start = performance.now()
      c.clock = setInterval(() => {
        const s = Math.floor((performance.now() - c.start) / 1000)
        label('duration', pad(Math.floor(s/60)) + ':' + pad(s%60))
      }, 500)
      label('jobHint', '只读检查不会打断对话。')
      controls()
      listening()
      break
    case 'activity':
      status('正在听你说', '稍作停顿后自动发送。', true)
      break
    case 'partial':
      if (!draft) draft = line('你 · 识别中', data.text, 'mine temporary')
      else draft.textContent = data.text
      scroll()
      break
    case 'ignored':
      clearDraft()
      listening()
      break
    case 'final':
      warn()
      clearDraft()
      line('你', data.text, 'mine')
      break
    case 'thinking':
      answer = null
      c.turn = data.turn_id
      status('正在想', '本机正在生成回复。', true)
      break
    case 'delta':
      if (c.turn !== data.turn_id) break
      if (!answer) answer = line('清禾', '')
      answer.textContent += data.text
      scroll()
      break
    case 'synthesized':
      if (c.turn !== data.turn_id) break
      if (c.held) break
      c.meter?.port.postMessage('play')
      status('清禾在说话', '你可以随时插话，或点击打断。', true)
      break
    case 'hold':
      c.held = true
      c.meter?.port.postMessage('hold')
      break
    case 'resume':
      c.held = false
      clearDraft()
      c.meter?.port.postMessage('resume')
      status('清禾在说话', '你可以随时插话，或点击打断。', true)
      break
    case 'interrupted':
      c.held = false
      c.meter?.port.postMessage('mute')
      if (answer) {
        answer.parentElement.classList.add('interrupted')
        answer.previousElementSibling.textContent = '清禾 · 已打断'
      }
      answer = null
      c.turn = null
      listening()
      break
    case 'done':
    case 'idle':
      c.held = false
      c.turn = null
      answer = null
      clearDraft()
      listening()
      break
    case 'job':
      jobEvent(data)
      break
    case 'error':
      if (data.error === 'warmup_failed' || !c.ready) disconnect()
      else if (data.error === 'answer_unavailable' && data.turn_id === c.turn) {
        c.meter?.port.postMessage('mute')
        if (answer) {
          answer.parentElement.classList.add('interrupted')
          answer.previousElementSibling.textContent = '清禾 · 回答未完成'
        }
        c.held = false
        c.turn = null
        answer = null
        clearDraft()
        listening()
      } else if (!c.turn) listening()
      warn(errors[data.error] || '请求未完成，请重试。')
      break
  }
  emit(data)
}

async function refreshMics(activeId = '') {
  const sel = $('micDevice')
  if (!sel || !navigator.mediaDevices?.enumerateDevices) return
  let saved = ''
  try { saved = localStorage.getItem('ai-sounds-mic') || '' } catch {}
  const target = activeId || sel.value || saved
  let devices = []
  try { devices = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'audioinput') } catch { return }
  const first = sel.options[0] || new Option('默认麦克风', '')
  sel.innerHTML = ''
  sel.append(first)
  let unnamed = 0
  for (const d of devices) {
    if (!d.deviceId || d.deviceId === 'default' || d.deviceId === 'communications') continue
    const text = d.label || ('麦克风 ' + (++unnamed))
    sel.append(new Option(text, d.deviceId))
  }
  if (target && [...sel.options].some(o => o.value === target)) sel.value = target
}

function startMicMeter(c, mic) {
  if (!$('micFill')) return
  const analyser = c.audio.createAnalyser()
  analyser.fftSize = 256
  analyser.smoothingTimeConstant = 0.45
  c.micTap = c.audio.createMediaStreamSource(mic)
  c.micTap.connect(analyser)
  const buf = new Uint8Array(analyser.fftSize)
  c.micTick = setInterval(() => {
    if (call !== c || !$('micFill')) return
    if (c.muted) { $('micFill').style.width = '0%'; return }
    analyser.getByteTimeDomainData(buf)
    let sum = 0
    for (let i = 0; i < buf.length; i++) {
      const v = (buf[i] - 128) / 128
      sum += v * v
    }
    const rms = Math.sqrt(sum / buf.length)
    const pct = Math.min(100, Math.round(Math.pow(Math.min(1, rms * 14), 0.72) * 100))
    $('micFill').style.width = pct + '%'
  }, 60)
}

async function connect() {
  if (call || phase !== 2) return
  warn()
  const c = call = {ready: false, muted: false, stops: 0}
  controls()
  status('正在连接', '请允许浏览器访问麦克风。')
  try {
    c.audio = new AudioContext({latencyHint: 'interactive'})
    await c.audio.resume()
    await c.audio.audioWorklet.addModule('/meter.js')
    if ($('mode').value === 'speaker') await c.audio.audioWorklet.addModule('/echo.js')
    if (call !== c) return
    const audioOpts = {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true}
    const chosenMic = $('micDevice')?.value
    if (chosenMic) audioOpts.deviceId = {ideal: chosenMic}
    const mic = await navigator.mediaDevices.getUserMedia({
      audio: audioOpts,
      video: false
    })
    if (call !== c) { mic.getTracks().forEach(t => t.stop()); return }
    c.mic = mic
    const usedId = mic.getAudioTracks()[0]?.getSettings?.().deviceId || ''
    refreshMics(chosenMic || usedId)
    startMicMeter(c, mic)
    status('正在准备清禾', '首次启动需要加载本机模型，请稍候。', true)
    const pc = c.pc = new RTCPeerConnection({iceServers: []})
    for (const track of mic.getAudioTracks()) track.onended = () => disconnectedMessage(c)
    let uplink = mic
    if ($('mode').value === 'speaker') {
      const destination = c.audio.createMediaStreamDestination()
      destination.channelCount = 1
      c.guard = new AudioWorkletNode(c.audio, 'speaker-guard', {
        numberOfInputs: 2, outputChannelCount: [1], channelCount: 1, channelCountMode: 'explicit'
      })
      c.guard.port.onmessage = ({data}) => { if (c === call) emit(data) }
      c.guard.onprocessorerror = () => disconnectedMessage(c)
      c.near = c.audio.createMediaStreamSource(mic)
      c.near.connect(c.guard, 0, 0)
      c.guard.connect(destination)
      c.sendStream = uplink = destination.stream
    }
    for (const track of uplink.getAudioTracks()) pc.addTrack(track, uplink)
    pc.ontrack = ({track}) => { if (call === c) attachOutput(c, track) }
    pc.onconnectionstatechange = () => {
      if (pc.connectionState === 'failed') disconnectedMessage(c)
      if (pc.connectionState === 'disconnected') c.reconnect = setTimeout(() => {
        if (pc.connectionState !== 'connected') disconnectedMessage(c)
      }, 3000)
      if (pc.connectionState === 'connected') clearTimeout(c.reconnect)
    }
    await pc.setLocalDescription(await pc.createOffer())
    if (call !== c) return
    const ws = c.ws = new WebSocket('ws://' + location.host + '/v1/dialogue', ['aisounds-v1', 'bearer.' + token])
    c.ping = setInterval(() => send('ping'), 20000)
    c.timer = setTimeout(() => disconnectedMessage(c), 125000)
    ws.onmessage = e => handle(c, JSON.parse(e.data)).catch(() => disconnectedMessage(c))
    ws.onclose = () => disconnectedMessage(c)
  } catch (e) {
    if (call !== c) return
    disconnect()
    warn(explain(e))
  }
}

function stopReading() {
  if (!textRequest) return
  const req = textRequest
  textRequest = null
  req.controller.abort()
  request('cancel', {request_id: req.ident}).catch(() => {})
  show('speak', true)
  show('cancelRead', false)
  status('已取消合成', '修改内容后可以重新合成。')
}

function discardAudio() {
  $('player').pause()
  $('player').removeAttribute('src')
  $('player').load()
  $('download').removeAttribute('href')
  if (audioUrl) URL.revokeObjectURL(audioUrl)
  audioUrl = ''
  show('download', false)
  show('player', false)
  show('playerHint', true)
}

async function readText() {
  const text = $('reading').value.trim()
  if (!text || textRequest) { $('reading').focus(); return }
  warn()
  discardAudio()
  show('speak', false)
  show('cancelRead', true)
  const req = textRequest = {ident: id(), controller: new AbortController()}
  status('正在合成', '长段落需要更多时间，可以随时取消。', true)
  try {
    const r = await request('speak', {text, request_id: req.ident, format: 'wav'}, req.controller.signal)
    if (r.status === 204) throw new Error('empty')
    const blob = await r.blob()
    if (req !== textRequest) return
    audioUrl = URL.createObjectURL(blob)
    $('download').href = $('player').src = audioUrl
    show('playerHint', false)
    show('download', true)
    show('player', true)
    status('朗读已就绪', '可以重新试听，或下载 WAV 文件。')
    await $('player').play().catch(() => {})
  } catch (e) {
    if (req !== textRequest) return
    warn(e.message === 'empty' ? '没有可朗读的文字，已跳过代码块。' : explain(e))
    status('合成未完成', '请修改内容或稍后重试。')
  } finally {
    if (req === textRequest) {
      textRequest = null
      show('speak', true)
      show('cancelRead', false)
    }
  }
}

// Decorative contours follow speech energy. Nothing is sampled from the microphone here.
const canvas = $('wave'), ctx = canvas.getContext('2d')
const reduced = matchMedia('(prefers-reduced-motion: reduce)')
let animation = 0, lastTick = -100
function draw(time = 0) {
  if (animation) cancelAnimationFrame(animation)
  animation = 0
  const move = live && !reduced.matches && !document.hidden
  if (move) animation = requestAnimationFrame(draw)
  if (time && time - lastTick < 48) return
  lastTick = time
  const w = canvas.clientWidth, h = canvas.clientHeight
  if (!w || !h) return
  const d = Math.min(devicePixelRatio, 2)
  if (canvas.width !== Math.round(w*d) || canvas.height !== Math.round(h*d)) {
    canvas.width = Math.round(w*d)
    canvas.height = Math.round(h*d)
  }
  ctx.setTransform(d, 0, 0, d, 0, 0)
  ctx.clearRect(0,0,w,h)
  const t = move ? time / 1900 : 0
  for (let i=0; i<34; i++) {
    const j = i / 33
    ctx.strokeStyle = i%2 ? 'rgba(71,137,103,.23)' : 'rgba(87,154,98,.16)'
    ctx.lineWidth = .9
    ctx.beginPath()
    for (let x = -2; x <= w+4; x+=3) {
      const u = x / w
      const a = 1 + Math.min(1,energy) * .65
      const wave = Math.sin(8*u - 1.3 + j*3.9 + t)*.128 +
        Math.sin(15*u + 1.8 - j*3.1 - t*1.35)*.044 + .028*Math.sin(22*u+j+t)
      ctx.lineTo(x, h * (.45 + (j-.5)*.19 + a*wave))
    }
    ctx.stroke()
  }
}

new ResizeObserver(() => draw()).observe(canvas)
document.addEventListener('visibilitychange', () => draw())
reduced.addEventListener('change', () => draw())
$('login').onsubmit = e => {
  e.preventDefault()
  const code = $('code').value.trim()
  $('code').value = ''
  login(code)
}
$('typed').onsubmit = e => {
  e.preventDefault()
  const text = $('prompt').value.trim()
  if (!text || !call?.ready) return
  // The server interrupts the old turn after it accepts the next prompt.
  // A rejected URL or code-only prompt must leave playback untouched.
  send('prompt', {text})
  $('prompt').value = ''
  $('prompt').focus()
}
on('connect', connect)
on('hangup', disconnect)
on('interrupt', () => { if (call?.ready) send('stop') })
on('mute', () => {
  if (!call?.ready) return
  call.muted = !call.muted
  for (const t of call.mic.getAudioTracks()) t.enabled = !call.muted
  send('mute', {value: call.muted})
  clearDraft()
  controls()
  if (!call.turn) listening()
})
on('listJob', () => send('submit', {job: 'project', job_id: id()}))
on('checkJob', () => send('submit', {job: 'models', job_id: id()}))
on('cancelJob', () => { if (currentJob) send('cancel_job', {job_id: currentJob}) })
on('tabTalk', () => mode(false))
on('tabRead', () => mode(true))
on('help', () => $('about').showModal())
on('dismiss', () => $('about').close())
const refreshReview = installReview({request, send, getCall: () => call, isBusy: () => !!currentJob})
on('clear', () => {
  warn()
  for (const row of $('log').querySelectorAll('.line')) row.remove()
  draft = answer = null
  show('empty', true)
  if (call?.ready) send('clear')
})
const count = () => { label('used', $('reading').value.length); $('speak').disabled = !$('reading').value.trim() }
$('reading').oninput = count
on('example', () => {
  $('reading').value = '你好，我是清禾。今天想听我读点什么？'
  count()
  $('reading').focus()
})
on('wipe', () => {
  $('reading').value = ''
  stopReading()
  discardAudio()
  count()
  warn()
  mode(true)
  $('reading').focus()
})
on('speak', readText)
on('cancelRead', stopReading)
$('player').onplay = () => status('正在朗读', '可以暂停试听，或下载 WAV 文件。', true)
$('player').onpause = () => {
  if (document.body.dataset.mode === 'read' && !textRequest && audioUrl)
    status('朗读已就绪', '可以重新试听，或下载 WAV 文件。')
}
window.addEventListener('pagehide', () => { disconnect(); stopReading(); discardAudio() })
window.addEventListener('hashchange', () => {
  if (!location.hash) return
  const code = location.hash.slice(1)
  history.replaceState(null, '', '/')
  if (!call && !textRequest && /^[A-Za-z0-9_-]{43}$/.test(code)) login(code)
})
const invite = location.hash.slice(1)
if (location.hash) history.replaceState(null, '', '/')
discardAudio()
count()
login(invite)
if ($('micDevice')) {
  $('micDevice').onchange = () => { try { localStorage.setItem('ai-sounds-mic', $('micDevice').value) } catch {} }
  navigator.mediaDevices?.addEventListener?.('devicechange', () => refreshMics())
  refreshMics()
}
