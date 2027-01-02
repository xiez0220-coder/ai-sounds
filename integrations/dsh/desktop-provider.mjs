/**
 * Cordis plugin for Desktop DSH (@deepseek-ai/dsh-text-to-speech 0.4.x).
 * Registers local "清禾 · 本地语音" (ai-sounds) provider and auto-starts Phase 1 gateway on demand.
 */
import { readFileSync } from 'node:fs'
import { join, delimiter, isAbsolute } from 'node:path'
import { randomUUID } from 'node:crypto'
import { execFile } from 'node:child_process'
import { SpeechSynthesisError } from '@deepseek-ai/dsh-text-to-speech'

const info = Object.freeze({
  id: 'ai-sounds',
  name: '清禾 · 本地语音',
  location: 'host-local',
  maxCharacters: 500,
  audio: { encoding: 'pcm-s16le', sampleRate: 24000 },
  voices: ['qinghe'],
})

function loadConfig() {
  try {
    return JSON.parse(readFileSync(new URL('./ai-sounds-desktop.json', import.meta.url), 'utf8'))
  } catch {
    return {}
  }
}

const cfg = loadConfig()
const REPO = process.env.AI_SOUNDS_REPO || cfg.repo || ''
const RUNTIME = process.env.AI_SOUNDS_RUNTIME || cfg.runtime || 'D:\\AI-Sounds-Runtime'
const PRIVATE = process.env.AI_SOUNDS_PRIVATE || cfg.private || 'D:\\AI-Sounds-Private'

function ensureGateway(port) {
  if (![REPO, RUNTIME, PRIVATE].every(isAbsolute) || REPO.includes(delimiter)) {
    return Promise.reject(new Error('Invalid AI Sounds paths in ai-sounds-desktop.json'))
  }
  const py = join(RUNTIME, 'env', 'speech', 'Scripts', 'python.exe')
  return new Promise((resolve, reject) => {
    execFile(
      py,
      ['-B', '-P', '-m', 'aisounds.launch', '--reuse', '--phase', '1', '--no-browser', '--port', String(port)],
      {
        cwd: REPO,
        timeout: 30000,
        windowsHide: true,
        env: {
          ...process.env,
          PYTHONPATH: REPO,
          AI_SOUNDS_RUNTIME: RUNTIME,
          AI_SOUNDS_PRIVATE: PRIVATE,
          PYTHONUTF8: '1',
          PYTHONDONTWRITEBYTECODE: '1',
        },
      },
      (err) => (err ? reject(err) : resolve()),
    )
  })
}

export function createProvider() {
  return {
    info,
    async *synthesize({ text, voice }, signal) {
      if (voice !== info.voices[0] || !text?.trim() || text.length > info.maxCharacters) {
        throw new SpeechSynthesisError('text-rejected', 'Invalid local speech input')
      }
      const port = Number(process.env.AI_SOUNDS_PORT || 17860)
      if (!Number.isInteger(port) || port < 1024 || port > 65535) {
        throw new SpeechSynthesisError('service-unavailable', 'Invalid local port')
      }
      const base = 'http://127.0.0.1:' + port + '/v1'
      const requestId = randomUUID()
      let reader
      let ended = false
      try {
        signal.throwIfAborted()
        await ensureGateway(port)
        signal.throwIfAborted()
        const key = readFileSync(join(PRIVATE, 'config', 'dsh.key'), 'utf8').trim()
        if (!key || !/^[\w-]{32,100}$/.test(key)) throw new Error('Missing local credential')
        const headers = { 'Content-Type': 'application/json', Authorization: 'Bearer ' + key }
        const body = JSON.stringify({ text, voice_id: voice, format: 'pcm', request_id: requestId })

        const response = await fetch(base + '/speak', {
          method: 'POST',
          headers,
          redirect: 'error',
          signal: AbortSignal.any([signal, AbortSignal.timeout(240000)]),
          body,
        })

        if (response.status === 204) {
          ended = true
          return
        }
        if (!response.ok) {
          await response.body?.cancel()
          throw new SpeechSynthesisError(
            response.status === 429
              ? 'rate-limited'
              : response.status === 422
                ? 'text-rejected'
                : 'service-unavailable',
            'Local speech rejected the request',
          )
        }
        if (
          response.headers.get('x-request-id') !== requestId ||
          response.headers.get('x-sample-format') !== 's16le' ||
          response.headers.get('x-sample-rate') !== '24000' ||
          response.headers.get('x-channels') !== '1'
        ) {
          await response.body?.cancel()
          throw new Error('Unknown local audio format')
        }
        reader = response.body.getReader()
        let total = 0
        while (true) {
          const { done, value } = await reader.read()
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
    },
  }
}

export default function registerLocalSpeech(ctx) {
  const unregister = ctx.textToSpeech.register(createProvider())
  ctx.effect(() => unregister)
}
