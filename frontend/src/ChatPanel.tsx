import { useEffect, useRef, useState } from 'react'
import { get, post } from './api'
import { requestsChanged } from './DocRequests'
import EntryDrawer from './EntryPanel'
import { isRecord } from './caseInsights'
import { openDocuments, openRecordFile } from './DocumentViewer'
import { MicButton, SpeakButton, useVoiceEnabled } from './VoiceButtons'

type Meta = { citations?: string[]; unverified?: string[]; requests?: string[]; open_draft?: boolean; tools?: string[] }
type Msg = { role: 'auditor' | 'assistant'; author?: string; text: string; meta: Meta; at?: string }

const NAME_KEY = 'fp.name'
const loadName = () => { try { return localStorage.getItem(NAME_KEY) ?? '' } catch { return '' } }
const saveName = (n: string) => { try { localStorage.setItem(NAME_KEY, n) } catch { /* private window */ } }

/** "Ask about this case": a shared thread per case or person. Answers cite entries, documents and records, which open on click.
 *  It never spends units by itself: a document that would settle a question is offered as a button. */
export default function ChatPanel({ runId, caseId = '', personId = '', subject, onClose, onSpent, onEntry, onDoc, onDraft, suggestions = [] }: {
  runId: string; caseId?: string; personId?: string; subject: string; onClose: () => void; onSpent: () => void
  onEntry?: (id: string) => void; onDoc?: (id: string) => void; onDraft?: () => void; suggestions?: string[]
}) {
  const [msgs, setMsgs] = useState<Msg[] | null>(null)
  const [q, setQ] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [name, setName] = useState(loadName)
  const [entry, setEntry] = useState<string | null>(null)
  const [requested, setRequested] = useState<Record<string, 'busy' | 'done' | string>>({})
  const end = useRef<HTMLDivElement>(null)
  const voice = useVoiceEnabled()
  const qs = new URLSearchParams({ ...(caseId ? { case_id: caseId } : { person_id: personId }) })

  const load = () => get<{ messages: Msg[] }>(`/api/runs/${runId}/chat?${qs}`).then(r => setMsgs(r.messages)).catch(e => { setMsgs([]); setErr(String(e)) })
  useEffect(() => { load() }, [runId, caseId, personId])  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { end.current?.scrollIntoView({ block: 'end' }) }, [msgs, busy])

  async function ask(text = q) {
    if (text.trim().length < 3 || busy) return
    setBusy(true); setErr(''); setQ('')
    setMsgs(m => [...(m ?? []), { role: 'auditor', author: name, text, meta: {} }])
    try {
      await post(`/api/runs/${runId}/chat`, { case_id: caseId, person_id: caseId ? '' : personId, question: text, by: name })
      await load()  // teammates' messages too
    } catch (e) { setErr(String(e)); setQ(text) } finally { setBusy(false) }
  }
  async function request(tx: string) {
    setRequested(r => ({ ...r, [tx]: 'busy' }))
    try {
      await post('/api/pbc', { transaction_ids: [tx], confirm_spend: true, run_id: runId })
      setRequested(r => ({ ...r, [tx]: 'done' })); onSpent(); requestsChanged()
    } catch (e) { setRequested(r => ({ ...r, [tx]: String(e) })) }
  }
  const docsOf = (id: string) => {
    const m = (msgs ?? []).find(x => x.meta.citations?.includes(id))
    return (m?.meta.citations ?? [id]).filter(x => x.startsWith('doc-')).map(x => ({ document_id: x }))
  }
  const openId = (id: string) => {
    if (isRecord(id)) openRecordFile(id)
    else if (id.startsWith('doc-')) onDoc ? onDoc(id) : openDocuments(docsOf(id), Math.max(docsOf(id).findIndex(x => x.document_id === id), 0))
    else onEntry ? onEntry(id) : setEntry(id)
  }

  return (
    <>
      <div className="scrim chat-scrim" onClick={onClose} />
      <aside className="drawer chat" role="dialog" aria-label={`Ask about ${subject}`}>
        <div className="drawer-head"><h3 style={{ fontFamily: 'inherit' }}>Ask about {subject}</h3><button className="x" onClick={onClose} aria-label="Close">×</button></div>
        <div className="drawer-body chat-body">
          <p className="tl-small muted">Answers use only what we hold: the case, documents received in this run, company records and the ledger. Looking things up is free; nothing is requested or sent without your click. Your team sees this thread.</p>
          {msgs === null && <p className="muted">Loading the thread…</p>}
          {msgs?.length === 0 && suggestions.length > 0 && <div className="chat-sugg">{suggestions.map(s => <button key={s} className="docchip" onClick={() => ask(s)}>{s}</button>)}</div>}
          {msgs?.map((m, i) => (
            <div key={i} className={`chat-msg ${m.role}`}>
              <div className="tl-small muted">{m.role === 'assistant' ? 'Assistant' : m.author || 'Auditor'}{m.at ? ` · ${m.at.slice(5, 16)}` : ''}</div>
              <div className="chat-text">{m.role === 'assistant' ? <Cited text={m.text} ok={new Set(m.meta.citations ?? [])} open={openId} /> : m.text}</div>
              {voice && m.role === 'assistant' && <div className="tl-buttons"><SpeakButton text={m.text} onError={setErr} /></div>}
              {!!m.meta.unverified?.length && <p className="tl-small muted">Not checked against our data, ignore: {m.meta.unverified.join(', ')}</p>}
              {(!!m.meta.requests?.length || m.meta.open_draft) && <div className="tl-buttons">
                {m.meta.requests?.map(tx => <button key={tx} className="btn" disabled={requested[tx] === 'busy' || requested[tx] === 'done'} onClick={() => request(tx)}>
                  {requested[tx] === 'done' ? `Requested ${tx} ✓` : requested[tx] === 'busy' ? 'Requesting…' : `Request ${tx} (1 unit)`}</button>)}
                {m.meta.open_draft && onDraft && <button className="btn" onClick={onDraft}>Open accusation draft</button>}
              </div>}
              {Object.entries(requested).filter(([tx, v]) => m.meta.requests?.includes(tx) && v !== 'busy' && v !== 'done').map(([tx, v]) => <p key={tx} className="tl-small flagtext">{tx}: {v}</p>)}
            </div>
          ))}
          {busy && <div className="chat-msg assistant"><div className="muted tl-small">Looking it up in the case, documents and ledger… (up to a minute)</div></div>}
          {err && <div className="notice">{err}</div>}
          <div ref={end} />
        </div>
        <form className="chat-ask" onSubmit={e => { e.preventDefault(); ask() }}>
          <input className="search chat-name" value={name} onChange={e => { setName(e.target.value); saveName(e.target.value) }} placeholder="Your name" aria-label="Your name" />
          <textarea rows={2} value={q} onChange={e => setQ(e.target.value)} placeholder="e.g. Is this normal for their job? What would clear them?"
            onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask() } }} />
          <div className="chat-send">
            {voice && <MicButton disabled={busy} onError={setErr} onText={t => { setErr(''); setQ(t) }} />}
            <button className="btn primary" disabled={busy || q.trim().length < 3}>Ask</button>
          </div>
        </form>
      </aside>
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={onSpent} />}
    </>
  )
}

/** The answer with its [id] citations turned into buttons (only ids checked against our data are clickable). */
function Cited({ text, ok, open }: { text: string; ok: Set<string>; open: (id: string) => void }) {
  const parts = text.split(/(\[[^[\]]{3,200}\])/g)
  return <>{parts.map((p, i) => {
    if (!(p.startsWith('[') && p.endsWith(']'))) return <span key={i}>{p}</span>
    const ids = p.slice(1, -1).split(/[,;]\s*/)
    return <span key={i} className="cites">{ids.map(id => ok.has(id.trim())
      ? <button key={id} className="cite" onClick={() => open(id.trim())} title="Open">{id.trim()}</button>
      : <span key={id} className="muted">[{id.trim()}]</span>)}</span>
  })}</>
}
