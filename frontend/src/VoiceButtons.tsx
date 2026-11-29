import { useEffect, useRef, useState } from 'react'
import { get, postBlob, postForBlob } from './api'

/** Voice for the case chat (Gradium, through our backend so the key never reaches the browser).
 *  Speech only ever becomes a normal typed question; it cannot request documents or send anything. */

const RATE = 24000  // mono 16-bit WAV at 24 kHz: what the speech-to-text service expects

let status: Promise<boolean> | null = null
/** Is voice switched on for this server? Asked once per page load; off when no key is configured. */
export function useVoiceEnabled(): boolean {
  const [on, setOn] = useState(false)
  useEffect(() => {
    status ??= get<{ enabled: boolean }>('/api/voice/status').then(r => r.enabled).catch(() => false)
    let live = true
    status.then(v => { if (live) setOn(v) })
    return () => { live = false }
  }, [])
  return on
}

/** Whatever the browser recorded (webm, mp4…) as a mono 16-bit WAV. */
async function toWav(recording: Blob): Promise<Blob> {
  const ctx = new AudioContext()
  try {
    const decoded = await ctx.decodeAudioData(await recording.arrayBuffer())
    const offline = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * RATE)), RATE)
    const src = offline.createBufferSource()
    src.buffer = decoded; src.connect(offline.destination); src.start()
    const pcm = (await offline.startRendering()).getChannelData(0)
    const view = new DataView(new ArrayBuffer(44 + pcm.length * 2))
    const text = (at: number, s: string) => { for (let i = 0; i < s.length; i++) view.setUint8(at + i, s.charCodeAt(i)) }
    text(0, 'RIFF'); view.setUint32(4, 36 + pcm.length * 2, true); text(8, 'WAVE'); text(12, 'fmt ')
    view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true)
    view.setUint32(24, RATE, true); view.setUint32(28, RATE * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true)
    text(36, 'data'); view.setUint32(40, pcm.length * 2, true)
    for (let i = 0; i < pcm.length; i++) view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, pcm[i])) * 0x7fff, true)
    return new Blob([view], { type: 'audio/wav' })
  } finally { ctx.close() }
}

/** Hold-free microphone: click to start, click again to stop; the spoken question arrives as text. */
export function MicButton({ onText, onError, disabled }: { onText: (t: string) => void; onError: (e: string) => void; disabled?: boolean }) {
  const [state, setState] = useState<'idle' | 'recording' | 'working'>('idle')
  const rec = useRef<MediaRecorder | null>(null)
  useEffect(() => () => { rec.current?.stream.getTracks().forEach(t => t.stop()) }, [])

  async function start() {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const r = new MediaRecorder(stream)
      const chunks: Blob[] = []
      r.ondataavailable = e => chunks.push(e.data)
      r.onstop = async () => {
        stream.getTracks().forEach(t => t.stop())
        setState('working')
        try {
          const wav = await toWav(new Blob(chunks, { type: r.mimeType }))
          const out = await postBlob<{ text: string }>('/api/voice/transcribe', wav)
          if (out.text.trim()) onText(out.text.trim()); else onError('I did not catch that. Try again, a little closer to the microphone.')
        } catch (e) { onError(String(e)) } finally { setState('idle') }
      }
      rec.current = r; r.start(); setState('recording')
    } catch { onError('The microphone is not available. Allow it in the browser, or type the question.') }
  }
  const label = state === 'recording' ? 'Stop' : state === 'working' ? 'Listening…' : 'Speak'
  return <button type="button" className={`btn${state === 'recording' ? ' danger' : ''}`} disabled={disabled || state === 'working'}
    aria-pressed={state === 'recording'} title="Ask by voice (Gradium). Click, speak, click again."
    onClick={() => state === 'recording' ? rec.current?.stop() : start()}>{label}</button>
}

let playing: HTMLAudioElement | null = null
/** Reads an answer out loud. Entry and document numbers in [brackets] are left out: they are for clicking, not for listening. */
export function SpeakButton({ text, onError }: { text: string; onError: (e: string) => void }) {
  const [state, setState] = useState<'idle' | 'loading' | 'playing'>('idle')
  async function toggle() {
    if (state === 'playing') { playing?.pause(); setState('idle'); return }
    setState('loading')
    try {
      const spoken = text.replace(/\[[^[\]]{3,200}\]/g, '').replace(/\s+/g, ' ').trim()
      const url = URL.createObjectURL(await postForBlob('/api/voice/speak', { text: spoken }))
      playing?.pause()
      const audio = new Audio(url)
      playing = audio
      audio.onended = audio.onpause = () => { setState('idle'); URL.revokeObjectURL(url) }
      await audio.play(); setState('playing')
    } catch (e) { onError(String(e)); setState('idle') }
  }
  return <button type="button" className="docchip" disabled={state === 'loading'} onClick={toggle}>
    {state === 'playing' ? 'Stop reading' : state === 'loading' ? 'Preparing the voice…' : 'Read aloud'}</button>
}
