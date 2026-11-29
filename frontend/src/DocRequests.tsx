import { useCallback, useEffect, useMemo, useState } from 'react'
import { get, post } from './api'
import EntryDrawer from './EntryPanel'

export type DocRequest = {
  request_id: string; lead_type: string; lead_id: string; lead_name: string; person_id: string; person_name: string; entry: string
  reason: string; asked_by: 'ai' | 'judge' | 'chat' | string; status: 'waiting' | 'approved' | 'rejected' | 'done' | 'superseded' | string
  cost: number; verdict: string; note: string; at: string
}
type Listing = { waiting: number; requests: DocRequest[] }

export const verdictWords: Record<string, string> = {
  suggested: 'suggested accusation', review: 'needs your judgement', unfinished: 'needs more documents', dismissed: 'dismissed',
}
const askedBy: Record<string, string> = { ai: 'the AI investigator', judge: 'the judge (trial)', chat: 'the chat' }
const caseKey = (r: DocRequest) => `${r.lead_type}:${r.lead_id}`

/** Tell every list to reload: the chat or the entry drawer requested something (a queued request may now be done). */
export const requestsChanged = () => window.dispatchEvent(new Event('fp:requests-changed'))

/** The run's document requests, re-read when something requests documents and every few seconds while a case is re-checked. */
export function useDocRequests(runId: string) {
  const mock = new URLSearchParams(location.search).has('mockrequests')
  const [data, setData] = useState<Listing | null>(null)
  const load = useCallback(() => mock ? Promise.resolve(setData(d => d ?? mockListing())) :
    get<Listing>(`/api/runs/${runId}/doc-requests`).then(setData).catch(() => setData({ waiting: 0, requests: [] })), [runId, mock])
  useEffect(() => { load() }, [load])
  useEffect(() => { addEventListener('fp:requests-changed', load); return () => removeEventListener('fp:requests-changed', load) }, [load])
  const rechecking = data?.requests.some(r => r.status === 'approved')
  useEffect(() => { if (!rechecking || mock) return; const t = setInterval(load, 5000); return () => clearInterval(t) }, [rechecking, load, mock])
  const decide = async (ids: string[], approve: boolean, note = '') => {
    if (mock) {
      setData(d => d && { ...d, requests: d.requests.map(r => ids.includes(r.request_id) ? { ...r, status: approve ? 'approved' : 'rejected', note: approve ? 'requested; re-assessing the case' : `rejected by a person${note ? `: ${note}` : ''}` } : r) })
      return
    }
    const r = await post<Listing & { decided: unknown[] }>(`/api/runs/${runId}/doc-requests/decide`, { request_ids: ids, approve, note })
    setData({ waiting: r.waiting, requests: r.requests })
  }
  return { data, load, decide, setData }
}

/** Approve or reject the extra documents cases asked for. Nothing is requested without a person's click. */
export default function DocRequests({ runId, onOpenCase, onSpent, verdictNow = {}, only, compact = false, req }: {
  runId: string; onOpenCase?: (caseId: string) => void; onSpent: () => void
  verdictNow?: Record<string, string>; only?: (r: DocRequest) => boolean; compact?: boolean; req: ReturnType<typeof useDocRequests>
}) {
  const { data, decide } = req
  const [sel, setSel] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [rejecting, setRejecting] = useState<string | null>(null)
  const [why, setWhy] = useState('')
  const [entry, setEntry] = useState<string | null>(null)
  const [showHistory, setShowHistory] = useState(false)
  const rows = useMemo(() => (data?.requests ?? []).filter(r => !only || only(r)), [data, only])
  const waiting = rows.filter(r => r.status === 'waiting')
  const active = rows.filter(r => r.status === 'approved')
  const history = rows.filter(r => !['waiting', 'approved'].includes(r.status))

  async function approve(ids: string[]) {
    const chosen = waiting.filter(r => ids.includes(r.request_id))
    if (!chosen.length) return
    const units = chosen.reduce((n, r) => n + (r.cost ? 1 : 0), 0)
    const what = chosen.length === 1 ? `the documents of ${chosen[0].entry}` : `the documents of ${chosen.length} entries`
    if (!confirm(`Request ${what}?\n\nCost: ${units ? `${units} unit${units > 1 ? 's' : ''}` : 'free (the team already has them)'}${units && units < chosen.length ? `, ${chosen.length - units} free` : ''}.\nEach case is then re-checked with the new documents.`)) return
    setBusy(true); setErr('')
    try { await decide(chosen.map(r => r.request_id), true); setSel(new Set()); onSpent() } catch (e) { setErr(String(e)) } finally { setBusy(false) }
  }
  async function reject(id: string) {
    setBusy(true); setErr('')
    try { await decide([id], false, why); setRejecting(null); setWhy('') } catch (e) { setErr(String(e)) } finally { setBusy(false) }
  }
  const toggle = (id: string) => setSel(s => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })
  const free = waiting.filter(r => !r.cost)
  if (!data) return compact ? null : <p className="muted">Loading document requests…</p>
  if (compact && !waiting.length && !active.length) return null

  const row = (r: DocRequest) => {
    const now = verdictNow[caseKey(r)] || verdictNow[r.person_id]
    return (
      <li key={r.request_id} className={`dr-row ${r.status}`}>
        {r.status === 'waiting' && !compact && <input type="checkbox" checked={sel.has(r.request_id)} onChange={() => toggle(r.request_id)} aria-label={`Select ${r.entry}`} />}
        <div className="dr-main">
          <div className="dr-top">
            <button className="linkish mono" onClick={() => setEntry(r.entry)}>{r.entry}</button>
            <span className={`dr-cost ${r.cost ? '' : 'free'}`}>{r.cost ? '1 unit' : 'free'}</span>
            <span className="tl-small muted">asked by {askedBy[r.asked_by] ?? r.asked_by} · {String(r.at).slice(5, 16).replace('T', ' ')}</span>
          </div>
          <p className="dr-reason">{r.reason || 'No reason given.'}</p>
          {!compact && <p className="tl-small muted">
            {onOpenCase ? <button className="linkish" onClick={() => onOpenCase(caseKey(r))}>{r.person_name || r.lead_name}</button> : r.person_name || r.lead_name}
            {r.verdict && ` · ${verdictWords[r.verdict] ?? r.verdict} when asked`}{now && now !== r.verdict && <b> · now {verdictWords[now] ?? now}</b>}</p>}
          {r.status === 'approved' && <p className="tl-small"><span className="spinner sm" /> Requested. Re-checking the case with the new documents…</p>}
          {r.status === 'done' && <p className="tl-small oktext">Done{now ? `: the case is now “${verdictWords[now] ?? now}”` : ''}.{r.note && r.note !== 'requested; re-assessing the case' ? ` ${r.note}` : ''}</p>}
          {r.status === 'rejected' && <p className="tl-small muted">Rejected{r.note ? ` · ${r.note.replace(/^rejected by a person:?\s*/, '') || 'by a person'}` : ''}</p>}
          {r.status === 'superseded' && <p className="tl-small muted">No longer needed{r.note ? ` · ${r.note}` : ''}</p>}
          {rejecting === r.request_id && <div className="dr-reject">
            <input className="search" value={why} onChange={e => setWhy(e.target.value)} placeholder="Why not? (optional, shown in the history)" autoFocus maxLength={300} />
            <button className="btn" disabled={busy} onClick={() => reject(r.request_id)}>Reject</button>
            <button className="linkish tl-small" onClick={() => setRejecting(null)}>Cancel</button></div>}
        </div>
        {r.status === 'waiting' && rejecting !== r.request_id && <div className="dr-actions">
          <button className="btn primary" disabled={busy} onClick={() => approve([r.request_id])}>{r.cost ? 'Request · 1 unit' : 'Request · free'}</button>
          <button className="btn" disabled={busy} onClick={() => setRejecting(r.request_id)}>Reject</button>
        </div>}
      </li>
    )
  }

  return (
    <div className={`docreqs ${compact ? 'compact' : ''}`}>
      {!compact && waiting.length > 0 && (
        <div className="dr-bulk">
          <label className="confirm tl-small"><input type="checkbox" checked={sel.size === waiting.length} onChange={e => setSel(e.target.checked ? new Set(waiting.map(r => r.request_id)) : new Set())} /> Select all</label>
          <button className="btn" disabled={!sel.size || busy} onClick={() => approve([...sel])}>Approve selected ({sel.size}{sel.size ? ` · ${waiting.filter(r => sel.has(r.request_id) && r.cost).length} units` : ''})</button>
          <button className="btn" disabled={!free.length || busy} onClick={() => approve(free.map(r => r.request_id))}>Approve all free ({free.length})</button>
        </div>
      )}
      {err && <div className="notice">{err}</div>}
      {!waiting.length && !active.length && !compact && <p className="muted tl-small">Nothing is waiting for a decision.</p>}
      <ul className="dr-list">{waiting.map(row)}{active.map(row)}</ul>
      {!compact && history.length > 0 && <>
        <button className="linkish tl-small" onClick={() => setShowHistory(s => !s)} aria-expanded={showHistory}>{showHistory ? '▾' : '▸'} History: {history.length} decided or done</button>
        {showHistory && <ul className="dr-list history">{history.map(row)}</ul>}
      </>}
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={() => { onSpent(); requestsChanged() }} />}
    </div>
  )
}

function mockListing(): Listing {
  const at = new Date().toISOString()
  const base = { lead_type: 'person', lead_id: 'p-00197', lead_name: 'Kofi D. Mercombe', person_id: 'p-00197', person_name: 'Kofi D. Mercombe', note: '', at }
  return { waiting: 3, requests: [
    { ...base, request_id: 'm1', entry: 'GJ-2025-0011129', reason: 'Would show whether the third Cambar Agency wire was approved by someone else or by Kofi himself.', asked_by: 'judge', status: 'waiting', cost: 1, verdict: 'review' },
    { ...base, request_id: 'm2', entry: 'GJ-2025-0025444', reason: 'The supplier onboarding record: who set up Cambar Agency and when.', asked_by: 'ai', status: 'waiting', cost: 0, verdict: 'review' },
    { ...base, request_id: 'm3', lead_type: 'counterparty', lead_id: 'Cambar Agency', lead_name: 'Cambar Agency', entry: 'GJ-2025-0031287', reason: 'The bank statement line for the last payment, to see whose account received it.', asked_by: 'chat', status: 'waiting', cost: 1, verdict: 'unfinished' },
    { ...base, request_id: 'm4', entry: 'GJ-2025-0017409', reason: 'The wire instruction.', asked_by: 'ai', status: 'done', cost: 1, verdict: 'review', note: 'requested; re-assessing the case' },
    { ...base, request_id: 'm5', entry: 'GJ-2025-0001650', reason: 'Change history.', asked_by: 'ai', status: 'rejected', cost: 1, verdict: 'dismissed', note: 'rejected by a person: already explained by the delegation email' },
  ] }
}
