// node --test tests/echo.cjs
// Deterministic reference-vs-near tests for the browser path, with no audio device.
const assert = require('node:assert/strict')
const { test } = require('node:test')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')
const { join } = require('node:path')

function simulation({rate, echoes, volume=.024, change=false, shift=763, early=false}) {
  let seed = 80322
  const noise = () => ((seed=Math.imul(1664525,seed)+1013904223>>>0) / 2147483648 - 1)
  let Processor
  const clock = {
    AudioWorkletProcessor: class {constructor(){this.port={postMessage(){}}}},
    registerProcessor: (_,ctor) => {Processor = ctor},
    sampleRate:rate, currentFrame:0
  }
  runInNewContext(readFileSync(join(__dirname,'..','web','echo.js'),'utf8'),clock)
  const node = new Processor()
  const len = Math.ceil(rate*2.8/128)*128
  const near = new Float32Array(len), remote = new Float32Array(len)
  let x=0,y=0,error=0,dry=0,leak=0,raw=0
  const taps = echoes.map(([ms,g]) => [Math.round(ms*rate/1000),g])
  for (let i=0;i<len;++i) {
    const t=i/rate
    x=.87*x+.13*noise()
    y=.85*y+.15*noise()
    remote[i]=.26*x+.053*Math.sin((160+t*52)*6.283*t)+.019*Math.sin((710-t*31)*6.283*t)
    if (t>=1.15 && t<2.15) near[i]=volume*(3*y+.53*Math.sin((200-t*13)*6.283*t))
  }
  const offset=node.length
  for(let f=0;f<len;f+=128){
    const mic = new Float32Array(128), out = new Float32Array(128)
    for(let j=0;j<128;++j){
      mic[j]=near[f+j]
      for(const [delay,gain] of taps) {
        const i=f+j-delay-((change && f+j>rate*.58)?shift:0)
        mic[j]+= (remote[i]||0)*gain
      }
    }
    node.process([[mic],[remote.subarray(f,f+128)]],[[out]])
    for(let j=0;j<128;++j){
      const i=f+j-offset, t=i/rate
      if(t>=1.15 && t<2.15){
        dry+=near[i]*near[i]
        error+=(near[i]-out[j])**2
      } else if (early ? t>.58 && t<.88 : t>0.95 && (t<1.13 || t>2.20)) {
        leak+=out[j]*out[j]
        raw+=mic[j]*mic[j]
      }
    }
    clock.currentFrame+=128
  }
  return {nearError:Math.sqrt(error/dry),echoRatio:Math.sqrt(leak/Math.max(.000001,raw))}
}

for(const rate of [44100,48000]){
  for (const shift of [1,5,10]) {
    test('Recover from a '+shift+' sample delay change at '+rate,()=>{
      const x=simulation({rate,change:true,early:true,shift,echoes:[[84,.16],[115,.035]]})
      assert.ok(x.echoRatio<.09,JSON.stringify(x))
      assert.ok(x.nearError<.10,JSON.stringify(x))
    })
  }
  test('No loudspeaker leak leaves the near voice unchanged at '+rate,()=>{
    const x=simulation({rate,echoes:[]})
    assert.ok(x.nearError<.03, JSON.stringify(x))
  })
  for(const [name,echoes,change,volume] of [
    ['direct reflection',[[58,.21]],false,.042],
    ['two separated reflections',[[83,.18],[127,.043]],false,.014],
    ['new sound path after a delay change',[[117,.25],[140,-.057]],true,.02],
    ['weak speech over a louder echo',[[74,.25],[106,.064]],false,.006]
  ]){
    test(name+' at '+rate,()=>{
      const x=simulation({rate,echoes,change,volume})
      assert.ok(x.echoRatio<.06, JSON.stringify(x))
      assert.ok(x.nearError<.15,JSON.stringify(x))
    })
  }
}
