import { useEffect, useState } from 'react'
import { get, post } from './api'

type Hit = { entry_number: string; date: string; src: string; doc: string; memo_text: string; amount: string; prep: string; appr: string }
type Line = Record<string, string | number>
type Usage = { remote: { metered_units: number }; local_units: number; budget: number }
type PbcDoc = { document_id: string; filename: string; content_type: string }
type PbcResult = { transaction_id: string; status: string; documents: PbcDoc[]; from_cache: boolean }

export default function App() {
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<Hit[]>([])
  const [entry, setEntry] = useState<string | null>(null)
  const [lines, setLines] = useState<Line[]>([])
  const [docs, setDocs] = useState<PbcResult | null>(null)
  const [usage, setUsage] = useState<Usage | null>(null)
  const [err, setErr] = useState('')

  const refreshUsage = () => get<Usage>('/api/usage').then(setUsage).catch(() => {})
  useEffect(() => { refreshUsage() }, [])

  useEffect(() => {
    const url = q.length < 2 ? '/api/ledger/latest' : `/api/ledger/search?q=${encodeURIComponent(q)}`
    const t = setTimeout(() => get<Hit[]>(url).then(h => { setHits(h); setErr('') }).catch(e => setErr(String(e))), q ? 250 : 0)
    return () => clearTimeout(t)
  }, [q])

  async function open(e: string) {
    setEntry(e); setDocs(null)
    setLines(await get<Line[]>(`/api/ledger/entry/${e}`))
    // Cached documents are free: ask without confirming spend.
    const r = await post<{ needs_confirmation: boolean; results?: PbcResult[] }>('/api/pbc', { transaction_ids: [e] })
    if (!r.needs_confirmation && r.results) setDocs(r.results[0])
  }

  async function requestDocs() {
    if (!entry || !confirm(`Request documents for ${entry}? This costs 1 metered unit.`)) return
    const r = await post<{ results: PbcResult[] }>('/api/pbc', { transaction_ids: [entry], confirm_spend: true })
    setDocs(r.results[0]); refreshUsage()
  }

  return (
    <>
      <header>
        <h1>Fraudster Police</h1>
        <span className="muted">Audit Clue investigation</span>
        <span className="badge">
          {usage ? `metered units: ${usage.remote.metered_units} · ours: ${usage.local_units}/${usage.budget}` : 'usage …'}
        </span>
      </header>
      <main>
        <section>
          <input placeholder="Search memo, document no., person, entry…" value={q} onChange={e => setQ(e.target.value)} />
          <p className="muted">{q.length < 2 ? `Latest ${hits.length} entries. Type 2+ characters to search.` : `${hits.length} matches`}</p>
          {err && <p className="muted">{err}</p>}
          <table>
            <tbody>
              {hits.map(h => (
                <tr key={h.entry_number} className="click" onClick={() => open(h.entry_number)}>
                  <td>{h.entry_number}<div className="muted">{h.date} · {h.src}</div></td>
                  <td>{h.memo_text}<div className="muted">{h.prep} → {h.appr}</div></td>
                  <td className="num">{Number(h.amount).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
        <section>
          {!entry ? <p className="muted">Pick a ledger entry.</p> : (
            <>
              <h3>{entry}</h3>
              <table>
                <thead><tr><th>Account</th><th className="num">Debit</th><th className="num">Credit</th><th>Preparer</th><th>Approver</th></tr></thead>
                <tbody>
                  {lines.map(l => (
                    <tr key={String(l.line_id)}>
                      <td>{l.account}<div className="muted">{l.memo}</div></td>
                      <td className="num">{l.debit}</td><td className="num">{l.credit}</td>
                      <td>{l.preparer}</td><td>{l.approver}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <h4>Documents</h4>
              {docs ? (
                <ul>{docs.documents.map(d => (
                  <li key={d.document_id}><a href={`/api/documents/${d.document_id}`} target="_blank">{d.filename}</a> <span className="muted">{d.document_id}</span></li>
                ))}{docs.documents.length === 0 && <li className="muted">{docs.status}</li>}</ul>
              ) : <button onClick={requestDocs}>Request documents (1 unit)</button>}
            </>
          )}
        </section>
      </main>
    </>
  )
}
