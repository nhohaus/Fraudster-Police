import { useEffect, useState } from 'react'
import { get } from './api'
import EntryDrawer from './EntryPanel'
import { money, sourceLabel } from './format'

type Hit = { entry_number: string; date: string; src: string; doc: string; memo_text: string; amount: string; prep: string; appr: string }

export default function Ledger({ runId, onSpent }: { runId: string; onSpent: () => void }) {
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<Hit[]>([])
  const [entry, setEntry] = useState<string | null>(null)
  const [err, setErr] = useState('')

  useEffect(() => {
    const url = q.length < 2 ? '/api/ledger/latest' : `/api/ledger/search?q=${encodeURIComponent(q)}`
    const t = setTimeout(() => get<Hit[]>(url).then(h => { setHits(h); setErr('') }).catch(e => setErr(String(e))), q ? 250 : 0)
    return () => clearTimeout(t)
  }, [q])

  return (
    <div className="ledger">
      <input className="search" placeholder="Search the ledger: memo, supplier, document number, person or entry…" value={q} onChange={e => setQ(e.target.value)} autoFocus />
      <p className="hint">{q.length < 2 ? `Latest ${hits.length} entries.` : `${hits.length} matches.`} Click an entry for its lines and documents.</p>
      {err && <div className="notice">{err}</div>}
      <table>
        <tbody>
          {hits.map(h => (
            <tr key={h.entry_number} onClick={() => setEntry(h.entry_number)}>
              <td style={{ width: 160 }}><div style={{ fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 12 }}>{h.entry_number}</div><div className="muted">{h.date}</div></td>
              <td><div>{h.memo_text}</div><div className="muted">{sourceLabel(h.src)} · keyed by {h.prep || '—'}{h.appr && ` · approved by ${h.appr}`}</div></td>
              <td className="num">{money(h.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={onSpent} />}
    </div>
  )
}
