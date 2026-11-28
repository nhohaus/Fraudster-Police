import { useEffect, useMemo, useState } from 'react'
import { get } from './api'
import EntryPanel from './EntryPanel'

type Kind = 'person' | 'counterparty'
type Lead = { id: string; name: string; title?: string; kind?: string; score: number; raw_score?: number; is_processor?: boolean; rules: string[]; flagged_entries: number }
type Rule = { rule: string; title: string; weight: number; acfe_branch: string; innocent: string; hits: number }
type Signal = { entry_number: string; rule: string; title: string; weight: number; innocent: string; detail: string; role: string; entry_score: number | null; date: string; source: string; amount: number; memo: string; harmless_hint: string }
type Pick = { pick: number; entry_number: string; entry_score: number; rules: string[]; source: string; harmless_hint: string }
type Around = { person_id: string; name: string; title: string; is_processor: boolean; roles: string[]; shared_entries: number }
type Case = { lead: Record<string, unknown>; signals: Signal[]; picks: Pick[]; around: Around[] }

export default function Leads({ onSpent }: { onSpent: () => void }) {
  const [kind, setKind] = useState<Kind>('person')
  const [leads, setLeads] = useState<Lead[]>([])
  const [rules, setRules] = useState<Record<string, Rule>>({})
  const [sel, setSel] = useState<Lead | null>(null)
  const [kase, setKase] = useState<Case | null>(null)
  const [entry, setEntry] = useState<string | null>(null)
  const [err, setErr] = useState('')

  useEffect(() => {
    get<Rule[]>('/api/rules').then(rs => setRules(Object.fromEntries(rs.map(r => [r.rule, r])))).catch(e => setErr(String(e)))
  }, [])
  useEffect(() => {
    setSel(null); setKase(null); setEntry(null)
    get<Lead[]>(`/api/leads?kind=${kind}&limit=60`).then(setLeads).catch(e => setErr(String(e)))
  }, [kind])

  async function openLead(l: Lead) {
    setSel(l); setKase(null); setEntry(null)
    const path = kind === 'person' ? `/api/case/person/${l.id}` : `/api/case/counterparty/${encodeURIComponent(l.id)}`
    setKase(await get<Case>(path))
  }

  // Group signals by rule, strongest rule first.
  const byRule = useMemo(() => {
    const m = new Map<string, Signal[]>()
    for (const s of kase?.signals ?? []) m.set(s.rule, [...(m.get(s.rule) ?? []), s])
    return [...m.entries()].sort((a, b) => b[1][0].weight - a[1][0].weight)
  }, [kase])

  return (
    <main>
      <section>
        <div className="tabs">
          <button className={kind === 'person' ? 'on' : ''} onClick={() => setKind('person')}>People</button>
          <button className={kind === 'counterparty' ? 'on' : ''} onClick={() => setKind('counterparty')}>Counterparties</button>
        </div>
        <p className="muted">Ranked by signals from the free ledger and records. A score says where to look first, never who is guilty.</p>
        {err && <p className="muted">{err}</p>}
        <table>
          <tbody>
            {leads.map(l => (
              <tr key={l.id} className={`click ${sel?.id === l.id ? 'sel' : ''}`} onClick={() => openLead(l)}>
                <td>
                  {l.name}
                  <div className="muted">{l.title ?? l.kind} · {l.flagged_entries} flagged entries</div>
                  <div>{l.rules.map(r => <span key={r} className={`chip w${Math.min(35, rules[r]?.weight ?? 0)}`} title={rules[r]?.title}>{r}</span>)}</div>
                  {Boolean(l.is_processor) && <div className="warn">Processor role: score halved (keys entries as their job)</div>}
                </td>
                <td className="num score">{l.score}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section>
        {!sel ? <p className="muted">Pick a lead to open its case.</p> : !kase ? <p className="muted">Loading case…</p> : (
          <>
            <h2>{sel.name} <span className="muted">{sel.title ?? sel.kind}</span></h2>
            <p>Score <b>{sel.score}</b>{sel.raw_score !== undefined && sel.raw_score !== sel.score && <> (raw {sel.raw_score})</>} · {kase.signals.length} signals</p>

            <h4>Suggested document requests</h4>
            {kase.picks.length === 0 ? <p className="muted">No entry-level picks.</p> : (
              <table>
                <tbody>
                  {kase.picks.map(p => (
                    <tr key={p.entry_number} className={`click ${entry === p.entry_number ? 'sel' : ''}`} onClick={() => setEntry(p.entry_number)}>
                      <td>#{p.pick}</td>
                      <td>{p.entry_number}<div className="muted">{p.source}{p.harmless_hint && ` · look-alike: ${p.harmless_hint}`}</div></td>
                      <td>{p.rules.map(r => <span key={r} className="chip" title={rules[r]?.title}>{r}</span>)}</td>
                      <td className="num">{p.entry_score}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            {entry && <EntryPanel entry={entry} onSpent={onSpent} />}

            <h4>Why it was flagged</h4>
            {byRule.map(([rule, sigs]) => (
              <details key={rule} open={sigs[0].weight >= 25}>
                <summary>
                  <span className="chip">{rule}</span> {sigs[0].title} <span className="muted">· weight {sigs[0].weight} · {sigs.length} hit{sigs.length > 1 ? 's' : ''} · innocent if: {sigs[0].innocent}</span>
                </summary>
                <table>
                  <tbody>
                    {sigs.slice(0, 25).map((s, i) => (
                      <tr key={i} className={s.entry_number ? 'click' : ''} onClick={() => s.entry_number && setEntry(s.entry_number)}>
                        <td>{s.entry_number || '—'}<div className="muted">{s.date} {s.source}{s.role && ` · as ${s.role}`}</div></td>
                        <td>{s.detail}{s.harmless_hint && <div className="warn">look-alike: {s.harmless_hint}</div>}</td>
                        <td className="num">{s.entry_score ?? ''}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {sigs.length > 25 && <p className="muted">+{sigs.length - 25} more</p>}
              </details>
            ))}

            <h4>People around the case</h4>
            <table>
              <tbody>
                {kase.around.map(a => (
                  <tr key={a.person_id}>
                    <td>{a.name}<div className="muted">{a.title} · {a.roles.join(', ')}</div></td>
                    <td>{Boolean(a.is_processor) && <span className="warn">likely bystander: processing role</span>}</td>
                    <td className="num">{a.shared_entries} shared</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </section>
    </main>
  )
}
