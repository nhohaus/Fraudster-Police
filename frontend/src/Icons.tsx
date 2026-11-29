/** Tick marks and the red flag from the dashboard redesign: documented, open, not found. */
export type Mark = 'y' | 'q' | 'n'
const WORD: Record<Mark, string> = { y: 'Documented', q: 'Open', n: 'Not found' }

export function TickIcon({ k }: { k: Mark }) {
  if (k === 'y') return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M3.5 13.2c1.6.9 3 2.4 4.4 4.6C10.6 11.6 14.6 7 20.5 4.2" /></svg>
  if (k === 'q') return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><circle cx="12" cy="12" r="8.5" /><path d="M9.8 9.6a2.3 2.3 0 1 1 3.2 2.1c-.6.3-1 .8-1 1.4v.5M12 16.6v.1" /></svg>
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true"><path d="M6 6.5c4 3.6 8 7.4 12 11M17.6 6c-3.8 3.9-7.6 8-11.4 12" /></svg>
}

export function Tick({ k, label }: { k: Mark; label?: string }) {
  return <span className={`tk ${k}`} role={label ? undefined : 'img'} aria-label={label ? undefined : WORD[k]}><TickIcon k={k} />{label && <span>{label}</span>}</span>
}

export function FlagIcon() {
  return <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M5 21V4h1.6l.4 1H19l-2.6 5 2.6 5H8v6z" /></svg>
}
