// Injected by the isolated test browser only. No physical input or output.
// The stimulus, both echo taps and the meter share the same sample clock.
(() => {
  const lab = window.lab = {
    events: [], contexts: [], requests: [], microphoneCalls: 0, pc: null,
    tracks: [], sources: new Set(), sockets: [], echoTaps: [], clips: {}
  }
  const AudioCtor = window.AudioContext
  window.AudioContext = class extends AudioCtor {
    constructor(...args) { super(...args); lab.contexts.push(this); lab.ctx = this }
  }
  const Conn = window.RTCPeerConnection
  window.RTCPeerConnection = class extends Conn {
    constructor(...args) { super(...args); lab.pc = this }
  }
  const Wire = window.WebSocket
  window.WebSocket = class extends Wire {
    constructor(...args) {
      super(...args)
      if (String(args[0]).endsWith('/v1/dialogue')) {
        lab.ws = this
        lab.sockets.push(this)
      }
    }
  }
  const Meter = window.AudioWorkletNode
  window.AudioWorkletNode = class extends Meter {
    constructor(...args) {
      super(...args)
      if (args[1] === 'output-meter') {
        lab.meter = this
        lab.echoTaps = []
        lab.probe = null
        for (let i=0; i<2; ++i) {
          const delay = lab.ctx.createDelay(1)
          const gain = lab.ctx.createGain()
          gain.gain.value = 0
          this.connect(delay).connect(gain).connect(lab.mic)
          lab.echoTaps.push({delay, gain})
        }
      }
    }
  }
  navigator.mediaDevices.getUserMedia = async options => {
    if (options.video || !options.audio) throw new Error('Expected audio only')
    const mic = lab.mic = lab.ctx.createMediaStreamDestination()
    mic.channelCount = 1
    lab.microphoneCalls++
    const track = mic.stream.getAudioTracks()[0]
    lab.tracks.push(track)
    return mic.stream
  }
  lab.echoStats = (command = 'read') => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('No response from echo probe')), 2400)
    lab.probe.port.onmessage = ({data}) => {
      clearTimeout(timer)
      resolve(data)
    }
    lab.probe.port.postMessage(command)
  })
  lab.setEcho = async ({primary, reflection, delay, later, observe}) => {
    if (observe && !lab.probe) {
      await lab.ctx.audioWorklet.addModule('/lab-probe.js')
      const meter = lab.probe = new Meter(lab.ctx, 'test-echo-meter', {
        channelCount: 1, channelCountMode: 'explicit', outputChannelCount: [1]
      })
      for (const {gain} of lab.echoTaps) gain.connect(meter)
      meter.connect(lab.ctx.destination)
    }
    lab.echoTaps.forEach(({delay: d, gain}, i) => {
      d.delayTime.value = (delay + i*later) / 1000
      gain.gain.value = i ? reflection : primary
    })
    if (lab.probe) await lab.echoStats('reset')
  }
  window.addEventListener('ai-sounds', e => {
    const d = e.detail
    // Never retain SDP or authorisation data.
    if (d.type === 'answer') return
    const at = performance.now()
    lab.events.push({...d, observed: at, at: d.at ?? at,
      frameMs: d.frame != null ? d.frame / d.sampleRate * 1000 : null})
    if (d.type === 'gate') lab.gated = d.closed
    if (d.type === 'render_start') lab.lastSpeech = d.at
    if (d.type === 'render_end') lab.lastSpeech = null
  })
  lab.load = async ([key, wav]) => {
    const f = Uint8Array.from(atob(wav), c => c.charCodeAt(0))
    lab.clips[key] = await lab.ctx.decodeAudioData(f.buffer)
  }
  lab.send = packet => lab.ws.send(JSON.stringify(packet))
  lab.play = ({key, lead, tail, level=0.82, delay=85}) => {
    const a = lab.ctx
    if (a.state !== 'running') throw new Error('audio clock unavailable')
    const src = a.createBufferSource()
    src.buffer = lab.clips[key]
    if (!src.buffer) throw new Error('Unknown stimulus')
    const gain = a.createGain()
    gain.gain.value = level
    src.connect(gain).connect(lab.mic)
    const t = a.currentTime + delay/1000
    const wall = performance.now() + delay
    const start = t * 1000 + lead
    const end = t * 1000 + src.buffer.duration * 1000 - tail
    lab.sources.add(src)
    src.onended = () => {lab.sources.delete(src); src.disconnect();gain.disconnect()}
    src.start(t)
    return {key, start, end, at: wall+lead, until: wall+src.buffer.duration*1000-tail, level, rate:a.sampleRate}
  }
  lab.state = async () => {
    const all = await lab.pc?.getStats()
    const vals = all ? Array.from(all.values()) : []
    const s = vals.find(r=>r.type==='inbound-rtp')
    const out = vals.find(r=>r.type==='outbound-rtp')
    const running = lab.tracks.filter(t=>t.readyState!=='ended')
    return {
      pc: lab.pc?.connectionState, ctx: lab.ctx?.state,
      enabled: running.filter(t=>t.enabled).length, live:running.length,
      realMic:false, syntheticCalls:lab.microphoneCalls, taps:lab.echoTaps.length,
      sent:out?.packetsSent, received:s?.packetsReceived, lost:s?.packetsLost,
      concealed:s?.concealedSamples, samples:s?.totalSamplesReceived,
      rate:lab.ctx?.sampleRate, delay:lab.ctx?.baseLatency,
      contexts:lab.contexts.map(a=>a.state), period:lab.ctx?.currentTime
    }
  }
})()
