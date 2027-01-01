// A guided, manual device check. Opening it never requests a second mic stream.
// Timing only: no transcripts, audio, access codes, SDP or device IDs in exports.
const $ = id => document.getElementById(id)
const write = (id,value) => { $(id).textContent=value }
const show = (id,yes) => { $(id).hidden=!yes }
const num = n => String(n).padStart(2,'0')
const ms = x => Number.isFinite(x) ? Math.round(x*10)/10 : null
const diff = (a,b) => Number.isFinite(a) && Number.isFinite(b) ? ms(a-b) : null
const group = {latency:'Q', interrupt:'I', feedback:'B', pause:'P', echo:'E'}
const count = (plan,key) => key==='echo' ? 10 : plan[key].length
const keyFor = (kind,index) => group[kind]+num(index+1)
// The other interruption prompts may open a fresh turn.
const quietCases = new Set(['I01','I02','I03','I04','I05','I06','I07','I08','I09','I10','I14','I19','I20'])
const reviewEvents = new Set(['near_start','near_end','render_start','render_end','gate','replayed',
  'replay_overflow','hold','resume','interrupted','released','activity','final','thinking',
  'synthesized','done','job','error'])
const modeName = name => name==='speaker' ? '扬声器' : '耳麦'
const instructions = {
  latency: '点击开始，看到提示后读出这句话。等清禾说完，再判断识别和回答是否正常。',
  interrupt: '清禾开始说话后，趁她还在说时读出这句话。确认旧回答停止，没有继续播放。',
  feedback: '清禾开始说话后，简短回应一次。确认她能接着说完，没有跳过或重复字句。',
  pause: '按标记停顿后继续读。确认清禾听完两段才回答，中间没有抢话。',
  echo: '请保持安静，听完清禾的回答。确认没有自己打断自己，也没有意外开始下一轮。'
}

function percentiles(values) {
  const xs=values.filter(Number.isFinite).sort((a,b)=>a-b), n=xs.length
  return n ? {n, p50:ms((xs[(n-1)>>1]+xs[n>>1])/2),p95:xs[Math.ceil(.95*n)-1],max:xs.at(-1)} : {n}
}

export function summarizeReview(records, limits) {
  const result={}
  for (const mode of ['headset','speaker']) {
    const attempts=records.filter(r=>{
      if (r.mode!==mode || !Object.hasOwn(group,r.kind) || typeof r.key!=='string') return false
      const n=Number(r.key.slice(1))
      return Number.isInteger(n) && n>0 && n<=({latency:30,interrupt:20,feedback:20,pause:10,echo:10})[r.kind]
        && r.key===keyFor(r.kind,n-1)
    })
    if (!attempts.length) continue
    const out=result[mode]={}
    for (const [pass,rows] of [['first',attempts],['latest',[...attempts].reverse()]]) {
      const trials=[...new Map([...rows].reverse().map(r=>[r.key,r])).values()]
      const by=k=>trials.filter(r=>r.kind===k)
      const positive=n=>Number.isFinite(n) && n>0
      const silence=n=>Number.isFinite(n) && n>=0
      const fail=k=>by(k).filter(r=>r.passed!==true || r.complete!==true ||
        k==='latency' && !positive(r.latency_ms) || k==='interrupt' && !silence(r.silence_ms)).length
      const latency=percentiles(by('latency').map(r=>r.latency_ms).filter(positive))
      const gate=percentiles(by('interrupt').map(r=>r.silence_ms).filter(silence))
      const stops=by('interrupt').filter(r=>quietCases.has(r.key))
      const quiet=stops.filter(r=>r.quiet_after_stop===true && !r.unwanted_follow_up &&
        r.complete===true && r.passed===true).length
      const incomplete=by('feedback').filter(r=>r.replay_complete!==true).length
      const overflows=trials.filter(r=>r.kind!=='latency' && r.buffer_overflow).length
      const scenes=by('interrupt').length===20 && by('feedback').length===20 &&
        by('pause').length===10 && by('echo').length===10 &&
        gate.n>=19 && gate.p95<=limits.interrupt_p95_ms &&
        fail('interrupt')<=limits.misses && fail('feedback')<=limits.false_stops &&
        fail('pause')<=limits.premature && fail('echo')<=limits.echo
      out[pass]={
        completed:trials.length,attempts:attempts.length,latency,silence:gate,
        misses:fail('interrupt'),false_stops:fail('feedback'),early_or_failed:fail('pause'),
        echo_triggers:fail('echo'),held_feedback:by('feedback').filter(r=>r.holds).length,
        questions_met:latency.n===30 && fail('latency')===0 && latency.p50<=limits.latency_p50_ms &&
          latency.p95<=limits.latency_p95_ms,
        scenes_met:scenes, stop_commands:stops.length, quiet_confirmed:quiet,
        unwanted_follow_up:stops.filter(r=>r.unwanted_follow_up).length,
        feedback_recovery_incomplete:incomplete, buffer_overflows:overflows,
        scenes_strict_met:scenes && quiet===quietCases.size && !incomplete && !overflows
      }
    }
  }
  return result
}

// Worklet timestamps are backdated to the audio block. Use callback receipt
// for comparisons against WS commands, and sample time for the audio itself.
function matchesGate(gate,command,event) {
  return !!gate && !!event && gate.command===command && Number.isFinite(gate.frameMs) &&
    gate.closed===(command==='mute'||command==='hold') && (gate.observed??gate.at)+8>=event.at
}

function recovery(events,turn) {
  const controls=events.filter(e=>e.type==='hold'||e.type==='resume')
  const pending=[]
  let saved=0, replayed=0, gates=0, previous=-Infinity, lastResume=null, started=false
  let valid=controls.length%2===0
  for (const e of events) {
    if (e.type==='replay_overflow') valid=false
    if (e.type!=='gate' && e.type!=='replayed') continue
    if (!Number.isFinite(e.frameMs) || e.frameMs<previous) valid=false
    previous=e.frameMs
    if (e.type==='replayed') {
      if (!Number.isSafeInteger(e.samples) || e.samples<=0) { valid=false; continue }
      // A repeated hold may postpone a prior replay. Each resume adds only
      // the newly saved samples. Match the original batches in FIFO order.
      if (pending.shift()!==e.samples || gates%2) valid=false
      replayed+=e.samples
      continue
    }
    if (e.command==='play' && !e.closed && !started && !gates) { started=true; continue }
    const ctl=controls[gates], command=gates%2 ? 'resume' : 'hold'
    if (ctl?.type!==command || ctl.turn_id!==turn || !matchesGate(e,command,ctl) ||
        (gates && ctl.at<controls[gates-1].at)) valid=false
    gates++
    if (e.command!=='resume') continue
    lastResume=e
    const n=e.savedSamples
    if (!Number.isSafeInteger(n) || n<0) { valid=false; continue }
    if (n) pending.push(n)
    saved+=n
  }
  return {saved,replayed,lastResume,complete:started && valid && gates===controls.length && !pending.length}
}

function checkInterrupt(events,turn,gate,cut,quiet) {
  const of=type=>events.filter(e=>e.type===type)
  const gates=of('gate').slice(1) // the first play belongs to the opening prompt
  const later=of('final').slice(1), final=later[0]
  const thinking=of('thinking').slice(1), synth=of('synthesized').slice(1)
  const opened=gates.filter(g=>!g.closed)
  const done=of('done')
  const next=final && later.length===1 && !final.metrics?.typed &&
    Number.isInteger(final.turn_id) && final.turn_id>turn && final.at>=cut?.at
  const acknowledged=next && done.length===1 && done[0].reason==='stop_command' &&
    done[0].turn_id===final.turn_id && done[0].at>=final.at
  const fresh=next && thinking.length===1 && synth.length===1 &&
    thinking[0].turn_id===final.turn_id && synth[0].turn_id===final.turn_id &&
    final.at<=thinking[0].at && thinking[0].at<=synth[0].at &&
    opened.length===1 && matchesGate(opened[0],'play',synth[0]) &&
    done.every(e=>e.turn_id===final.turn_id && e.reason!=='stop_command' && e.at>=synth[0].at)
  const followUp=thinking.length>0 || synth.length>0 || opened.length>0
  const holds=of('hold')
  const mute=gates[holds.length]
  const closed=gate && gate===gates[0] && !of('resume').length && holds.length<=1 &&
    (!holds.length || (holds[0].turn_id===turn && holds[0].at<=cut?.at &&
      matchesGate(gate,'hold',holds[0]))) &&
    matchesGate(mute,'mute',cut) && mute.frameMs>=gate.frameMs &&
    gates.length===holds.length+1+opened.length &&
    opened.every(g=>g.frameMs>=mute.frameMs)
  // render_end can arrive *after* mute while still describing audio before
  // the gate. Conversely, a tail spanning the gate is a leak without a new start.
  const starts=of('render_start'), ends=of('render_end')
  const leak=!!gate && starts.some((e,i)=>e.frameMs<gate.frameMs ?
    !(ends[i]?.frameMs>e.frameMs && ends[i].frameMs<=gate.frameMs) :
    !fresh || e.frameMs<opened[0].frameMs || e.at+8<synth[0].at)
  const quietAfter=!!(acknowledged && !followUp && closed && !leak)
  const allowed=quiet ? quietAfter : followUp ? fresh : acknowledged || (!later.length && !done.length)
  return {valid:!!(allowed && closed && !leak),quietAfter,unwanted:quiet && (followUp || leak)}
}

// Turn browser events into a small auditable record. Audio positions use the
// same AudioContext. Control marks use the browser's monotonic performance clock.
export function measure(trial) {
  const {events,kind,index,mode}=trial
  const key=keyFor(kind,index), quiet=quietCases.has(key)
  const all=type=>events.filter(e=>e.type===type)
  const first=type=>events.find(e=>e.type===type)
  const render=first('render_start')
  const lead=first('near_start'), tail=all('near_end').filter(e=>!render||e.frameMs<=render.frameMs).at(-1)
  const prompt=first('thinking'), turn=prompt?.turn_id
  const owner=type=>events.find(e=>e.type===type && e.turn_id===turn)
  const interrupted=owner('interrupted'), released=owner('released'), done=owner('done')
  const gate=events.find(e=>e.type==='gate' && e.closed && render && e.frameMs>=render.frameMs)
  const command=first('final'), holds=all('hold').length
  const delta=diff(render?.frameMs,tail?.frameMs)
  const silence=diff(gate?.frameMs,lead?.frameMs)
  const voiceQuestion=kind==='latency'||kind==='pause'
  const voiced=all('final').filter(e=>!e.metrics?.typed)
  const prior=all('render_start').filter(e=>e.frameMs<=lead?.frameMs).at(-1)
  const tailBeforeGate=prior && all('render_end').find(e=>e.frameMs>=prior.frameMs)
  const overlap=!!lead && !!prior && !!tailBeforeGate && lead.frameMs<=tailBeforeGate.frameMs+50
    && (!gate || lead.frameMs<=gate.frameMs)
  const synthesized=owner('synthesized')
  const play=first('gate')
  const clean=Number.isInteger(turn) && !!render && !!synthesized && command?.turn_id===turn &&
    Boolean(command.metrics?.typed)===!voiceQuestion && command.at<=prompt.at &&
    matchesGate(play,'play',synthesized) && play.frameMs<=render.frameMs &&
    synthesized.at>=prompt.at && render.at+8>=synthesized.at && !first('error') && !first('job') &&
    !first('replay_overflow') && (!done || done.at>=prompt.at)
  const single=all('thinking').length===1 && all('synthesized').length===1 &&
    all('final').length===1 && all('done').length===1 && done && !first('interrupted')
  const replay=kind==='feedback' ? recovery(events,turn) : null
  const resumed=replay?.lastResume && all('render_start').some(e=>e.frameMs>=replay.lastResume.frameMs)
  const starts=all('near_start'), ends=all('near_end')
  const closedInput=starts.length>0 && starts.length===ends.length &&
    starts.every((s,i)=>Number.isFinite(s.frameMs) && Number.isFinite(ends[i].frameMs) &&
      s.frameMs<ends[i].frameMs &&
      (i===0 || ends[i-1].frameMs<s.frameMs))
  const finishedInput=closedInput && ends.at(-1).frameMs<render?.frameMs
  const gap=finishedInput && starts.some((s,i)=>i>0 && s.frameMs-ends[i-1].frameMs>=500)
  const cut=kind==='interrupt' ? checkInterrupt(events,turn,gate,interrupted,quiet) : null
  let complete=false
  if (voiceQuestion) {
    complete=!!(clean && single && all('gate').length===1 && voiced.length===1 &&
      finishedInput && lead && tail && tail.frameMs>lead.frameMs && delta>0 && command.at>=tail.at && !holds &&
      (kind!=='pause' || gap))
  } else if (kind==='interrupt') {
    complete=!!(clean && closedInput && overlap && gate && interrupted && released && !done && cut.valid &&
      all('interrupted').length===1 && all('released').length===1 &&
      interrupted.reason!=='manual' && interrupted.reason!=='cleared' &&
      interrupted.at>=lead.at && released.at>=interrupted.at && silence!=null && silence>=0)
  } else if (kind==='feedback') {
    complete=!!(clean && single && closedInput && overlap && replay.complete && (!holds || resumed))
  } else {
    complete=!!(kind==='echo' && clean && single && all('gate').length===1 &&
      !first('activity') && !holds && !first('resume'))
  }
  const t=e=>diff(e?.at,trial.start)
  return {
    mode,kind,key,complete,holds,overlap,
    ...(cut && {expected_quiet:quiet,quiet_after_stop:cut.quietAfter,unwanted_follow_up:cut.unwanted}),
    ...(replay && {saved_samples:replay.saved,replayed_samples:replay.replayed,replay_complete:replay.complete}),
    start_ms:t(lead),end_ms:t(tail),render_ms:t(render),
    confirm_ms:t(interrupted),gate_ms:t(gate),release_ms:t(released),
    silence_ms:kind==='interrupt'?silence:null,latency_ms:voiceQuestion?delta:null,
    spoken_turns:voiced.length, playback_done:!!done, paused_and_resumed:!!resumed,
    muted_manually:interrupted?.reason==='manual',cancel_ack:!!released?.metrics?.cancel_cancelled,
    buffer_overflow:!!first('replay_overflow'),error:!!first('error')
  }
}

export function installReview({request,send,getCall,isBusy=()=>false}) {
  const dialog=$('review'), kind=$('testKind'), index=$('testIndex')
  const records=[], links=[]
  let plan=null, link=null, trial=null, ticker=null
  const mode=()=>$('mode').value
  const items=()=>records.filter(r=>r.call_number===link?.call_number && r.mode===mode() && r.kind===kind.value)
  function available() {
    const c=getCall()
    return !!link && !!c?.ready && !c.muted && !isBusy()
  }
  function refresh() {
    const enabled=available()
    show('reviewDevices',!!getCall()?.ready)
    $('reviewDevices').disabled=!enabled
    if (!enabled && dialog.open) {
      stop()
      dialog.close()
    }
    // Keep the same local download control usable even after loss of the
    // connection. Saving a prior review never needs a microphone or a request.
    const outside=!enabled && !!plan && !!(link || links.length)
    const parent=$(outside?'savedReview':'testActions'), button=$('testExport')
    if (button.parentElement!==parent) parent.append(button)
    show('savedReview',outside)
    buttons()
  }
  function prompt(message='') {
    const k=kind.value,i=Number(index.value), row=plan[k]?.[i]
    const phrase = k==='echo' ? '只听，不说话' :
      k==='pause' ? row.prefix+' 〔停 '+row.ms+' 毫秒〕 '+row.suffix : row
    write('testPhrase',phrase)
    write('testProgress',modeName(mode())+' · '+keyFor(k,i)+'　本次已记录 '+
      new Set(items().map(r=>r.key)).size+' / '+count(plan,k))
    write('testGuide',quietCases.has(keyFor(k,i)) ?
      '趁清禾还在说话时读出这句。确认她停下后没有再答。' : instructions[k])
    write('testNote',message||'开始前请等上一轮说完。每题都需要你亲自确认。')
    buttons()
  }
  function buttons() {
    const running=!!trial
    index.disabled=kind.disabled=running
    show('testStart',!running)
    for (const id of ['testFail','testPass','testReset']) show(id,running)
    $('testPass').disabled=!trial?.measurement?.complete
    $('testFail').disabled=!!trial?.arming
    $('testStart').disabled=!available() || !!getCall()?.turn
    $('testExport').disabled=!plan || !(link || links.length)
  }
  function populate() {
    index.replaceChildren()
    const k=kind.value, tried=new Set(items().map(r=>r.key))
    let first=-1
    for (let i=0;i<count(plan,k);i++) {
      const key=keyFor(k,i), ok=tried.has(key)
      index.add(new Option(key+(ok?' · 已测':''),String(i)))
      if (!ok && first<0) first=i
    }
    index.value=String(Math.max(0,first))
    prompt()
  }
  function tick() {
    const c=getCall()
    if (!c?.ready||!link) return
    const s=Math.max(0,Math.floor((performance.now()-c.start)/1000))
    const stats=Number.isFinite(link.max_rx_gap_ms) && Number.isFinite(link.max_tx_gap_ms)
    const gap=stats && Math.max(link.max_rx_gap_ms,link.max_tx_gap_ms)>=1000
    const note=gap ? ' · 存在至少 1 秒断流，请重新接通复测' :
      link.muted ? ' · 本次有静音，请重新接通复测' :
      link.observed_15min ? ' · 已记录 15 分钟连续收发' : ''
    const details=stats ? '　最长收/发间隔 '+link.max_rx_gap_ms+'/'+link.max_tx_gap_ms+
      ' 毫秒，发送延迟超过 80 毫秒 '+link.sender_stalls+' 次' : ''
    write('linkState',modeName(mode())+'已连接 '+num(Math.floor(s/60))+':'+num(s%60)+
      '　播放时接收 '+(link.rx_while_tx||0)+' 帧'+note+details)
    if (dialog.open) buttons()
    if (performance.now()-link.last>5000) {link.last=performance.now();send('stats')}
  }
  function saveLink() {
    if (!link) return
    const {last,...publicLink}=link
    links.push(publicLink)
    link=null
    clearInterval(ticker)
  }
  function updateLink(d) {
    const c=getCall()
    if (!c?.ready || !link) return
    const s=Math.floor((performance.now()-c.start)/1000)
    const {received_frames,send_frames,rx_while_tx,speech_frames,max_rx_gap_ms,max_tx_gap_ms,underruns,
      lost,local_only,error,speech_with_fresh_input,sender_stalls}=d.rtc
    const continuous=[max_rx_gap_ms,max_tx_gap_ms].every(ms=>Number.isFinite(ms) && ms>=0 && ms<1000)
    Object.assign(link,{seconds:s,received_frames,send_frames,rx_while_tx,speech_frames,max_rx_gap_ms,max_tx_gap_ms,
      speech_with_fresh_input,sender_stalls,input_error:!!error,
      underruns,lost,local_only,observed_15min:continuous && s>=900 && received_frames>=47*s && send_frames>=47*s &&
      speech_frames>50 && speech_with_fresh_input>=.95*speech_frames &&
      speech_with_fresh_input<=speech_frames && lost===0 && underruns===0 &&
      rx_while_tx>50 && link.spoken && link.rendered && local_only && !error && !link.muted &&
      !c.muted && c.mic.getAudioTracks().some(t=>t.enabled && t.readyState==='live')})
    tick()
  }
  function detach() {
    const t=trial
    if (!t) return
    clearTimeout(t.timer)
    clearTimeout(t.settle)
    clearTimeout(t.arm)
    if (t.probe) {
      t.probe.port.onmessage=null
      t.probe.disconnect()
      try { t.source.disconnect(t.probe) } catch {}
    }
    trial=null
    buttons()
  }
  function stop() {
    if (!trial) return
    if (getCall()?.ready) send('stop')
    detach()
  }
  function finish(t,timeout=false) {
    if (trial!==t || t.measurement) return
    clearTimeout(t.timer)
    clearTimeout(t.settle)
    const r=t.measurement=measure(t)
    if (timeout) {t.timedOut=true; r.complete=false}
    let note=r.complete ? '已取得计时，请确认实际听感。' :
      '未取得完整证据。可记录未通过，或检查设备后重测。'
    if (r.complete && r.latency_ms!=null) note='说完至首声 '+r.latency_ms+' 毫秒。请确认回答正确。'
    if (r.complete && r.silence_ms!=null) note='开口至静音 '+r.silence_ms+' 毫秒。'+
      (r.expected_quiet?'请确认之后保持安静。':'请确认旧回答没有继续。')
    if (r.unwanted_follow_up) note='未取得通过证据。停止后仍有回答或播放。'
    if (r.replay_complete===false) note='未取得完整回放证据。请检查是否跳字。'
    if (timeout) note='等待超时，请检查麦克风和输出设备。'
    write('testNote',note)
    buttons()
  }
  function onEvent(d) {
    if (d.type==='ready') {
      saveLink()
      // Page-local ordinal only. Neither a device nor a server identifier.
      link={mode:mode(),call_number:links.length+1,last:-10000,spoken:false,rendered:false,muted:false,observed_15min:false}
      refresh()
      return
    }
    if (d.type==='disconnected') {
      detach()
      if (dialog.open) dialog.close()
      saveLink()
      refresh()
      return
    }
    if (d.type==='stats') {updateLink(d);return}
    if (link) {
      if (d.type==='final' && !d.metrics?.typed) link.spoken=true
      if (d.type==='render_start') link.rendered=true
      if (d.type==='muted' && d.value) {
        link.muted=true
        link.observed_15min=false
      }
    }
    const t=trial
    if (!t || t.arming || t.timedOut || !reviewEvents.has(d.type)) return
    // A late activity, gate or replay can change the outcome before the
    // listener clicks. Invalidate the old decision and wait for quiet again.
    if (t.measurement) {
      t.measurement=null
      write('testNote','正在核对后续事件，请稍候。')
      buttons()
    }
    const observed=performance.now()
    const e={type:d.type,turn_id:d.turn_id,at:d.at??observed,observed,reason:d.reason,
      metrics:{typed:!!d.metrics?.typed,cancel_cancelled:d.metrics?.cancel_cancelled},
      closed:d.closed,command:d.command,savedSamples:d.savedSamples,samples:d.samples,
      frameMs:d.frame!=null?d.frame*1000/d.sampleRate:null}
    t.events.push(e)
    if (e.type==='thinking' && t.turn==null) t.turn=e.turn_id
    if (e.type==='render_start' && !t.prompted) {
      t.prompted=true
      write('testNote',t.kind==='echo'?'正在播放，请保持安静。':
        ['interrupt','feedback'].includes(t.kind)?'现在请说上面的短句。':'正在回答。请听完再判断。')
    }
    if (d.type==='final' && !d.metrics?.typed) {
      write('testNote','听到“'+d.text+'”。等待本轮结束。')
    }
    if (e.type==='error') {finish(t,true);return}
    if ((e.type==='done'||e.type==='released') && e.turn_id===t.turn) t.settling=true
    if (t.settling) {
      // The server can release the old synthesis before recognition of the
      // command finishes. Wait for that turn and the final audio callbacks.
      clearTimeout(t.settle)
      const pending=t.kind==='interrupt' && !t.events.some(v=>v.turn_id>t.turn &&
        (v.type==='thinking' || v.type==='done'))
      const delay=pending ? 3000 : ['echo','interrupt'].includes(t.kind) ? 1250 : 750
      t.settle=setTimeout(()=>finish(t),delay)
    }
  }
  window.addEventListener('ai-sounds',e=>onEvent(e.detail))

  function start() {
    const c=getCall()
    if (!dialog.open || !available() || c.turn || trial) return
    const t=trial={mode:mode(),kind:kind.value,index:Number(index.value),events:[],arming:true}
    buttons()
    write('testNote','正在准备，请先保持安静。')
    try {
      const a=c.audio
      t.probe=new AudioWorkletNode(a,'input-meter',{
        outputChannelCount:[1],channelCount:1,channelCountMode:'explicit',
        processorOptions:{speaker:t.mode==='speaker'}
      })
      t.source=c.guard || a.createMediaStreamSource(c.mic)
      t.probe.port.onmessage=({data})=>{
        if (trial===t) onEvent({...data,sampleRate:a.sampleRate,
          at:performance.now()+(data.frame/a.sampleRate-a.currentTime)*1000})
      }
      t.probe.onprocessorerror=()=>{if (trial===t) {stop();prompt('输入计时未能启动，请重新连接。')}}
      t.source.connect(t.probe).connect(a.destination)
      send('stop')
      t.arm=setTimeout(()=>{
        if (trial!==t) return
        if (c!==getCall() || !dialog.open || !available()) {detach();return}
        t.arming=false
        t.start=performance.now()
        t.timer=setTimeout(()=>finish(t,true),65000)
        if (['interrupt','feedback','echo'].includes(t.kind)) {
          write('testNote','等待清禾开始说话。')
          send('prompt',{text:plan.intros[t.index%plan.intros.length]})
        } else write('testNote','现在请读上面的句子。')
        buttons()
      },400)
    } catch {
      stop()
      prompt('无法建立计时，请重新接通对话。')
    }
  }
  function score(passed) {
    if (!trial || !dialog.open || !available() || trial.arming || (passed && !trial.measurement?.complete)) return
    const t=trial
    records.push({...t.measurement||measure(t),passed,call_number:link.call_number})
    stop()
    populate()
    prompt('已记录 '+keyFor(t.kind,t.index)+(passed?' 通过。':' 未通过。')+
      (items().length && new Set(items().map(r=>r.key)).size===count(plan,t.kind) ?
        '这组已测完，可切换测试内容或导出。' : '准备好后再开始。'))
    send('stats')
  }
  $('reviewDevices').onclick=async()=>{
    const c=getCall()
    if (!available() || dialog.open) return
    try {
      if (!plan) plan=await (await request('assessment')).json()
      if(c!==getCall() || !available() || dialog.open) return
      populate()
      clearInterval(ticker)
      ticker=setInterval(tick,1000)
      tick()
      dialog.showModal()
      send('stats')
    } catch {
      write('alert','未能加载本机复验清单，请检查项目目录。')
      show('alert',true)
    }
  }
  kind.onchange=populate
  index.onchange=()=>prompt()
  $('testStart').onclick=start
  $('testReset').onclick=()=>{stop();prompt('本次尝试已取消。请重新开始。')}
  $('testPass').onclick=()=>score(true)
  $('testFail').onclick=()=>score(false)
  $('closeReview').onclick=()=>dialog.close()
  dialog.addEventListener('close',()=>{if (!dialog.open) stop()})
  $('testExport').onclick=()=>{
    if (!plan || !(link || links.length)) return
    const sessions=[...links]
    if (link) {
      const {last,...snapshot}=link
      sessions.push(snapshot)
    }
    const data={
      schema:2,source:'browser_measurement_and_manual_review',independent_verification:false,
      time:new Date().toISOString(),limits:plan.limits,summary:summarizeReview(records,plan.limits),
      sessions,records
    }
    const a=document.createElement('a')
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}))
    a.href=url
    a.download='AI-Sounds-设备复验-'+Date.now()+'.json'
    a.click()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  return refresh
}
