// Meter the actual final audio bus. Only timestamps and energy leave the audio thread.
class OutputMeter extends AudioWorkletProcessor {
  constructor() {
    super()
    this.blocked = true
    // Once the sender pauses, Opus and the browser still have some audio in
    // flight. A provisional pause must not eat the end of the current word.
    // A jitter buffer can still deliver speech beyond 240 ms. Retain up
    // to 480 ms per hold, with room for one overlapping carry on resume.
    this.holdLimit = Math.ceil(sampleRate * .48 / 128) * 128
    this.ring = new Float32Array(2 * this.holdLimit)
    this.resetBuffer()
    this.audible = false
    this.quiet = 0
    this.last = 0
    this.next = 0
    this.port.onmessage = e => {
      const command = e.data
      if (command === 'hold') {
        if (this.holding) return
        this.holding = true
        this.keep = this.size
        this.elapsed = 0
        this.overflow = false
      } else if (command === 'resume') {
        if (!this.holding) return
        this.holding = false
        // Drop only the silence the server inserted while holding the stream.
        // A second hold may arrive in the middle of a replay. Account for
        // the carried tail exactly once while preserving packet order.
        this.saved = this.keep - this.remaining
        if (this.saved > 0) this.tails.push({left:this.saved, total:this.saved})
        this.size = this.remaining = this.keep
        this.join = true
      } else if (command === 'play' || command === 'mute') {
        this.resetBuffer()
      } else return
      this.blocked = command === 'mute' || command === 'hold'
      this.port.postMessage({type: 'gate', closed: this.blocked, command,
        savedSamples: command==='resume' ? this.saved : this.size,
        bufferedSamples:this.size, frame: currentFrame})
    }
  }

  resetBuffer() {
    this.read = this.size = this.remaining = this.saved = this.elapsed = 0
    this.tails = []
    this.sourceQuiet = 0
    this.holding = this.join = this.overflow = false
  }

  push(source, audible) {
    if (this.size + source.length > this.ring.length ||
        (this.holding && this.elapsed >= this.holdLimit)) {
      if (audible && !this.overflow) {
        this.overflow = true
        this.port.postMessage({type: 'replay_overflow', frame: currentFrame})
      }
      return
    }
    let end = (this.read + this.size) % this.ring.length
    for (let i = 0; i < source.length; ++i) {
      this.ring[end++] = source[i]
      if (end === this.ring.length) end = 0
    }
    this.size += source.length
    if (audible && this.holding) this.keep = this.size
  }

  route(source, out) {
    if (this.blocked && !this.holding) return
    if (!this.holding && !this.size) {
      if (source) out.set(source)
      return
    }
    let signal = false
    if (source) {
      for (let i=0; i<source.length; ++i) {
        if (Math.abs(source[i]) > .001) { signal = true; break }
      }
    }
    if (this.holding) {
      if (source) this.push(source, signal)
      this.elapsed += out.length
      return
    }
    const n = Math.min(out.length, this.size)
    for (let i=0; i<n; ++i) {
      out[i] = this.ring[this.read++]
      if (this.read === this.ring.length) this.read = 0
    }
    this.size -= n
    // Use the initial quiet between the saved tail and the new packets to drain
    // the queue. Once speech restarts, preserve all internal pauses verbatim.
    if (signal) this.join = false
    if (source && !this.join) this.push(source, signal)
    this.sourceQuiet = signal ? 0 : this.sourceQuiet + out.length
    let spent=0
    while (spent<n && this.tails.length) {
      const head=this.tails[0]
      const count=Math.min(head.left,n-spent)
      head.left-=count
      this.remaining-=count
      spent+=count
      if (!head.left) {
        this.tails.shift()
        this.port.postMessage({type:'replayed',samples:head.total,frame:currentFrame+spent})
      }
    }
    if (!this.remaining && this.sourceQuiet > this.size + sampleRate*.06) this.size = 0
  }

  process(inputs, outputs) {
    const source = inputs[0][0], output = outputs[0][0]
    if (!output) return true
    this.route(source, output)
    let sum = 0
    for (const v of output) sum += v * v
    const rms = Math.sqrt(sum / output.length)
    if (rms >= 0.0035) {
      this.last = currentFrame + output.length
      this.quiet = 0
      if (!this.audible) {
        this.audible = true
        this.port.postMessage({type: 'render_start', frame: currentFrame, rms})
      }
    } else {
      this.quiet += output.length
      if (this.audible && this.quiet >= sampleRate * 0.025) {
        this.audible = false
        this.port.postMessage({type: 'render_end', frame: this.last})
      }
    }
    if (currentFrame >= this.next) {
      this.port.postMessage({type: 'level', frame: currentFrame, rms})
      this.next = currentFrame + sampleRate / 15
    }
    return true
  }
}
registerProcessor('output-meter', OutputMeter)

// Only connected during an explicit equipment test. The output is silent.
// Emit edges at 10 ms resolution on the same sample clock as OutputMeter.
class InputMeter extends AudioWorkletProcessor {
  constructor(options = {}) {
    super()
    this.size = Math.round(sampleRate / 100)
    this.compensate = options.processorOptions?.speaker ? 96 * Math.round(sampleRate/6000) : 0
    this.count = this.sum = this.above = this.quiet = this.last = 0
    this.floor = .0005
    this.voicing = false
  }

  process(inputs) {
    const mic = inputs[0][0]
    if (!mic) return true
    for (let i=0; i<mic.length; ++i) {
      this.sum += mic[i]*mic[i]
      if (++this.count < this.size) continue
      const rms = Math.sqrt(this.sum / this.size)
      this.count = this.sum = 0
      const edge = currentFrame+i+1-this.compensate
      const high = rms > Math.max(.0035,this.floor*3.5)
      if (high) {
        this.quiet = 0
        this.last = edge
        if (++this.above >= 3 && !this.voicing) {
          this.voicing = true
          this.port.postMessage({type:'near_start', frame:edge-this.above*this.size})
        }
      } else {
        this.above = 0
        if (!this.voicing) this.floor = Math.max(.0002,this.floor*.96+.04*rms)
        if (++this.quiet >= 8 && this.voicing) {
          this.voicing = false
          this.port.postMessage({type:'near_end', frame:this.last})
        }
      }
    }
    return true
  }
}
registerProcessor('input-meter', InputMeter)
