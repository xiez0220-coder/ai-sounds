// Run with node --test tests/assessment.mjs. Expect no failures or output files.
// These synthetic events check scoring only. Use the device guide for a real review.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { installReview, measure, summarizeReview } from '../web/verify.js'

const plan = JSON.parse(readFileSync(new URL('../templates/duplex-cases.json', import.meta.url), 'utf8'))
const start = 120000
const turn = 7
// Control events use the performance clock. Meter events carry an independent
// sample time. Different callback offsets must not change audio durations.
const ws = (type, t, extra = {}) => ({ type, at: start + t, frameMs: null, turn_id: turn, ...extra })
const audio = (type, t, extra = {}) => ({
  type, at: start + t + (type.startsWith('near_') ? 2 : 4), frameMs: 5000 + t, ...extra
})
const gate = (t, closed, command = closed ? 'hold' : 'play', savedSamples = 0) =>
  audio('gate', t, { closed, command, savedSamples })
const replay = (t, samples) => audio('replayed', t, { samples })
const near = (a, b) => [audio('near_start', a), audio('near_end', b)]
const render = (a, b) => [audio('render_start', a), audio('render_end', b)]
const run = (kind, events, index = 0, mode = 'headset') => measure({ kind, index, mode, start, events })
const without = (events, type) => events.filter(e => e.type !== type)
const change = (events, type, extra) => events.map(e => e.type === type ? { ...e, ...extra } : e)

function question(kind = 'latency', gap = 720) {
  const input = kind === 'pause'
    ? [audio('near_start', 60), ws('activity', 160), audio('near_end', 1200 - gap), ...near(1200, 1500)]
    : [audio('near_start', 1000), ws('activity', 1110), audio('near_end', 1500)]
  return [
    ...input, ws('final', 1710, { metrics: {} }),
    ws('thinking', 1711), ws('synthesized', 1840), gate(1850, false),
    ...render(1990.26, 2890), ws('done', 3020)
  ]
}

const intro = [
  ws('final', 20, { metrics: { typed: true } }), ws('thinking', 21),
  ws('synthesized', 110), gate(115, false), audio('render_start', 125)
]
const holding = [
  ...intro, audio('near_start', 370), ws('activity', 442), ws('hold', 462),
  gate(480, true), audio('render_end', 480), audio('near_end', 610)
]
const cut = [
  ...holding, ws('interrupted', 720, { reason: 'stop_phrase' }), gate(728, true, 'mute'),
  ws('released', 735, { metrics: { cancel_cancelled: 1 } })
]
const next = { turn_id: turn + 1 }
const interrupt = [
  ...cut, ws('final', 860, next), ws('done', 861, { ...next, reason: 'stop_command' })
]
const followUp = [
  ...cut, ws('final', 860, next), ws('thinking', 861, next),
  ws('synthesized', 990, next), gate(1000, false), ...render(1060, 1400)
]
const feedback = [
  ...holding, ws('resume', 900, { reason: 'backchannel' }), gate(910, false, 'resume'),
  ...render(980, 1910), ws('done', 2050)
]
const echo = [...intro, audio('render_end', 1910), ws('done', 2050)]

test('question measures final speech edge to first render on the sample clock', () => {
  const q = run('latency', question(), 8, 'speaker')
  assert.equal(q.complete, true)
  assert.equal(q.mode, 'speaker')
  assert.equal(q.key, 'Q09')
  assert.equal(q.start_ms, 1002)
  assert.equal(q.end_ms, 1502)
  assert.equal(q.render_ms, 1994.3)
  assert.equal(q.latency_ms, 490.3)
  assert.equal(q.silence_ms, null)
  assert.equal(q.spoken_turns, 1)
})

test('typed, duplicate and incomplete questions cannot pass', () => {
  const q = question()
  for (const type of ['near_start', 'near_end', 'final', 'thinking', 'render_start', 'done'])
    assert.equal(run('latency', without(q, type)).complete, false, type)
  assert.equal(run('latency', change(q, 'final', { metrics: { typed: true } })).complete, false)
  assert.equal(run('latency', [...q, ws('final', 3030, { turn_id: turn + 1 })]).complete, false)
  assert.equal(run('latency', change(q, 'done', { turn_id: turn + 1 })).complete, false)
  assert.equal(run('latency', change(q, 'final', { at: start + 1400 })).complete, false)
  assert.equal(run('latency', change(q, 'render_start', { frameMs: 6500 })).complete, false)
})

test('a final transcript for another turn cannot supply the answer evidence', () => {
  assert.equal(run('latency', change(question(), 'final', { turn_id: turn - 1 })).complete, false)
})

test('old audio cannot count as a response to a question that has not been submitted', () => {
  const q = question().filter(e => !['render_start', 'render_end', 'gate'].includes(e.type))
  const stale = [...q, ...render(1600, 1670)].sort((a, b) => a.at - b.at)
  assert.equal(run('latency', stale).complete, false)
  // The server can finish first while a jitter buffer still drains in the browser.
  const delayed = [...q, gate(1850, false), ...render(1990, 3190)].sort((a, b) => a.at - b.at)
  assert.equal(run('latency', delayed).complete, true)
})

test('a pause needs two speech segments and at least 500 ms of silence', () => {
  for (const gap of [500, ...plan.pause.map(item => item.ms)]) {
    const record = run('pause', question('pause', gap))
    assert.equal(record.complete, true, String(gap))
    assert.equal(record.latency_ms, 490.3)
  }
  assert.equal(run('pause', question()).complete, false, 'one segment')
  assert.equal(run('pause', question('pause', 499)).complete, false, 'short gap')
})

test('only consecutive speech edges count toward the pause length', () => {
  const ending = question().filter(e => e.at >= start + 1710)
  const input = [audio('near_start', 20), ws('activity', 110), audio('near_end', 340)]
  const brief = [...input, ...near(560, 1020), ...near(1190, 1500), ...ending]
  assert.equal(run('pause', brief).complete, false, 'two short gaps separated by speech')
  const deliberate = [...input, ...near(880, 1020), ...near(1190, 1500), ...ending]
  assert.equal(run('pause', deliberate).complete, true, 'a long gap followed by a short one')
})

test('an answer starting before the second phrase ends is premature', () => {
  const q = question('pause').filter(e => e.type !== 'near_end' || e.frameMs < 6000)
  assert.equal(run('pause', q).complete, false, 'missing second trailing edge')
  const late = [...q, audio('near_end', 2100)].sort((a, b) => a.at - b.at)
  assert.equal(run('pause', late).complete, false, 'second phrase ends during playback')
})

test('interruption separates immediate audio gate, later confirmation and resource release', () => {
  const r = run('interrupt', interrupt)
  assert.equal(r.key, 'I01')
  assert.equal(r.complete, true)
  assert.equal(r.overlap, true)
  assert.equal(r.silence_ms, 110)
  assert.equal(r.latency_ms, null)
  assert.equal(r.gate_ms, 484)
  assert.equal(r.confirm_ms, 720)
  assert.equal(r.release_ms, 735)
  assert.equal(r.cancel_ack, true)
  assert.equal(r.spoken_turns, 1)
  assert.equal(r.quiet_after_stop, true)
})

test('manual stops, missing marks and releases from another turn are not real interruptions', () => {
  for (const type of ['render_start', 'near_start', 'gate', 'interrupted', 'released'])
    assert.equal(run('interrupt', without(interrupt, type)).complete, false, type)
  for (const reason of ['manual', 'cleared'])
    assert.equal(run('interrupt', change(interrupt, 'interrupted', { reason })).complete, false)
  for (const type of ['interrupted', 'released'])
    assert.equal(run('interrupt', change(interrupt, type, { turn_id: turn + 1 })).complete, false)
  assert.equal(run('interrupt', change(interrupt, 'near_start', { frameMs: 5500 })).complete, false)
})

test('a resource release cannot precede cancellation confirmation', () => {
  assert.equal(run('interrupt', change(interrupt, 'released', { at: start + 710 })).complete, false)
})

test('a delayed gate cannot invent overlap once the audible signal has ended', () => {
  for (const gap of [50, 51, 200]) {
    const trace = change(interrupt, 'render_end', audio('render_end', 370 - gap)).sort((a, b) => a.at - b.at)
    const r = run('interrupt', trace)
    assert.equal(r.overlap, gap <= 50, String(gap))
    assert.equal(r.complete, gap <= 50, String(gap))
  }
})

test('opening the old gate or rendering an old tail after interruption fails', () => {
  for (const extra of [[gate(840, false)], render(840, 890)]) {
    assert.equal(run('interrupt', [...interrupt, ...extra]).complete, false, extra[0].type)
  }
})

test('a later answer may open the gate only after synthesis on its own turn', () => {
  const trace = followUp
  const check = events => run('interrupt', events, 15).complete
  assert.equal(check(trace), true)
  for (const type of ['final', 'thinking', 'synthesized']) {
    const missing = trace.filter(e => !(e.type === type && e.turn_id === turn + 1))
    assert.equal(check(missing), false, type)
  }
  const wrong = trace.map(e => e.type === 'synthesized' && e.turn_id === turn + 1
    ? { ...e, turn_id: turn + 2 } : e)
  assert.equal(check(wrong), false)
  const jitter = trace.map(e => e.type === 'gate' && e.frameMs === 6000 ? { ...e, at: start + 986 } : e)
  assert.equal(check(jitter), true, '4 ms of clock skew')
  assert.equal(check([...trace, ...render(810, 910)].sort((a, b) => a.at - b.at)), false)
  assert.equal(check([...trace,gate(1470,false)]), false, 'second open without a new synthesis')
  assert.equal(check(trace.filter(e=>e.type!=='gate'||e.frameMs!==6000)), false, 'no new play event')
  assert.equal(check(trace.map(e=>e.turn_id===turn+1 && e.type==='thinking'
    ? {...e, at:start+849} : e)), false, 'thinking before final')
})

test('only the seven follow-up prompts may open a legitimate later answer', () => {
  for (let i=0; i<plan.interrupt.length; ++i) {
    const quiet = ![11,12,13,15,16,17,18].includes(i+1)
    const result = run('interrupt', followUp, i)
    assert.equal(result.expected_quiet, quiet, result.key)
    assert.equal(result.unwanted_follow_up, quiet, result.key)
    assert.equal(result.complete, !quiet, result.key)
  }
})

test('pure stops need a matching stop receipt and silence after the gate', () => {
  for (const trace of [
    cut, without(interrupt,'done'), change(interrupt,'done',{reason:'answered'}),
    change(interrupt,'done',{turn_id:turn+2}), change(interrupt,'done',{at:start+850}),
    [...interrupt,ws('thinking',1200,next)], [...interrupt,ws('synthesized',1400,next)],
    [...interrupt,gate(1450,false)], [...interrupt, ...render(1490,1530)],
    change(interrupt,'render_end',audio('render_end',482)),
    interrupt.filter(e=>e.command!=='mute'),
    [...interrupt,ws('released',1800)], [...interrupt,ws('done',1800)]
  ]) assert.equal(run('interrupt',trace).complete,false)
  const delayed = [...without(interrupt,'render_end'),audio('render_end',480,{observed:start+1550})]
  assert.equal(run('interrupt',delayed).complete,true,'backdated end delivered after the cut')
  const releaseLast = [...without(interrupt,'released'),ws('released',1100)]
  assert.equal(run('interrupt',releaseLast).complete,true,'cancellation may outlast recognition')
})

test('initial playback needs a play gate tied to the opening synthesis', () => {
  const q=question()
  assert.equal(run('latency',without(q,'gate')).complete,false)
  assert.equal(run('latency',change(q,'gate',{command:'resume'})).complete,false)
  assert.equal(run('latency',change(q,'gate',{frameMs:7010})).complete,false)
  assert.equal(run('latency',change(q,'gate',{at:start+1800})).complete,false)
  assert.equal(run('latency',change(q,'gate',{at:start+1800,observed:start+1841})).complete,true)
})

test('a backchannel may leave playback uninterrupted or briefly hold and resume', () => {
  assert.equal(run('feedback', [...intro, ...near(390, 550), ...echo.slice(intro.length)]).complete, true)
  const r = run('feedback', feedback)
  assert.equal(r.complete, true)
  assert.equal(r.holds, 1)
  assert.equal(r.paused_and_resumed, true)
  assert.equal(run('feedback', without(feedback, 'resume')).complete, false)
  assert.equal(run('feedback', feedback.filter(e => e.type !== 'render_start' || e.frameMs < 5900)).complete, false)
  assert.equal(run('feedback', [...feedback, ws('interrupted', 2051)]).complete, false)
  assert.equal(run('feedback', [...feedback, ws('final', 2100, { turn_id: turn + 1 })]).complete, false)
})

test('a resume before the corresponding hold cannot prove recovery', () => {
  assert.equal(run('feedback', change(feedback, 'resume', { at: start + 450 })).complete, false)
  assert.equal(run('feedback', change(feedback, 'resume', { turn_id: turn + 1 })).complete, false)
  assert.equal(run('feedback', change(feedback, 'hold', { turn_id: turn - 1 })).complete, false)
})

const repeated = [
  ...holding, ws('resume',900), gate(910,false,'resume',4352),
  ws('hold',925), gate(930,true,'hold',3328),
  ws('resume',1150), gate(1152,false,'resume',4480),
  audio('render_start',1160), replay(1222,4352), replay(1316,4480),
  audio('render_end',2180), ws('done',2190)
]

test('multiple holds may postpone an earlier FIFO batch without counting it twice', () => {
  const result=run('feedback',repeated)
  assert.equal(result.holds,2)
  assert.equal(result.complete,true)
  assert.equal(result.replay_complete,true)
  assert.equal(result.saved_samples,8832)
  assert.equal(result.replayed_samples,8832)
  const empty=run('feedback',feedback)
  assert.equal(empty.replay_complete,true)
  assert.equal(empty.saved_samples,0)
  const late=[...without(repeated,'replayed'),replay(1222,4352),replay(1316,4480)]
  assert.equal(run('feedback',late).complete,true,'audio callbacks may follow WS done')
})

test('equal replay totals cannot hide duplicated, reordered or merged batches', () => {
  const before=without(repeated,'replayed')
  for (const extras of [
    [], [replay(1222,4352)], [replay(1316,8832)],
    [replay(1222,4480),replay(1316,4352)],
    [replay(1222,4352),replay(1280,4352),replay(1316,128)],
    [replay(1222,4352),replay(1210,4480)]
  ]) {
    const result=run('feedback',[...before,...extras])
    assert.equal(result.complete,false)
    assert.equal(result.replay_complete,false)
  }
})

test('the meter must acknowledge every hold and resume with valid counts', () => {
  for (const trace of [
    repeated.filter(e=>e.type!=='gate'||e.frameMs!==5930),
    repeated.filter(e=>e.type!=='gate'||e.frameMs!==6152),
    repeated.map(e=>e.command==='resume'?{...e,command:'play'}:e),
    repeated.map(e=>e.command==='resume'?{...e,closed:true}:e),
    [...without(repeated,'replayed'),replay(1020,4352),replay(1316,4480)].sort((a,b)=>a.at-b.at),
    [...repeated, audio('replay_overflow',2250)],
    [...repeated, gate(2210,false)], [...feedback,replay(2051,128)],
    ...[undefined,null,-1,1.5,'0'].map(n=>feedback.map(e=>e.command==='resume'?{...e,savedSamples:n}:e))
  ]) {
    const result=run('feedback',trace)
    assert.equal(result.replay_complete,false)
    assert.equal(result.complete,false)
  }
})

test('a late open microphone segment prevents a premature manual pass', () => {
  for (const [kind,trace] of [['interrupt',interrupt],['feedback',feedback]]) {
    assert.equal(run(kind,without(trace,'near_end')).complete,false)
    assert.equal(run(kind,[...trace,audio('near_start',2500)]).complete,false)
  }
})

test('echo requires uneventful playback. An extra voice, hold or trigger invalidates it', () => {
  assert.equal(run('echo', echo).complete, true)
  for (const type of ['activity', 'hold', 'final', 'interrupted'])
    assert.equal(run('echo', [...echo, ws(type, 2100)]).complete, false, type)
  assert.equal(run('echo', without(echo, 'done')).complete, false)
})

const traces = { latency: question(), pause: question('pause'), interrupt, feedback, echo }
test('no kind accepts an error, unrelated job or replay overflow', () => {
  for (const [kind, trace] of Object.entries(traces)) {
    for (const type of ['error', 'job', 'replay_overflow'])
      assert.equal(run(kind, [...trace, ws(type, 4000)]).complete, false, kind + ' ' + type)
  }
})

test('measure drops raw audio, text, identifiers and credential-bearing event fields', () => {
  const events = question().map(e => ({
    ...e, text: 'private', request_id: 'private', deviceId: 'private',
    session_id: 'private', metrics: { transcript: 'private', pcm: 'private', token: 'private' }
  }))
  const record = run('latency', events)
  assert.equal(record.complete, true)
  assert.doesNotMatch(JSON.stringify(record), /private|turn_id|request_id|deviceId|session_id|transcript|pcm|token/)
})

function suite(mode = 'headset') {
  return Object.entries(traces).flatMap(([kind, trace]) => {
    const cases = kind === 'echo' ? plan.echo.delay_ms : plan[kind]
    return cases.map((_, i) => ({ ...run(kind, trace, i, mode), passed: true }))
  })
}
const summary = rows => summarizeReview(rows, plan.limits)
const first = rows => summary(rows).headset.first
const edit = (rows, key, patch) => rows.map(r => r.key === key ? { ...r, ...patch } : r)

test('missing questions, missing scenes and repeated trials cannot inflate coverage', () => {
  assert.deepEqual(summary([]), {})
  const rows = suite()
  for (const key of ['Q30', 'I20', 'B20', 'P10', 'E10']) {
    const other = rows.filter(r => r.key !== key)
    const s = first([...other, ...other])
    assert.equal(s.completed, 89)
    assert.equal(s.attempts, 178)
    assert.equal(s.questions_met, key !== 'Q30')
    assert.equal(s.scenes_met, key === 'Q30')
  }
})

test('out-of-range scenario IDs cannot replace missing planned cases', () => {
  const rows = suite()
  assert.equal(first(edit(rows, 'Q30', { key: 'Q31' })).questions_met, false)
  assert.equal(first(edit(rows, 'E10', { key: 'E11' })).scenes_met, false)
  assert.equal(first(edit(rows, 'I20', { key: 'J20' })).scenes_met, false)
  assert.equal(first(edit(rows, 'B20', { key: 'B00' })).scenes_met, false)
  assert.equal(first(edit(rows, 'P10', { key: 'P010' })).scenes_met, false)
})

test('headset and speaker retests keep the first and last decisions independently', () => {
  const headset = suite(), speaker = suite('speaker')
  const rows = [...edit(headset, 'Q01', { passed: false }), ...speaker,
    { ...headset[0], passed: false }, headset[0], { ...speaker.at(-1), passed: false }]
  const before = structuredClone(rows)
  const s = summary(rows)
  assert.deepEqual(rows, before)
  assert.equal(s.headset.first.attempts, 92)
  assert.equal(s.headset.latest.completed, 90)
  assert.equal(s.headset.first.questions_met, false)
  assert.equal(s.headset.latest.questions_met, true)
  assert.equal(s.headset.latest.scenes_met, true)
  assert.equal(s.speaker.latest.attempts, 91)
  assert.equal(s.speaker.first.questions_met, true)
  assert.equal(s.speaker.first.scenes_met, true)
  assert.equal(s.speaker.latest.echo_triggers, 1)
  assert.equal(s.speaker.latest.scenes_met, false)
})

test('the median averages the middle two values and p95 uses nearest rank, including exact limits', () => {
  const q = [...Array(14).fill(400), 900, 1100, ...Array(12).fill(1500), 2000, 4000]
  const rows = suite().map(r => r.kind === 'latency' ? { ...r, latency_ms: q.pop() } :
    r.kind === 'interrupt' ? { ...r, silence_ms: r.key === 'I01' ? 400 : 300 } : r)
  const s = first(rows)
  assert.deepEqual(s.latency, { n: 30, p50: 1000, p95: 2000, max: 4000 })
  assert.deepEqual(s.silence, { n: 20, p50: 300, p95: 300, max: 400 })
  assert.equal(s.questions_met, true)
  assert.equal(s.scenes_met, true)
  assert.equal(first(edit(rows, 'Q02', { latency_ms: 2001 })).questions_met, false)
  assert.equal(first(edit(rows, 'Q15', { latency_ms: 1101 })).questions_met, false)
  assert.equal(first(edit(rows, 'I02', { silence_ms: 301 })).scenes_met, false)
})

test('one miss, two false stops and one premature answer exhaust the allowed errors', () => {
  const rows = suite().map(r => ['I01', 'B01', 'B02', 'P01'].includes(r.key)
    ? { ...r, passed: false, complete: false, silence_ms: null } : r)
  const s = first(rows)
  assert.equal(s.silence.n, 19)
  assert.equal(s.misses, 1)
  assert.equal(s.false_stops, 2)
  assert.equal(s.early_or_failed, 1)
  assert.equal(s.held_feedback, 20)
  assert.equal(s.scenes_met, true)
  for (const key of ['I02', 'B03', 'P02', 'E01'])
    assert.equal(first(edit(rows, key, { passed: false })).scenes_met, false, key)
  assert.equal(first(edit(rows, 'I02', { silence_ms: null })).scenes_met, false)
})

test('invalid timings must not improve acceptance', () => {
  const rows = suite()
  for (const value of [null, NaN, Infinity, -1, 0]) {
    const s = first(edit(rows, 'Q07', { latency_ms: value }))
    assert.equal(s.questions_met, false, String(value))
    assert.equal(s.latency.n, 29)
  }
  const mixed = edit(edit(rows, 'I01', { silence_ms: -2 }), 'I02', { silence_ms: -1 })
  assert.equal(first(mixed).scenes_met, false)
})

test('a manual pass cannot replace incomplete instrument evidence', () => {
  const rows = suite()
  assert.equal(first(edit(rows, 'Q01', { complete: false })).questions_met, false)
  assert.equal(first(edit(rows, 'E10', { complete: false })).scenes_met, false)
  assert.equal(first(edit(rows, 'Q01', { complete: undefined })).questions_met, false)
  assert.equal(first(edit(rows, 'Q01', { passed: undefined })).questions_met, false)
})

test('quiet commands and recovery are separately auditable beyond the numerical limits', () => {
  const rows=suite()
  const base=first(rows)
  assert.equal(base.stop_commands,13)
  assert.equal(base.quiet_confirmed,13)
  assert.equal(base.scenes_strict_met,true)
  const wrong=edit(rows,'I09',{ ...run('interrupt',followUp,8), passed:false })
  const a=first(wrong)
  assert.equal(a.misses,1)
  assert.equal(a.unwanted_follow_up,1)
  assert.equal(a.quiet_confirmed,12)
  assert.equal(a.scenes_met,true)
  assert.equal(a.scenes_strict_met,false)
  const b=first(edit(rows,'B13',{ ...run('feedback',without(repeated,'replayed'),12), passed:false }))
  assert.equal(b.feedback_recovery_incomplete,1)
  assert.equal(b.scenes_met,true)
  assert.equal(b.scenes_strict_met,false)
  const c=first(edit(rows,'B02',{ buffer_overflow:true, passed:false }))
  assert.equal(c.buffer_overflows,1)
  assert.equal(c.scenes_strict_met,false)
  const retest=summary([...wrong,rows.find(r=>r.key==='I09')])
  assert.equal(retest.headset.first.scenes_strict_met,false)
  assert.equal(retest.headset.latest.scenes_strict_met,true)
})

function guide(t) {
  // Minimal in-memory controls. No browser, media streams, network or downloads.
  t.mock.timers.enable({apis:['setTimeout','setInterval']})
  let now=start, receive, blob
  t.mock.method(performance,'now',()=>now)
  t.mock.method(URL,'createObjectURL',value=>{blob=value; return 'mock'})
  const controls={}, state={call:null,busy:false,probes:0}
  const el=id=>controls[id]??={
    open:false,options:[],children:new Set(),
    add(option){this.options.push(option)},
    replaceChildren(){this.options=[]},
    append(button){
      button.parentElement?.children.delete(button)
      button.parentElement=this
      this.children.add(button)
    },
    addEventListener(event,callback){this[event+'Listener']=callback},
    showModal(){this.open=true},
    close(){this.open=false;this.closeListener?.()}
  }
  const stubs={
    window:{addEventListener(_,callback){receive=callback}},
    document:{getElementById:el,createElement:()=>({click(){}})},
    Option:class {constructor(text,value){Object.assign(this,{text,value})}},
    AudioWorkletNode:class {constructor(){state.probes++} port={}; connect(){} disconnect(){}}
  }
  for (const [name,value] of Object.entries(stubs)) {
    const old=Object.getOwnPropertyDescriptor(globalThis,name)
    Object.defineProperty(globalThis,name,{value,configurable:true})
    t.after(()=>{if (old) Object.defineProperty(globalThis,name,old); else delete globalThis[name]})
  }
  const tick=ms=>{now+=ms; t.mock.timers.tick(ms)}
  const sendEvents=events=>{
    for (const e of events) {
      now=Math.max(now,e.observed??e.at)
      const frame=e.frameMs==null?null:e.frameMs*48
      receive({detail:{...e,frame,sampleRate:48000,text:'private',session_id:'private'}})
    }
  }
  const request=t.mock.fn(async()=>({json:async()=>plan})), send=t.mock.fn()
  el('testKind').value='latency'
  el('testActions').append(el('testExport'))
  const refresh=installReview({request,send,getCall:()=>state.call,isBusy:()=>state.busy})
  const connect=(mode='headset')=>{
    el('mode').value=mode
    state.call={ready:true,start:now,audio:{sampleRate:48000},guard:{connect:node=>node,disconnect(){}}}
    refresh()
    sendEvents([ws('ready',0)])
  }
  const disconnect=()=>{
    state.call=null
    refresh()
    sendEvents([ws('disconnected',0)])
  }
  const download=async()=>{
    blob=null
    el('testExport').onclick()
    return blob.text()
  }
  refresh()
  return {el,state,request,send,refresh,tick,sendEvents,connect,disconnect,download}
}

test('late callbacks lock the guide again until a human reviews the updated evidence', async t => {
  const {el,connect,tick,sendEvents,download}=guide(t)
  connect('speaker')
  el('testKind').value='interrupt'
  await el('reviewDevices').onclick()
  el('testStart').onclick()
  tick(400)
  sendEvents(cut)
  tick(1400)
  assert.equal(el('testPass').disabled,true,'old release is not a stop receipt')
  sendEvents(interrupt.slice(cut.length))
  tick(1300)
  assert.equal(el('testPass').disabled,false)
  assert.equal(el('testPass').hidden,false,'the guide has not scored the trial automatically')
  sendEvents([ws('thinking',4000,{turn_id:turn+2})])
  assert.equal(el('testPass').disabled,true,'the old decision is invalid immediately')
  el('testPass').onclick()
  tick(1300)
  assert.equal(el('testPass').disabled,true)
  el('testFail').onclick()

  el('testKind').value='feedback'
  el('testKind').onchange()
  el('testStart').onclick()
  tick(400)
  sendEvents(without(repeated,'replayed'))
  tick(800)
  assert.equal(el('testPass').disabled,true)
  sendEvents(repeated.filter(e=>e.type==='replayed'))
  tick(800)
  assert.equal(el('testPass').disabled,false,'delayed callbacks have accounted for both buffers')
  el('testPass').onclick()
  const raw=await download(), report=JSON.parse(raw)
  assert.doesNotMatch(raw,/private|session_id|turn_id|request_id|transcript|pcm|token/)
  assert.equal(report.independent_verification,false)
  assert.deepEqual(report.records.map(r=>r.passed),[false,true])
  assert.equal(report.records[0].unwanted_follow_up,true)
  assert.equal(report.records[1].replayed_samples,8832)
})

test('same-mode reconnect starts at zero and preserves every previous submission offline', async t => {
  const {el,state,request,send,tick,connect,disconnect,download}=guide(t)
  connect()
  await el('reviewDevices').onclick()
  const submit=()=>{el('testStart').onclick();tick(400);el('testFail').onclick()}
  for (let n=0;n<29;n++) submit()
  assert.match(el('testProgress').textContent,/Q30.*本次已记录 29 \/ 30/)
  el('testStart').onclick() // unsubmitted, not a thirtieth result
  disconnect()
  tick(500)
  assert.equal(el('review').open,false)
  assert.equal(el('reviewDevices').hidden,true)
  assert.equal(el('savedReview').hidden,false)
  assert.equal(el('testExport').disabled,false)
  assert.equal(el('testExport').parentElement,el('savedReview'))
  assert.equal(el('testActions').children.size,0)
  const sent=send.mock.callCount(), probes=state.probes
  const first=JSON.parse(await download())
  assert.equal(first.sessions.length,1)
  assert.equal(first.records.length,29)
  assert.ok(first.records.every(r=>r.call_number===1))
  await el('reviewDevices').onclick()
  el('testStart').onclick()
  tick(400)
  assert.equal(send.mock.callCount(),sent)
  assert.equal(request.mock.callCount(),1)
  assert.equal(state.probes,probes)
  connect()
  await el('reviewDevices').onclick()
  assert.equal(el('savedReview').hidden,true)
  assert.equal(el('savedReview').children.size,0)
  assert.equal(el('testExport').parentElement,el('testActions'))
  assert.match(el('testProgress').textContent,/Q01.*本次已记录 0 \/ 30/)
  assert.ok(el('testIndex').options.every(o=>!o.text.includes('已测')))
  el('testIndex').value='1'
  el('testIndex').onchange()
  submit()
  assert.match(el('testProgress').textContent,/Q01.*本次已记录 1 \/ 30/)
  assert.doesNotMatch(el('testNote').textContent,/已测完/)
  assert.deepEqual(el('testIndex').options.filter(o=>o.text.includes('已测')).map(o=>o.value),['1'])
  el('closeReview').onclick()
  disconnect()
  const second=JSON.parse(await download())
  assert.deepEqual(second.sessions.map(s=>s.call_number),[1,2])
  assert.deepEqual(second.records.slice(0,29),first.records)
  assert.equal(second.records.length,30)
  assert.equal(second.records.at(-1).call_number,2)
  assert.equal(second.records.at(-1).key,'Q02')
  assert.equal(second.summary.headset.first.attempts,30)
})

test('mute or background work permits export only and cancels a pending prompt', async t => {
  const {el,state,connect,tick,refresh,request,send,download}=guide(t)
  connect()
  el('testKind').value='echo'
  await el('reviewDevices').onclick()
  el('testStart').onclick()
  tick(400)
  el('testFail').onclick()
  for (const block of ['muted','busy']) {
    const owner=block==='busy'?state:state.call
    el('testStart').onclick()
    owner[block]=true
    refresh()
    assert.equal(el('review').open,false)
    assert.equal(el('reviewDevices').disabled,true)
    assert.equal(el('testStart').disabled,true)
    assert.equal(el('savedReview').hidden,false)
    assert.equal(el('testExport').parentElement,el('savedReview'))
    const probes=state.probes, sent=send.mock.callCount()
    await el('reviewDevices').onclick()
    el('testStart').onclick()
    tick(500)
    el('testFail').onclick()
    const data=JSON.parse(await download())
    assert.deepEqual(data.records.map(r=>r.key),['E01'])
    assert.equal(send.mock.callCount(),sent)
    assert.equal(request.mock.callCount(),1)
    assert.equal(state.probes,probes)
    owner[block]=false
    refresh()
    await el('reviewDevices').onclick()
    assert.equal(el('review').open,true)
    assert.match(el('testProgress').textContent,/E02.*本次已记录 1 \/ 10/)
  }
})

test('a pending checklist cannot open the guide after the call becomes unavailable', async t => {
  const {el,connect,refresh,state,request}=guide(t)
  assert.equal(el('savedReview').hidden,true)
  assert.equal(el('testExport').disabled,true)
  await el('reviewDevices').onclick()
  assert.equal(request.mock.callCount(),0)
  connect()
  const opening=el('reviewDevices').onclick()
  state.busy=true
  refresh()
  await opening
  assert.equal(el('review').open,false)
  assert.equal(el('testStart').disabled,true)
  assert.equal(state.probes,0)
})

test('current call needs both gap measurements and continuous input for fifteen minutes', async t => {
  const {el,connect,state,sendEvents,download}=guide(t)
  connect()
  state.call.mic={getAudioTracks:()=>[{enabled:true,readyState:'live'}]}
  await el('reviewDevices').onclick()
  sendEvents(question())
  const rtc={
    received_frames:45015, send_frames:45012, rx_while_tx:120, speech_frames:99,
    speech_with_fresh_input:98, max_rx_gap_ms:67.2, max_tx_gap_ms:108, sender_stalls:4,
    underruns:0, lost:0, local_only:true, error:null
  }
  const check=async(update,expected)=>{
    sendEvents([ws('stats',900100,{rtc:{...rtc,...update}})])
    const s=JSON.parse(await download()).sessions[0]
    assert.equal(s.observed_15min,expected)
    return el('linkState').textContent
  }
  assert.match(await check({},true),/已记录 15 分钟连续收发/)
  assert.match(await check({max_rx_gap_ms:999.9},true),/80 毫秒 4 次/)
  for(const key of ['max_rx_gap_ms','max_tx_gap_ms']){
    assert.match(await check({[key]:1000},false),/断流/)
    await check({[key]:32000},false)
    for (const bad of [null,undefined,-1,NaN,'35']) await check({[key]:bad},false)
  }
  await check({},true)
  sendEvents([ws('muted',900200,{value:true})])
  assert.equal(JSON.parse(await download()).sessions[0].observed_15min,false)
  assert.match(await check({},false),/本次有静音/)
})
