// node --test tests/echo_replay.cjs
// Tiny generated fixtures. No private WAVs, device, browser or model needed.
'use strict'

const { test }=require('node:test')
const assert=require('node:assert/strict')
const { decode,processor,fixture,echoWindow,echoSummary,nearWindow,nearSummary }=
  require('../tools/echo_replay.cjs')

function close(actual,expected,tolerance=1e-6) {
  assert.ok(Math.abs(actual-expected)<tolerance,actual+' differs from '+expected)
}
function wave() {
  const bytes=Buffer.alloc(52)
  bytes.write('RIFF',0)
  bytes.writeUInt32LE(44,4)
  bytes.write('WAVEfmt ',8)
  bytes.writeUInt32LE(16,16)
  bytes.writeUInt16LE(1,20)
  bytes.writeUInt16LE(1,22)
  bytes.writeUInt32LE(24000,24)
  bytes.writeUInt32LE(48000,28)
  bytes.writeUInt16LE(2,32)
  bytes.writeUInt16LE(16,34)
  bytes.write('data',36)
  bytes.writeUInt32LE(8,40)
  for(const [i,value] of [-32768,0,16384,8192].entries()) bytes.writeInt16LE(value,44+2*i)
  return bytes
}

test('PCM16 mono at 24 kHz is upsampled without shifting even samples',()=>{
  const bytes=wave()
  assert.deepEqual([...decode(bytes,4/24000)],[-1,-.5,0,.25,.5,.375,.25,.125])
  assert.throws(()=>decode(bytes,5/24000),/PCM16/)
  for(const offset of [0,4,8,16,20,22,24,28,32,34,36,40]) {
    const corrupt=wave()
    corrupt[offset]^=1
    assert.throws(()=>decode(corrupt,4/24000),/PCM16/)
  }
  assert.throws(()=>decode(bytes.subarray(0,43),4/24000),/PCM16/)
})

test('render measures delay, flushes the last block and starts a new clock',()=>{
  const stub=processor("registerProcessor('speaker-guard',class extends AudioWorkletProcessor {"+
    'constructor(){super(); this.buf=new Float32Array(128); this.tick=0}'+
    'process(inputs,outputs){'+
    'if(this.tick!==currentFrame || sampleRate!==48000) throw Error();'+
    'outputs[0][0].set(this.buf); this.buf.set(inputs[0][0]); this.tick+=128; return true'+
    '}})')
  assert.equal(stub.latency,128)
  const ref=new Float32Array(384),mic=new Float32Array(384)
  mic[3]=.125
  mic[383]=-.25
  assert.deepEqual(stub.run(ref,mic),mic)
  assert.deepEqual(stub.run(ref,ref),ref)
  assert.throws(()=>processor("registerProcessor('other',class {})"),/registered/)
})

test('the same input supports stationary, 31 ms jump and changed reflection controls',()=>{
  const ms=48
  const ref={key:'R01',audio:new Float32Array(48000*4)}
  const voice={key:'B01',audio:new Float32Array(9600).fill(.1),start:480,end:9120}
  const boundary=875*ms
  const old=boundary-68*ms,newLag=boundary-81*ms
  ref.audio[old-1]=.5
  ref.audio[old]=.75
  ref.audio[newLag]=.5
  ref.audio[newLag-31*ms]=.25
  ref.audio[newLag-19*ms]=.375
  const {head,paths,mix}=fixture(ref,voice,0)
  assert.equal(head,boundary)
  close(paths.static31[head],.16*.75)
  for(const path of [paths.jump31,paths.jump_gain_gap]) close(path[head-1],.16*.5)
  close(paths.jump31[head],.16*.5+.035*.25)
  close(paths.jump_gain_gap[head],.08*.5+.0175*.375)
  assert.equal(paths.dry[head],0)
  const {mic,target,start,end}=mix('jump31','weak')
  assert.equal(start,head)
  assert.equal(end-start,voice.end-voice.start)
  close(target[start],.004)
  close(mic[start],paths.jump31[start]+.004)
  const later=mix('dry','normal',620)
  assert.equal(later.start,head+620*ms)
  close(later.mic[later.start],.03)
  assert.equal(later.mic[start],0)
})

test('an isolated strong 20 ms frame and a 3/5 cluster are counted separately',()=>{
  const periods=(...x)=>Float32Array.from(x.flatMap(v=>Array(960).fill(v)))
  const raw=periods(.02,.02,.02,.02,.02)
  const single=echoWindow(raw,periods(0,0,.01,0,0),0,raw.length)
  assert.equal(single.strong_frames,1)
  assert.equal(single.strong_trigger_offset_ms,null)
  assert.equal(single.peak_offset_ms,40)
  const triple=echoWindow(raw,periods(.01,0,.01,.003,.01),0,raw.length)
  assert.equal(triple.strong_frames,3)
  assert.equal(triple.strong_trigger_offset_ms,80)
  assert.equal(triple.soft_trigger_offset_ms,60)
  const stats=echoSummary([single,triple])
  assert.equal(stats.strong_trials,2)
  assert.equal(stats.strong_3_of_5,1)
  assert.equal(stats.soft_3_of_4,1)
  close(stats.energy_ratio,(4*.01**2+.003**2)/(10*.02**2))
  close(stats.erle_db,10*Math.log10(1/stats.energy_ratio))
  const quiet=echoWindow(raw,periods(0,0,0,0,0),0,raw.length)
  assert.equal(echoSummary([quiet]).erle_db,null)
  assert.equal(quiet.out_rms,0)
  assert.throws(()=>echoWindow(raw,raw,0,raw.length-1),/partial/)
})

test('near gain separates residual from attenuation, including silence and no echo',()=>{
  const n=1920,target=new Float32Array(n).fill(.004),silence=new Float32Array(n)
  const echo=Float32Array.from(target,(_,i)=>i%2?.012:-.004)
  const output=Float32Array.from(target,(v,i)=>.75*v+echo[i])
  const mix=nearWindow(target,echo,output,0,n)
  close(mix.near_gain,.75)
  assert.ok(mix.cosine<.8)
  const dry=nearWindow(target,silence,target,0,n)
  close(dry.near_gain,1)
  close(dry.cosine,1)
  assert.equal(dry.relative_error,0)
  const muted=nearWindow(target,echo,silence,0,n)
  assert.equal(muted.near_gain,0)
  assert.equal(muted.cosine,0)
  assert.equal(muted.dropped_frames,2)
  const stats=nearSummary([dry,mix,muted])
  assert.equal(stats.gain_below_90,2)
  assert.equal(stats.dropped_trials,1)
  assert.equal(stats.dropped_frames,2)
  assert.equal(stats.active_frames,6)
  assert.throws(()=>nearWindow(silence,echo,output,0,n),/invalid/)
})
