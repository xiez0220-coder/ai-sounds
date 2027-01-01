// node --test tests/audio_bus.cjs
// Test the actual processors, with deterministic 128-sample render quanta.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

function meter(rate = 48000, name = 'output-meter') {
  const events = []
  const processors = {}
  const context = {
    AudioWorkletProcessor: class {
      constructor() { this.port = {postMessage: value => events.push(value)} }
    },
    registerProcessor: (id, constructor) => {processors[id] = constructor},
    sampleRate: rate, currentFrame: 0
  }
  runInNewContext(readFileSync(join(__dirname,'..','web','meter.js'), 'utf8'), context)
  const bus = new processors[name]()
  const drive = (level, n = 1) => {
    const audio = []
    for (let i = 0; i < n; i++) {
      const output = new Float32Array(128)
      const pcm = new Float32Array(128).fill(level)
      assert.equal(bus.process([[pcm]], [[output]]), true)
      audio.push(output[0])
      context.currentFrame += output.length
    }
    return audio
  }
  return { events, drive, command: data => bus.port.onmessage({data}) }
}

for (const rate of [44100,48000]) {
  test('Equipment timing uses the audio clock with a silent output at ' + rate, () => {
    const {drive, events} = meter(rate,'input-meter')
    drive(.0008, 100)
    assert.ok(drive(.2, 80).every(x=>x===0))
    drive(.0007, 80)
    assert.deepEqual(events.map(e=>e.type), ['near_start','near_end'])
    assert.ok(Math.abs(events[0].frame - 12800) < rate/100)
    assert.ok(Math.abs(events[1].frame - 23040) < rate/100)
  })
  test('Feedback preserves all the speech already in flight at ' + rate, () => {
    const {drive, command, events} = meter(rate)
    assert.deepEqual(drive(.25), [0])
    command('play')
    assert.deepEqual(drive(.125), [.125])
    command('hold')
    assert.ok(drive(.25, 22).every(v => v === 0))
    assert.ok(drive(.50, 7).every(v => v === 0))
    assert.ok(drive(0, 250).every(v => v === 0))
    command('resume')
    const sound = [...drive(0, 9), ...drive(.75, 30), ...drive(0, 70)].filter(v => v)
    assert.deepEqual(sound, [...Array(22).fill(.25), ...Array(7).fill(.50), ...Array(30).fill(.75)])
    assert.ok(events.some(e => e.type === 'replayed' && e.samples === 29 * 128))
    assert.equal(events.filter(e => e.type === 'replay_overflow').length, 0)
  })
  test('Nested holds count the carried tail only once at ' + rate, () => {
    const {drive, command, events} = meter(rate)
    command('play')
    command('hold')
    drive(.25,34)
    drive(0,65)
    command('resume')
    const first=drive(0,8)
    command('hold')
    drive(.5,35)
    drive(0,52)
    command('resume')
    const last=drive(0,62)
    assert.deepEqual([...first,...last], [...Array(34).fill(.25),...Array(35).fill(.50),0])
    assert.deepEqual(events.filter(e=>e.command==='resume').map(e=>e.savedSamples),[4352,4480])
    assert.deepEqual(events.filter(e=>e.type==='replayed').map(e=>e.samples),[4352,4480])
  })
  test('A 390 ms jitter tail is preserved at ' + rate, () => {
    const {drive, command, events} = meter(rate)
    const n=Math.ceil(rate*.39/128)
    command('play')
    drive(.125,4)
    command('hold')
    assert.ok(drive(.25,n).every(v=>v===0))
    drive(0,220)
    command('resume')
    assert.deepEqual(drive(0,n+1),[...Array(n).fill(.25),0])
    assert.deepEqual(events.filter(e=>e.type==='replayed').map(e=>e.samples),[128*n])
    assert.equal(events.filter(e=>e.type==='replay_overflow').length,0)
  })
  test('A genuine interruption discards the previous utterance at ' + rate, () => {
    const {drive, command, events} = meter(rate)
    command('play')
    drive(.25, 20)
    command('hold')
    drive(.75, 30)
    command('mute')
    command('resume')  // an obsolete resume must never reopen a cancelled turn
    assert.ok(drive(.5, 90).every(v => v === 0))
    command('play')
    assert.deepEqual(drive(.125, 10), Array(10).fill(.125))
    assert.equal(events.filter(e => e.type === 'replayed').length, 0)
    assert.ok(events.some(e => e.type === 'gate' && e.closed && e.frame === 2560))
  })
  test('Loss of the remote pause is bounded and signalled at ' + rate, () => {
    const {drive, command, events} = meter(rate)
    command('play')
    command('hold')
    assert.ok(drive(.25, 1000).every(v => v === 0))
    assert.equal(events.filter(e => e.type === 'replay_overflow').length, 1)
    command('mute')
    command('play')
    assert.deepEqual(drive(.875), [.875])
  })
}
