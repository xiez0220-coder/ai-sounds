// Loaded only by the isolated test harness. Its input is the sum of the two
// simulated room reflections. Report energy statistics, never audio buffers.
class EchoMeter extends AudioWorkletProcessor {
  constructor() {
    super()
    this.clear()
    this.port.onmessage = ({data}) => {
      if (data === 'reset') this.clear()
      this.port.postMessage({
        start_ms: 1000 * this.start / sampleRate,
        end_ms: 1000 * this.end / sampleRate,
        samples: this.samples,
        nonzero: this.nonzero,
        peak: this.peak,
        rms: Math.sqrt(this.sum / Math.max(1, this.samples)),
        rate: sampleRate
      })
    }
  }
  clear() {
    this.start = this.end = currentFrame
    this.samples = this.nonzero = this.sum = this.peak = 0
  }
  process(inputs, outputs) {
    const x = inputs[0][0]
    const frames = outputs[0][0].length
    if (!this.samples) this.start = currentFrame
    this.end = currentFrame + frames
    this.samples += frames
    if (x) for (let i = 0; i < x.length; i++) {
      const z = Math.abs(x[i])
      if (z > 1e-7) ++this.nonzero
      this.peak = Math.max(this.peak, z)
      this.sum += z * z
    }
    // Output blocks stay zero-filled. Do not feed the probe into the microphone.
    return true
  }
}
registerProcessor('test-echo-meter', EchoMeter)
