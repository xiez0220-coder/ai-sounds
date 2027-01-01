// Echo control after browser AEC, before WebRTC. In the speaker path the
// reference is the actual worklet output, including pauses and interruptions.
// Nothing outside the processor receives the mic or reference buffers.
class SpeakerGuard extends AudioWorkletProcessor {
  constructor() {
    super()
    this.step = Math.max(1, Math.round(sampleRate / 6000))
    this.length = this.step * 96
    this.lags = Math.ceil(sampleRate * .40 / this.step)
    this.mic = new Float32Array(this.length)
    this.rendered = new Float32Array(this.length)
    this.output = new Float32Array(this.length)
    this.residual = new Float32Array(this.length)
    this.history = new Float32Array((this.lags+96) * this.step)
    this.coarse = new Float32Array(this.lags+96)
    this.probe = new Float32Array(96)
    this.used = this.left = this.covered = this.filtered = this.blocks = 0
    this.best = this.lastDelay = this.next = this.learned = 0
    this.path = null
    this.guess = null
    this.agree = 0
    this.distance = this.level = this.match = 0
  }

  // Find a plausible echo delay at about 6 kHz, then refine to one sample.
  find(signal, level) {
    const n = this.length, step = this.step, ref = this.history
    const probe = this.probe, coarse = this.coarse
    let energy = 0
    for (let i=0; i<96; ++i) {
      let a=0
      for (let j=0; j<step; ++j) a += signal[i*step+j]
      probe[i] = a / step
      energy += probe[i]*probe[i]
    }
    if (energy<1e-7) return false
    let top = 0, winner = 0, power = 0
    for (let i=0; i<96; ++i) power += coarse[i]*coarse[i]
    for (let i=0; i<=this.lags; ++i) {
      if (power>1e-6) {
        let dot=0
        for (let j=0; j<96; ++j) dot+=coarse[i+j]*probe[j]
        const value=dot*dot/(power*energy)
        if (value>top) { top=value; winner=i }
      }
      if (i<this.lags) power += coarse[i+96]*coarse[i+96] - coarse[i]*coarse[i]
    }
    if (top<.23) return false
    let score=0, start=0, gain=0
    const lo=Math.max(0, (winner-1)*step), hi=Math.min(ref.length-n, (winner+1)*step)
    for (let i=lo; i<=hi; ++i) {
      let dot=0, p=0
      for (let j=0; j<n; ++j) {
        const v=ref[i+j]
        dot+=v*signal[j]
        p+=v*v
      }
      if (p < 1e-5) continue
      const ratio = dot*dot/(p*level)
      if (ratio>score) {score=ratio; start=i; gain=dot/p}
    }
    if (Math.abs(gain)>1.7 || score<.36) return false
    this.distance=start
    this.level=gain
    this.match=score
    return true
  }

  // Refit two paths simultaneously so correlated taps don't bias one another.
  // A stable prediction is subtracted even in double talk. Independent speech,
  // including a soft consonant under a loud reflection, should survive.
  fit(a,b) {
    const ref=this.history, mic=this.mic
    let aa=0, bb=0, ab=0, ax=0, bx=0
    for (let j=0;j<this.length;++j) {
      const u=ref[a+j], v=ref[b+j], x=mic[j]
      aa+=u*u; bb+=v*v; ab+=u*v; ax+=u*x; bx+=v*x
    }
    const det=aa*bb-ab*ab
    if (det<=aa*bb*.025) return null
    const g=(ax*bb-bx*ab)/det, h=(bx*aa-ax*ab)/det
    if (Math.abs(g)>1.7 || Math.abs(h)>1.7) return null
    return {a,b,g,h}
  }

  subtract(path) {
    const ref=this.history, mic=this.mic, out=this.residual
    const {a,b,g,h}=path
    let e=0
    for (let j=0;j<this.length;++j) {
      const v=mic[j]-ref[a+j]*g-ref[b+j]*h
      out[j]=v
      e+=v*v
    }
    return e
  }

  // A delay transition can happen in the middle of a 16 ms block. Only
  // splice paths if the old prefix and translated suffix together predict
  // virtually the entire microphone block without fitting any new gain.
  transition(next, level, previous) {
    const {a,b,g,h}=this.path, mic=this.mic, ref=this.history
    const n=this.length, offset=next-a
    if (offset===0 || b+offset<0 || b+offset+n>ref.length) return false
    const moved={a:next,b:b+offset,g,h}
    let energy=this.subtract(moved), best=energy, cut=0
    for (let i=0;i<n-this.step*4;++i) {
      const before=mic[i]-g*ref[a+i]-h*ref[b+i]
      const after=this.residual[i]
      energy+=before*before-after*after
      if (energy<best) {best=energy; cut=i+1}
    }
    if (best>=level*.003 || best>=previous*.1) return false
    for (let i=0;i<cut;++i) this.residual[i]=mic[i]-g*ref[a+i]-h*ref[b+i]
    this.path=moved
    this.learned++
    this.apply(moved,best,level)
    return true
  }

  apply(path, rest, level) {
    this.lastDelay=(this.history.length-path.a-this.length)*1000/sampleRate
    if (rest<level*.00005 || rest<this.length*4e-9) {
      this.covered++
      this.output.fill(0)
    } else {
      this.filtered++
      this.output.set(this.residual)
    }
  }

  block() {
    const n=this.length, step=this.step, ref=this.history
    const mic=this.mic, coarse=this.coarse
    this.blocks++
    this.left-=n
    ref.copyWithin(0,n)
    ref.set(this.rendered,ref.length-n)
    coarse.copyWithin(0,96)
    let level=0
    for (let i=0;i<96;++i) {
      let x=0
      for (let j=0;j<step;++j) {
        const u=i*step+j
        x+=this.rendered[u]
        level+=mic[u]*mic[u]
      }
      coarse[coarse.length-96+i]=x/step
      if (Math.abs(x)>step*.0012) this.left=ref.length
    }
    this.output.set(mic)
    if (this.left<=0 || level<n*1.2e-7) { this.agree=0; return }
    let previous=level
    if (this.path) {
      const rest=this.subtract(this.path)
      if (rest<level*.995) {
        previous=rest
        this.apply(this.path,rest,level)
        // A matched single tap may have been learned before a later echo
        // arrived. Look for that second tap without learning from near speech.
        if (rest<level*.00005) return
        // A stale delay can still be weakly correlated. Search for a new
        // path as soon as a substantial unexplained component appears.
        if (rest<level*.003 && this.path.h!==0 && this.blocks%8) return
      }
    }
    if (!this.find(mic,level)) { this.agree=0; return }
    this.best=Math.max(this.best,Math.sqrt(this.match))
    let candidate={a:this.distance,b:0,g:this.level,h:0}
    let rest=this.subtract(candidate)
    if (rest>level*.00005 && rest<level*.45 && this.find(this.residual,rest)) {
      const pair=this.fit(candidate.a,this.distance)
      if (pair) {
        candidate=pair
        rest=this.subtract(pair)
      }
    }
    if (this.path?.h && previous>level*.003 && this.path.a!==candidate.a) {
      if (this.transition(candidate.a,level,previous)) return
      this.subtract(candidate)
    }
    // A device clock or queue shift translates both paths. Try the same
    // impulse response at the new delay before re-fitting gains in double talk.
    if (this.path?.h && previous>level*.42 && Math.abs(this.path.a-candidate.a)>=step*4) {
      const offset = candidate.a-this.path.a
      const b = this.path.b+offset
      if (b>=0 && b+n<=ref.length) {
        const translated={a:candidate.a,b,g:this.path.g,h:this.path.h}
        const shifted=this.subtract(translated)
        if (shifted<level*.36 && shifted<previous*.55 && shifted<rest*1.35) {
          if (shifted<level*.04 || shifted<level*.20 &&
              this.shift?.a===candidate.a && this.shift.block===this.blocks-1) {
            this.path=translated
            this.learned++
          }
          this.shift = {a:candidate.a, block:this.blocks}
          this.apply(translated,shifted,level)
          return
        }
        this.subtract(candidate)
      }
    }
    // A one-frame match to a vowel of the same pitch is common without any
    // leak at all. Retain near speech unless attenuation and delay are stable.
    const prev=this.guess
    this.agree=prev && Math.abs(prev.a-candidate.a)<=step*2 &&
      candidate.g/prev.g>=.55 && candidate.g/prev.g<=1.8 ? this.agree+1 : 1
    this.guess=candidate
    // A well-matched pair is often a better predictor than a new fit to
    // the mixed microphone, particularly for quiet speech. Avoid training
    // on the speaker's voice when the old prediction already removed echo.
    if (this.path?.h && rest>level*.00005 && previous<level*.995 &&
        (Math.abs(candidate.a-this.path.a)<step || rest>previous*.15)) return
    // Learn only on near-pure echo frames. Keep the old path during double talk.
    if (rest<level*.003 && rest<previous*.5) {
      this.path=candidate
      this.learned++
      this.apply(candidate,rest,level)
    } else if (Math.abs(candidate.g)<.72 && rest<previous*.65 &&
        (rest<level*.10 || this.agree>=3 && rest<level*.46)) {
      // With an unknown, moving or diffuse path, attenuate the correlated
      // component without deleting a whole mixed frame.
      this.apply(candidate,rest,level)
    }
  }
  process(inputs,outputs) {
    const input=inputs[0][0], playback=inputs[1][0], samples=outputs[0][0]
    if (!samples) return true
    for (let i=0;i<samples.length;++i) {
      const j=this.used
      samples[i]=this.output[j]
      this.mic[j]=input?.[i] || 0
      this.rendered[j]=playback?.[i] || 0
      if (++this.used===this.length) {this.used=0; this.block()}
    }
    if (currentFrame>=this.next) {
      this.port.postMessage({type:'echo_processing',blocks:this.blocks,covered:this.covered,
        filtered:this.filtered,learned:this.learned,peak:this.best,delay:this.lastDelay})
      this.next=currentFrame+sampleRate
    }
    return true
  }
}
registerProcessor('speaker-guard',SpeakerGuard)
