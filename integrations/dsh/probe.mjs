/** Test consumer for the unmodified DSH registry in a disposable headless profile. */
import { writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { createHash } from 'node:crypto'

export default async function consume(ctx) {
  const dir = process.env.AI_SOUNDS_EVIDENCE
  const service = ctx.textToSpeech
  for (let i=0; i<100 && !service.snapshot().providers.length; i++)
    await new Promise(resolve => setTimeout(resolve, 30))
  const snap = service.snapshot()
  const spec = service.resolve({ text: '你好，语音服务已经准备好了。' })
  const result = { ...snap, selectedVoice: spec.voice, unknownVoiceRejected: false }
  try { service.resolve({text: '测试', voice: 'not-registered'}) }
  catch { result.unknownVoiceRejected = true }
  writeFileSync(join(dir, 'provider.json'), JSON.stringify(result, null, 2))
  if (process.env.AI_SOUNDS_REGISTER_ONLY === '1') return
  const signal = new AbortController()
  const stream = service.synthesize(spec,signal.signal)
  const chunks = []
  for await (const chunk of stream) chunks.push(Buffer.from(chunk))
  const audio = Buffer.concat(chunks)
  if (audio.length < 9600 || audio.length % 2 !== 0) throw new Error('Invalid sample count')
  const abort = new AbortController()
  const interrupted = service.resolve({ text: '这是一段用于测试主动取消的长回复。'.repeat(8) })
  let pre = 0, late = 0, stopped = false
  try {
    for await (const chunk of service.synthesize(interrupted,abort.signal)) {
      if (abort.signal.aborted) late += chunk.length
      else { pre += chunk.length; abort.abort() }
    }
  } catch { stopped = abort.signal.aborted }
  writeFileSync(join(dir, 'test.pcm'), audio)
  writeFileSync(join(dir, 'test.json'), JSON.stringify({
    chunks: chunks.length, bytes: audio.length, sha256: createHash('sha256').update(audio).digest('hex'),
    aborted: stopped, bytesBeforeStop: pre, bytesAfterStop: late
  }, null, 2))
}
