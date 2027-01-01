// Offline loudspeaker regression. Run with the same Node version for both:
//   node tools/echo_replay.cjs --baseline --save
//   node tools/echo_replay.cjs --save
// --save creates a fresh private checks/echo-replay-*/result.json and prints
// the summary. Omit --save for the complete JSON on stdout and no file writes.
// Compare summary.echo and summary.near only when the protocol hashes match.
'use strict'

const { createHash } = require('node:crypto')
const { readFileSync, realpathSync, mkdtempSync, writeFileSync } = require('node:fs')
const { join, dirname, resolve } = require('node:path')
const { runInNewContext } = require('node:vm')

const root = resolve(__dirname, '..')
const privateRoot = process.env.AI_SOUNDS_PRIVATE || 'D:\\AI-Sounds-Private'
const far = 'regression-20270101-000212-8cb3'
const near = 'bank-20270101-015414'
const baseline = 'echo-replay-20270101-020350-baseline'
const locked = {
  [far]: '25a5fa574d8ff6f86cd03e18123e01b27e7ce071ce1b333bdebf74411cb65119',
  [near]: 'fb3b0f05343f36279369739cdd3bb498d1b5eb8ca5b48b147d0c7ee1982b2b89',
  [baseline]: '910346affd5cbce7091d464be576917fdf63c13fc040bdb193349e5043ba7c01'
}
const rate = 48000, ms = 48, quantum = 128, frame = 20 * ms
const protocol = {
  source_hz:24000, sample_hz:rate, quantum, resample:'2x linear, zero latency',
  primary:.16, reflection:.035, gap_ms:31, delays_ms:[68,81,93,112,126,145,160,102,84,135],
  early_ms:300, end_ms:1500, level:{weak:.004, normal:.030},
  frame_ms:20, strong_rms:.0055, soft_rms:.0023, drop_ratio:.25,
  // Commanded near onset is the end of the labelled leading silence.
  // Use the complete low-level lead-in, including before a path change.
  echo_cases:['static31','jump31','jump_gain_gap'],
  near_cases:[
    ['dry','normal'], ['dry','weak'], ['static31','weak'],
    ['jump31','normal'], ['jump31','weak'], ['jump31','weak',620],
    ['jump_gain_gap','weak']
  ]
}

const sha = data => createHash('sha256').update(data).digest('hex')
const check = (ok, message) => { if (!ok) throw new Error(message) }
function child(dir, name) {
  const path = realpathSync(join(dir, name))
  check(dirname(path) === dir, 'unexpected directory outside data root')
  return path
}
function verified(path, hash) {
  const bytes = readFileSync(path)
  check(sha(bytes) === hash, 'checksum mismatch')
  return bytes
}
function decode(bytes, duration) {
  const n = (bytes.length-44)/2
  check(bytes.length>44 && Number.isInteger(n) && bytes.toString('ascii',0,4)==='RIFF'
    && bytes.readUInt32LE(4)===bytes.length-8 && bytes.toString('ascii',8,16)==='WAVEfmt '
    && bytes.readUInt32LE(16)===16 && bytes.readUInt16LE(20)===1
    && bytes.readUInt16LE(22)===1 && bytes.readUInt32LE(24)===24000
    && bytes.readUInt32LE(28)===48000 && bytes.readUInt16LE(32)===2
    && bytes.readUInt16LE(34)===16 && bytes.toString('ascii',36,40)==='data'
    && bytes.readUInt32LE(40)===2*n && n/24000===duration, 'invalid fixed 24 kHz PCM16 WAV')
  const out = new Float32Array(2*n)
  for (let i=0;i<n;++i) out[2*i]=bytes.readInt16LE(44+2*i)/32768
  for (let i=1;i<out.length;i+=2) out[i]=.5*(out[i-1]+(out[i+1]||0))
  return out
}
function inputs(checks) {
  const a=child(checks,far), b=child(checks,near)
  const regression=JSON.parse(verified(child(a,'result.json'),locked[far]))
  const bank=JSON.parse(verified(child(b,'result.json'),locked[near]))
  check(regression.completed && regression.run===far && bank.synthetic===true
    && bank.physical===false && bank.rate===24000, 'unexpected source manifest')
  const keys=(letter,n)=>Array.from({length:n},(_,i)=>letter+String(i+1).padStart(2,'0'))
  const seen=new Set()
  function sample(dir,key,file,row) {
    check(row?.key===key && row.file===file && row.signal_ok===true
      && !seen.has(row.sha256), 'invalid or repeated source '+key)
    seen.add(row.sha256)
    const audio=decode(verified(child(dir,file),row.sha256),row.duration_s)
    const start=row.leading_ms*ms, end=audio.length-row.trailing_ms*ms
    check(start>=0 && end<=audio.length && end>start, 'invalid source boundaries '+key)
    return {key,audio,start,end}
  }
  const refs=[...keys('R',10),...keys('M',5),...keys('D',5)].map(key=>{
    const rows=regression.warm.filter(r=>r.key===key && r.round===1 && r.cfg===1 && r.seed===42)
    check(rows.length===1, 'missing or duplicated regression row '+key)
    return sample(a,key,key+'-r1-c1.wav',rows[0])
  })
  const voices=[...keys('I',20),...keys('B',20)].map(key=>sample(b,key,key+'.wav',bank.rows[key]))
  return {refs,voices}
}

// Match AudioWorklet's 128-sample clock. Reset the processor between trials,
// never at a path change. Calibrate and flush latency with an independent pulse.
function processor(source) {
  let Guard
  const clock={
    sampleRate:rate, currentFrame:0,
    AudioWorkletProcessor:class { constructor(){ this.port={postMessage(){}} } },
    registerProcessor(name,ctor){ if(name==='speaker-guard') Guard=ctor }
  }
  runInNewContext(source,clock,{filename:'echo.js'})
  check(Guard,'speaker-guard was not registered')
  function render(ref,mic,delay) {
    clock.currentFrame=0
    const guard=new Guard(), out=new Float32Array(Math.ceil((mic.length+delay)/quantum)*quantum)
    const empty=new Float32Array(quantum)
    for(let i=0;i<out.length;i+=quantum) {
      const end=i+quantum
      const block=x=>i>=mic.length?empty:x.subarray(i,Math.min(mic.length,end))
      check(guard.process([[block(mic)],[block(ref)]],[[out.subarray(i,end)]])!==false,
        'processor stopped early')
      clock.currentFrame=end
    }
    return out.subarray(delay,delay+mic.length)
  }
  const pulse=new Float32Array(8192)
  pulse[0]=.5
  const latency=render(new Float32Array(pulse.length),pulse,0).indexOf(.5)
  check(latency>=0, 'cannot measure worklet latency')
  return {latency,run:(ref,mic)=>render(ref,mic,latency)}
}

function fixture(ref,voice,j) {
  // Vary the switch phase relative to 16 ms processing blocks. Each far voice
  // occurs twice, but with different delays, gains, switch times and near speech.
  const delays=protocol.delays_ms
  const startMs=875+7*(j%31)
  const head=startMs*ms
  const onsetMs=(j%8)*20
  const length=voice.end-voice.start
  const size=Math.ceil((head+Math.max(protocol.end_ms*ms,740*ms+length))/quantum)*quantum
  check(size<=ref.audio.length,'short far clip '+ref.key)
  const remote=ref.audio.subarray(0,size)
  const lag=delays[j%10]
  const next=delays[(j+[1,3,7,9][Math.floor(j/10)])%10]
  const gain=[.08,.24,.12,.20][j%4], gap=[19,25,37,44][Math.floor(j/4)%4]
  const info={ref:ref.key,voice:voice.key,switch_ms:startMs,onset_ms:onsetMs,
    old_delay_ms:lag,new_delay_ms:next,changed_gain:gain,changed_gap_ms:gap}
  const paths={dry:new Float32Array(size)}
  for (const name of protocol.echo_cases) {
    const out=paths[name]=new Float32Array(size)
    for (let i=0;i<size;++i) {
      const changed=i>=head && name!=='static31'
      const varied=changed && name==='jump_gain_gap'
      const t=i-(changed?next:lag)*ms, u=t-(varied?gap:protocol.gap_ms)*ms
      const scale=varied?gain/protocol.primary:1
      out[i]=scale*(protocol.primary*(remote[t]||0)+protocol.reflection*(remote[u]||0))
    }
  }
  let power=0
  for(let i=voice.start;i<voice.end;++i) power+=voice.audio[i]**2
  check(power>0,'silent near source '+voice.key)
  function mix(path,level,offsetMs=onsetMs) {
    const start=head+offsetMs*ms, end=start+length
    const scale=protocol.level[level]*Math.sqrt(length/power)
    const mic=paths[path].slice(), target=new Float32Array(size)
    const offset=start-voice.start
    check(offset>=0 && end<=size,'near clip truncated')
    for(let i=offset;i<Math.min(size,voice.audio.length+offset);++i) {
      target[i]=voice.audio[i-offset]*scale
      mic[i]+=target[i]
      check(Math.abs(mic[i])<1,'input clipping')
    }
    return {mic,target,start,end}
  }
  return {info,head,remote,paths,mix}
}

const rms=(energy,n)=>Math.sqrt(energy/n)
const sum=xs=>xs.reduce((s,x)=>s+x,0)
function quantile(xs,p) {
  const values=xs.slice().sort((a,b)=>a-b)
  return values[Math.max(0, Math.ceil(p*values.length)-1)]
}

// These are level excursions at the worklet output. They are only risk
// indicators. Opus, server EchoGuard, dynamic thresholds and VAD are absent.
function echoWindow(input,output,start,end) {
  check((end-start)%frame===0,'partial echo frame')
  let raw=0,residual=0,peak=0,peakMs=null,strong=0,soft=0
  let firstStrong=null,firstSoft=null
  const levels=[]
  for (let f=start;f<end;f+=frame) {
    let energy=0
    for(let i=f;i<f+frame;++i) {
      raw+=input[i]**2
      energy+=output[i]**2
    }
    residual+=energy
    const value=rms(energy,frame), t=(f-start)/ms
    levels.push(value)
    if(value>peak) { peak=value; peakMs=t }
    if(value>protocol.strong_rms) {
      ++strong
      if(firstStrong===null && levels.slice(-5).filter(x=>x>protocol.strong_rms).length>=3)
        firstStrong=t
    }
    if(value>protocol.soft_rms) {
      ++soft
      if(firstSoft===null && levels.slice(-4).filter(x=>x>protocol.soft_rms).length>=3)
        firstSoft=t
    }
  }
  check(Number.isFinite(raw+residual),'nonfinite echo output')
  return {samples:end-start,in_energy:raw,out_energy:residual,
    in_rms:rms(raw,end-start),out_rms:rms(residual,end-start),
    peak20_rms:peak,peak_offset_ms:peakMs,strong_frames:strong,soft_frames:soft,
    strong_trigger_offset_ms:firstStrong,soft_trigger_offset_ms:firstSoft}
}
function echoSummary(windows) {
  const raw=sum(windows.map(w=>w.in_energy)),residual=sum(windows.map(w=>w.out_energy))
  const samples=sum(windows.map(w=>w.samples))
  check(raw>0,'silent far window group')
  return {trials:windows.length,in_rms:rms(raw,samples),out_rms:rms(residual,samples),
    energy_ratio:residual/raw,erle_db:residual>0?10*Math.log10(raw/residual):null,
    p95_out_rms:quantile(windows.map(w=>w.out_rms),.95),
    peak20_rms:Math.max(...windows.map(w=>w.peak20_rms)),
    strong_frames:sum(windows.map(w=>w.strong_frames)),
    strong_trials:windows.filter(w=>w.strong_frames>0).length,
    strong_3_of_5:windows.filter(w=>w.strong_trigger_offset_ms!==null).length,
    soft_3_of_4:windows.filter(w=>w.soft_trigger_offset_ms!==null).length}
}

// Fit the near component against BOTH known sources. A cosine loss or high
// error can be caused by residual echo, even when the near gain stays at 1.
function nearWindow(target,echo,output,start,end) {
  let nn=0,ee=0,yy=0,ne=0,ny=0,ey=0,err=0,active=0,dropped=0
  for(let f=start;f<end;f+=frame) {
    let dry=0,wet=0
    const stop=Math.min(end,f+frame)
    for(let i=f;i<stop;++i) {
      const n=target[i],e=echo[i],y=output[i]
      dry+=n*n
      wet+=y*y
      ee+=e*e
      ne+=n*e
      ny+=n*y
      ey+=e*y
      err+=(y-n)**2
    }
    nn+=dry
    yy+=wet
    if(stop-f===frame && rms(dry,frame)>protocol.soft_rms) {
      ++active
      if(wet<dry*protocol.drop_ratio**2) ++dropped
    }
  }
  check(nn>0 && Number.isFinite(nn+ee+yy),'invalid near window')
  const det=nn*ee-ne*ne
  const gain=det>nn*ee*1e-6?(ny*ee-ey*ne)/det:ny/nn
  return {near_rms:rms(nn,end-start),echo_rms:rms(ee,end-start),near_gain:gain,
    cosine:yy>0?ny/Math.sqrt(nn*yy):0,relative_error:Math.sqrt(err/nn),
    active_frames:active,dropped_frames:dropped}
}
function nearSummary(windows) {
  const cosine=windows.map(w=>w.cosine),gain=windows.map(w=>w.near_gain)
  return {trials:windows.length,
    cosine_p05:quantile(cosine,.05),cosine_p50:quantile(cosine,.5),cosine_min:Math.min(...cosine),
    cosine_below_90:cosine.filter(x=>x<.9).length,
    gain_p05:quantile(gain,.05),gain_min:Math.min(...gain),
    gain_below_90:gain.filter(x=>x<.9).length,
    relative_error_p95:quantile(windows.map(w=>w.relative_error),.95),
    active_frames:sum(windows.map(w=>w.active_frames)),
    dropped_frames:sum(windows.map(w=>w.dropped_frames)),
    dropped_trials:windows.filter(w=>w.dropped_frames>0).length}
}

function replay(checks,old) {
  const start=performance.now()
  const source=old?verified(child(child(checks,baseline),'echo.js'),locked[baseline])
    :readFileSync(join(root,'web','echo.js'))
  const worklet=processor(source.toString('utf8'))
  const {refs,voices}=inputs(checks)
  const rows=[]
  let samples=0
  for(let j=0;j<voices.length;++j) {
    const fixtureIndex=(j*7+(j>=20?3:0))%refs.length
    const {info,head,remote,paths,mix}=fixture(refs[fixtureIndex],voices[j],j)
    const row={...info,echo:{},near:{}}
    const boundary=head+protocol.early_ms*ms, end=head+protocol.end_ms*ms
    function run(mic) {
      samples+=mic.length
      return worklet.run(remote,mic)
    }
    for(const name of protocol.echo_cases) {
      const echo=paths[name],out=run(echo)
      row.echo[name]={early:echoWindow(echo,out,head,boundary),
        stable:echoWindow(echo,out,boundary,end)}
    }
    for(const [path,level,offsetMs] of protocol.near_cases) {
      const {mic,target,start,end}=mix(path,level,offsetMs)
      const name=path+'_'+level+(offsetMs?'_late':'')
      const out=run(mic)
      row.near[name]={
        early:nearWindow(target,paths[path],out,start,Math.min(start+protocol.early_ms*ms,end)),
        active:nearWindow(target,paths[path],out,start,end)}
    }
    rows.push(row)
  }
  const summary={echo:{},near:{}}
  for(const [kind,summarize] of [['echo',echoSummary],['near',nearSummary]]) {
    for(const [name,trial] of Object.entries(rows[0][kind])) {
      const entry=summary[kind][name]={}
      for(const key of Object.keys(trial)) entry[key]=summarize(rows.map(row=>row[kind][name][key]))
    }
  }
  return {test:'echo_replay',synthetic:true,physical:false,browser:false,service:false,
    source:old?baseline:'web/echo.js',processor_sha256:sha(source),latency_samples:worklet.latency,
    protocol_sha256:sha(readFileSync(__filename)),node:process.version,locked,protocol,
    files_verified:refs.length+voices.length,trials:rows.length*(protocol.echo_cases.length+protocol.near_cases.length),
    audio_s:samples/rate,elapsed_s:(performance.now()-start)/1000,
    results_sha256:sha(JSON.stringify(rows)),summary,rows}
}

function main(args) {
  if(args.includes('--help')) {
    console.log('node tools/echo_replay.cjs [--baseline] [--save]')
    return
  }
  check(args.every(arg=>['--baseline','--save'].includes(arg)),'unknown option')
  const checks=child(realpathSync(privateRoot),'checks')
  const result=replay(checks,args.includes('--baseline'))
  if(args.includes('--save')) {
    const stamp=new Date().toISOString().replace(/\D/g,'').slice(0,14)+'Z'
    const dir=mkdtempSync(join(checks,'echo-replay-'+stamp+'-'))
    result.run=dir.slice(checks.length+1)
    writeFileSync(join(dir,'result.json'),JSON.stringify(result,null,2)+'\n',{flag:'wx'})
    delete result.rows
  }
  console.log(JSON.stringify(result))
}

module.exports={decode,processor,fixture,echoWindow,echoSummary,nearWindow,nearSummary}
if(require.main===module) {
  try { main(process.argv.slice(2)) }
  catch(error) {
    console.error(JSON.stringify({error:error.code || error.message}))
    process.exitCode=1
  }
}
