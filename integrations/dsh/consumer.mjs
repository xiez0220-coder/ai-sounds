/** Reads exactly one local selection through stdin. No shell commands or cloud providers. */
import { readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'

export default async function consume(ctx) {
  const tts = ctx.textToSpeech
  for (let i = 0; i < 100 && !tts.snapshot().providers.length; ++i) await delay(30)
  const { text, stopAfterFirst } = JSON.parse(readFileSync(0, 'utf8'))
  const spec = tts.resolve({ text })
  const { id, audio, location } = spec.provider.info
  if (id !== 'ai-sounds' || location !== 'host-local' || audio.sampleRate !== 24000 ||
      audio.encoding !== 'pcm-s16le' || spec.voice !== 'qinghe')
    throw new Error('No matching local voice')
  const controller = new AbortController()
  const chunks = []
  let late = 0
  let stopped = false
  const clock = performance.now()
  let first = null
  try {
    for await (const chunk of tts.synthesize(spec, controller.signal)) {
      if (controller.signal.aborted) { late += chunk.length; continue }
      if (first === null) first = performance.now() - clock
      chunks.push(Buffer.from(chunk))
      if (stopAfterFirst) controller.abort()
    }
  } catch (err) {
    if (!controller.signal.aborted) throw err
    stopped = true
  }
  const pcm = Buffer.concat(chunks)
  if (!pcm.length || pcm.length % 2) throw new Error('Not a complete PCM16 buffer')
  const result = { id, location, ...audio, chunks: chunks.length, first_ms: first,
    generation_ms: performance.now() - clock, stopped, late,
    sha256: createHash('sha256').update(pcm).digest('hex'),
    pcm: stopped ? null : pcm.toString('base64') }
  await new Promise(resolve => process.stdout.write(JSON.stringify(result) + '\n', resolve))
}
