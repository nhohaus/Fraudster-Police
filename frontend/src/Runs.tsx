import { useEffect, useState } from 'react'
import { get, post } from './api'
import { sourceLabel } from './format'
import { type Run, weightChanges } from './runStore'

type Req = { transaction_id: string; at: string; fresh: number; documents: number; source: string; memo: string }

export default function Runs({ runs, current, onSwitch, onChanged }: {
  runs: Run[]; current: string; onSwitch: (id: string) => void; onChanged: () => void
}) {
  const [name, setName] = useState('')
  const [notes, setNotes] = useState('')
  const [owner, setOwner] = useState('')
  const [budget, setBudget] = useState('')
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState<string | null>(null)
  const [reqs, setReqs] = useState<Req[]>([])
  const [err, setErr] = useState('')

  useEffect(() => {
    if (!open) return
    setReqs([])
    get<Req[]>(`/api/runs/${open}/requests`).then(setReqs).catch(e => setErr(String(e)))
  }, [open])

  async function create(e: React.FormEvent) {
    e.preventDefault()
    if (!name.trim()) return
    setBusy(true)
    try {
      const r = await post<Run>('/api/runs', { name, notes, owner, unit_budget: Number(budget) || 0 })
      setName(''); setNotes(''); setBudget('')
      onChanged(); onSwitch(r.run_id)
    } catch (e) { setErr(String(e)) } finally { setBusy(false) }
  }

  async function archive(id: string) {
    if (!confirm('Archive this run? It disappears from the list; its history is kept.')) return
    await post(`/api/runs/${id}/archive`, {})
    if (id === current) onSwitch('baseline')
    onChanged()
  }

  const baseline = runs.find(r => r.run_id === 'baseline')

  return (
    <div className="ledger">
      <div className="summary">
        <b>Runs let you try a strategy from an empty start and compare it with others.</b> A new run sees no documents.
        Every entry it asks for counts as <b>1 run unit</b>, even if the team already has those documents. That makes
        runs comparable. Real units (the organisers' counter) are only spent the first time anyone asks for an entry,
        and that counter can never be reset.
      </div>

      <form className="card runform" onSubmit={create}>
        <div className="card-head"><h2>Start a new run</h2><p>you switch to it straight away</p></div>
        <div className="formgrid">
          <label>Name<input className="search" value={name} onChange={e => setName(e.target.value)} placeholder="e.g. Top 10 leads, 1 entry each" required /></label>
          <label>Your name<input className="search" value={owner} onChange={e => setOwner(e.target.value)} placeholder="optional" /></label>
          <label>Unit budget<input className="search" value={budget} onChange={e => setBudget(e.target.value.replace(/\D/g, ''))} placeholder="optional, e.g. 60" inputMode="numeric" /></label>
          <label className="wide">What are you trying?<input className="search" value={notes} onChange={e => setNotes(e.target.value)} placeholder="e.g. only request invoice side, skip payments" /></label>
        </div>
        <div style={{ padding: '0 16px 16px' }}><button className="btn primary" disabled={busy || !name.trim()}>{busy ? 'Creating…' : 'Start empty run'}</button></div>
      </form>

      {err && <div className="notice">{err}</div>}

      <div className="card">
        <div className="card-head"><h2>Compare runs</h2><p>fewer run units for the same people found is better</p></div>
        <table className="lines runtable">
          <thead>
            <tr><th>Run</th><th className="num">Run units</th><th className="num">Real units</th><th className="num">Documents</th><th className="num">Found</th><th className="num">Wrong</th><th className="num">Units / found</th><th /></tr>
          </thead>
          <tbody>
            {runs.map(r => {
              const changes = r.run_id === 'baseline' ? [] : weightChanges(r, baseline)
              return [
                <tr key={r.run_id} className={r.run_id === current ? 'current' : ''}>
                  <td>
                    <button className="linkish" onClick={() => setOpen(open === r.run_id ? null : r.run_id)}>{open === r.run_id ? '▾' : '▸'} <b>{r.name}</b></button>
                    {r.run_id === current && <span className="tag ok">current</span>}
                    <div className="muted" style={{ fontSize: 12 }}>
                      {[r.owner, String(r.created_at).slice(0, 16), r.code_version && `code ${r.code_version.slice(0, 7)}`].filter(Boolean).join(' · ')}
                    </div>
                    {r.notes && <div style={{ fontSize: 12 }}>{r.notes}</div>}
                    {changes.length > 0 && <div className="muted" style={{ fontSize: 12 }}>Weights changed: {changes.join(', ')}</div>}
                  </td>
                  <td className="num"><b>{r.run_units}</b>{r.unit_budget ? <span className="muted"> / {r.unit_budget}</span> : null}</td>
                  <td className="num">{r.fresh_units}</td>
                  <td className="num">{r.documents}</td>
                  <td className="num">{r.correct || '–'}</td>
                  <td className="num">{r.wrong || '–'}</td>
                  <td className="num">{r.correct ? (r.run_units / r.correct).toFixed(1) : '–'}</td>
                  <td className="num" style={{ whiteSpace: 'nowrap' }}>
                    {r.run_id !== current && <button className="btn" onClick={() => onSwitch(r.run_id)}>Switch to</button>}{' '}
                    {r.run_id !== 'baseline' && <button className="btn" onClick={() => archive(r.run_id)}>Archive</button>}
                  </td>
                </tr>,
                open === r.run_id && (
                  <tr key={`${r.run_id}-reqs`}>
                    <td colSpan={8}>
                      {reqs.length === 0 ? <span className="muted">No entries requested in this run yet.</span> : (
                        <div className="rowlist">
                          {reqs.map(q => (
                            <div key={q.transaction_id} className="row" style={{ cursor: 'default' }}>
                              <span><div className="id">{q.transaction_id}</div><div className="meta">{String(q.at).slice(0, 16)}</div></span>
                              <span>{q.memo}<div className="meta">{sourceLabel(q.source)} · {q.documents} documents · {q.fresh ? 'real unit spent' : 'from shared cache'}</div></span>
                              <span />
                            </div>
                          ))}
                        </div>
                      )}
                    </td>
                  </tr>
                ),
              ]
            })}
          </tbody>
        </table>
        <p className="hint" style={{ padding: '8px 16px 14px' }}>"Found" and "Wrong" fill in once accusations are sent from a run (coming next).</p>
      </div>
    </div>
  )
}
