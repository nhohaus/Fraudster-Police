import { useEffect, useState } from 'react'
import { get, post } from './api'
import { requestsChanged } from './DocRequests'
import { openDocuments } from './DocumentViewer'
import { money, sourceLabel } from './format'

type Line = Record<string, string | number>
type PbcDoc = { document_id: string; filename: string; content_type: string }
export type PbcResult = { transaction_id: string; status: string; documents: PbcDoc[]; from_cache: boolean }

/** Slide-over with one ledger entry: key facts, its lines and its documents.
 *  Documents already received are free to view; requesting new ones costs 1 metered unit. */
type Preview = { needs_confirmation: boolean; results?: PbcResult[]; real_units?: number }

export default function EntryDrawer({ entry, runId, onClose, onSpent }: { entry: string; runId: string; onClose: () => void; onSpent: () => void }) {
  const [lines, setLines] = useState<Line[]>([])
  const [docs, setDocs] = useState<PbcResult | null>(null)
  const [checked, setChecked] = useState(false)
  const [cached, setCached] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    setLines([]); setDocs(null); setChecked(false); setCached(false); setErr('')
    get<Line[]>(`/api/ledger/entry/${entry}`).then(setLines).catch(e => setErr(String(e)))
    post<Preview>('/api/pbc', { transaction_ids: [entry], run_id: runId })
      .then(r => {
        if (!r.needs_confirmation && r.results) setDocs(r.results[0])
        else setCached(r.real_units === 0)
      })
      .catch(() => {})
      .finally(() => setChecked(true))
  }, [entry, runId])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  async function requestDocs() {
    const msg = cached
      ? `Add ${entry} to this run?\n\nThe team already has these documents, so no real unit is spent. It counts as 1 run unit.`
      : `Request the documents behind ${entry}?\n\nThis costs 1 real unit for the team and 1 run unit.`
    if (!confirm(msg)) return
    setBusy(true)
    try {
      const r = await post<{ results: PbcResult[] }>('/api/pbc', { transaction_ids: [entry], confirm_spend: true, run_id: runId })
      setDocs(r.results[0]); onSpent(); requestsChanged()
    } catch (e) { setErr(String(e)) } finally { setBusy(false) }
  }

  const first = lines[0]
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label={`Ledger entry ${entry}`}>
        <div className="drawer-head">
          <h3>{entry}</h3>
          {first && <span className="tag">{sourceLabel(String(first.source))}</span>}
          <button className="x" onClick={onClose} aria-label="Close">×</button>
        </div>
        <div className="drawer-body">
          {err && <div className="notice">{err}</div>}
          {first && (
            <>
              <div className="summary">{String(first.memo)}</div>
              <div className="facts">
                <div className="fact"><span>Date</span><b>{String(first.posting_date)}</b></div>
                <div className="fact"><span>Amount</span><b>{money(lines.reduce((s, l) => s + Number(l.debit || 0), 0))}</b></div>
                <div className="fact"><span>Document</span><b>{String(first.document_number)}</b></div>
                <div className="fact"><span>Keyed by</span><b>{String(first.preparer || '—')}</b></div>
                <div className="fact"><span>Approved by</span><b>{String(first.approver || '—')}</b></div>
                <div className="fact"><span>Status</span><b>{String(first.status)}</b></div>
              </div>
            </>
          )}

          <div>
            <h4>Documents</h4>
            {!checked ? <p className="muted">Checking…</p> : docs ? (
              docs.documents.length ? (
                <div className="docs">
                  {docs.documents.map((d, k) => (
                    <button key={d.document_id} className="doc" onClick={() => openDocuments(docs.documents.map(x => ({ ...x, transaction_id: entry })), k)}>
                      <span className="ext">{d.filename.split('.').pop()}</span>
                      <span>{d.filename}</span>
                      <span className="muted" style={{ marginLeft: 'auto', fontSize: 12 }}>{d.document_id}</span>
                    </button>
                  ))}
                </div>
              ) : <p className="muted">No documents held for this entry ({docs.status}).</p>
            ) : (
              <div className="costbox">
                {cached
                  ? <span>Not in this run yet. The team already has these documents: adding them is free, but counts as 1 run unit.</span>
                  : <span>Not requested yet. The company hands over the paperwork behind this entry on request.</span>}
                <button className="btn primary" disabled={busy} onClick={requestDocs}>{busy ? 'Requesting…' : cached ? 'Add to run · 0 real units' : 'Request · 1 unit'}</button>
              </div>
            )}
          </div>

          <div>
            <h4>Ledger lines</h4>
            <table className="lines">
              <thead><tr><th>Account</th><th className="num">Debit</th><th className="num">Credit</th></tr></thead>
              <tbody>
                {lines.map(l => (
                  <tr key={String(l.line_id)}>
                    <td>{String(l.account).replace(/^Source account /, '')}</td>
                    <td className="num">{Number(l.debit) ? money(l.debit) : ''}</td>
                    <td className="num">{Number(l.credit) ? money(l.credit) : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </aside>
    </>
  )
}
