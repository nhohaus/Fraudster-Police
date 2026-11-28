import { useEffect, useState } from 'react'
import { get, post } from './api'

type Line = Record<string, string | number>
type PbcDoc = { document_id: string; filename: string; content_type: string }
export type PbcResult = { transaction_id: string; status: string; documents: PbcDoc[]; from_cache: boolean }

/** Ledger lines of one entry + its documents. Cached documents are free; requesting new ones costs 1 unit. */
export default function EntryPanel({ entry, onSpent }: { entry: string; onSpent: () => void }) {
  const [lines, setLines] = useState<Line[]>([])
  const [docs, setDocs] = useState<PbcResult | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setLines([]); setDocs(null)
    get<Line[]>(`/api/ledger/entry/${entry}`).then(setLines).catch(() => setLines([]))
    post<{ needs_confirmation: boolean; results?: PbcResult[] }>('/api/pbc', { transaction_ids: [entry] })
      .then(r => { if (!r.needs_confirmation && r.results) setDocs(r.results[0]) })
      .catch(() => {})
  }, [entry])

  async function requestDocs() {
    if (!confirm(`Request documents for ${entry}? This costs 1 metered unit.`)) return
    setBusy(true)
    try {
      const r = await post<{ results: PbcResult[] }>('/api/pbc', { transaction_ids: [entry], confirm_spend: true })
      setDocs(r.results[0]); onSpent()
    } finally { setBusy(false) }
  }

  return (
    <div className="entry">
      <h3>{entry}</h3>
      <table>
        <thead><tr><th>Account</th><th className="num">Debit</th><th className="num">Credit</th><th>Preparer</th><th>Approver</th></tr></thead>
        <tbody>
          {lines.map(l => (
            <tr key={String(l.line_id)}>
              <td>{l.account}<div className="muted">{l.posting_date} · {l.memo}</div></td>
              <td className="num">{l.debit}</td><td className="num">{l.credit}</td>
              <td>{l.preparer}</td><td>{l.approver}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h4>Documents</h4>
      {docs ? (
        <ul>
          {docs.documents.map(d => (
            <li key={d.document_id}><a href={`/api/documents/${d.document_id}`} target="_blank">{d.filename}</a> <span className="muted">{d.document_id}</span></li>
          ))}
          {docs.documents.length === 0 && <li className="muted">{docs.status}</li>}
        </ul>
      ) : <button disabled={busy} onClick={requestDocs}>{busy ? 'Requesting…' : 'Request documents (1 unit)'}</button>}
    </div>
  )
}
