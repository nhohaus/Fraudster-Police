import { useEffect, useState } from 'react'
import { get } from './api'
import EntryPanel from './EntryPanel'

type Hit = { entry_number: string; date: string; src: string; doc: string; memo_text: string; amount: string; prep: string; appr: string }

export default function Ledger({ onSpent }: { onSpent: () => void }) {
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
    <main>
      <section>
        <input placeholder="Search memo, document no., person, entry…" value={q} onChange={e => setQ(e.target.value)} />
        <p className="muted">{q.length < 2 ? `Latest ${hits.length} entries. Type 2+ characters to search.` : `${hits.length} matches`}</p>
        {err && <p className="muted">{err}</p>}
        <table>
          <tbody>
            {hits.map(h => (
              <tr key={h.entry_number} className={`click ${entry === h.entry_number ? 'sel' : ''}`} onClick={() => setEntry(h.entry_number)}>
                <td>{h.entry_number}<div className="muted">{h.date} · {h.src}</div></td>
                <td>{h.memo_text}<div className="muted">{h.prep} → {h.appr}</div></td>
                <td className="num">{Number(h.amount).toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section>{entry ? <EntryPanel entry={entry} onSpent={onSpent} /> : <p className="muted">Pick a ledger entry.</p>}</section>
    </main>
  )
}
