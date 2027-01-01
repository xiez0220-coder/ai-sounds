/** Cordis plugin for @deepseek-ai/dsh-text-to-speech. No cloud fallback. */
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { randomUUID } from 'node:crypto'
import { SpeechSynthesisError } from '@deepseek-ai/dsh-text-to-speech'

const info = Object.freeze({
  id: 'ai-sounds', name: '清禾 · 本地语音', location: 'host-local',
  maxCharacters: 500, audio: { encoding: 'pcm-s16le', sampleRate: 24000 },
  voices: ['qinghe']
})

export function createProvider() {
  return {
    info,
    async *synthesize({ text, voice }, signal) {
      if (voice !== info.voices[0] || !text?.trim() || text.length > info.maxCharacters)
        throw new SpeechSynthesisError('text-rejected', 'Invalid local speech input')
      const port = Number(process.env.AI_SOUNDS_PORT || 17860)
      if (!Number.isInteger(port) || port < 1024 || port > 65535)
        throw new SpeechSynthesisError('service-unavailable', 'Invalid local port')
      const root = process.env.AI_SOUNDS_PRIVATE || 'D:\\AI-Sounds-Private'
      const base = 'http://127.0.0.1:' + port + '/v1'
      const requestId = randomUUID()
      let reader
      let ended = false
      try {
        signal.throwIfAborted()
        const key = readFileSync(join(root, 'config', 'dsh.key'), 'utf8').trim()
        if (!key || !/^[\w-]{32,100}$/.test(key)) throw new Error('Missing local credential')
        const headers = { 'Content-Type': 'application/json', Authorization: 'Bearer ' + key }
        const response = await fetch(base + '/speak', {
          method: 'POST', headers, redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(240000)]),
          body: JSON.stringify({ text, voice_id: voice, format: 'pcm', request_id: requestId })
        })
        if (response.status === 204) { ended = true; return }
        if (!response.ok) {
          await response.body?.cancel()
          throw new SpeechSynthesisError(response.status === 429 ? 'rate-limited' :
            response.status === 422 ? 'text-rejected' : 'service-unavailable', 'Local speech rejected the request')
        }
        if (response.headers.get('x-request-id') !== requestId ||
            response.headers.get('x-sample-format') !== 's16le' ||
            response.headers.get('x-sample-rate') !== '24000' ||
            response.headers.get('x-channels') !== '1') {
          await response.body?.cancel()
          throw new Error('Unknown local audio format')
        }
        reader = response.body.getReader()
        let total = 0
        while (true) {
          const {done, value} = await reader.read()
          signal.throwIfAborted()
          if (done) break
          total += value.length
          yield value
        }
        if (!total || total % 2) throw new Error('Partial audio frame')
        ended = true
      } catch (error) {
        if (signal.aborted) throw signal.reason
        if (error instanceof SpeechSynthesisError) throw error
        throw new SpeechSynthesisError('service-unavailable', 'Local speech is unavailable')
      } finally {
        if (reader && !ended) await reader.cancel().catch(() => {})
        reader?.releaseLock()
      }
    }
  }
}

export default function registerLocalSpeech(ctx) {
  const unregister = ctx.textToSpeech.register(createProvider())
  ctx.effect(() => unregister)
}
