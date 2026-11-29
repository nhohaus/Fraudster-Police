import { useEffect, useMemo, useState } from 'react'
import { get } from './api'
import AccusePerson from './AccusePerson'
import ChatPanel from './ChatPanel'
import EntryDrawer from './EntryPanel'
import { money, roleLabel, severity, severityLabel, sourceLabel } from './format'

type Kind = 'person' | 'counterparty'
type Lead = { id: string; name: string; title?: string; department?: string; kind?: string; score: number; raw_score?: number; is_processor?: number | boolean; rules: string[]; flagged_entries: number }
type Rule = { rule: string; title: string; weight: number; acfe_branch: string; innocent: string; hits: number }
type Signal = { entry_number: string; rule: string; title: string; weight: number; innocent: string; detail: string; role: string; entry_score: number | null; date: string; source: string; amount: number; memo: string; harmless_hint: string; rule_hits: number }
type Pick = { pick: number; entry_number: string; entry_score: number; rules: string[]; source: string; harmless_hint: string }
type Around = { person_id: string; name: string; title: string; is_processor: number | boolean; roles: string[]; shared_entries: number }
type Case = { signals: Signal[]; picks: Pick[]; around: Around[] }

const kindLabel: Record<string, string> = { supplier: 'Supplier', customer: 'Customer', employee: 'Employee (paid as a payee)', unlisted: 'Payee not on supplier list' }

function ScoreDots({ score, max }: { score: number; max: number }) {
  const filled = Math.max(1, Math.round((score / Math.max(max, 1)) * 5))
  return (
    <span className="scorepill" title={`Fraud score ${score}`}>
      <span className="dots">{[0, 1, 2, 3, 4].map(i => <i key={i} className={i < filled ? 'f' : ''} />)}</span>
      {Math.round(score)}
    </span>
  )
}

export default function Investigate({ runId, onSpent }: { runId: string; onSpent: () => void }) {
  const [kind, setKind] = useState<Kind>('person')
  const [leads, setLeads] = useState<Lead[]>([])
  const [rules, setRules] = useState<Record<string, Rule>>({})
  const [q, setQ] = useState('')
  const [sel, setSel] = useState<Lead | null>(null)
  const [kase, setKase] = useState<Case | null>(null)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [entry, setEntry] = useState<string | null>(null)
  const [err, setErr] = useState('')
  const [held, setHeld] = useState<Set<string>>(new Set())
  const [accusing, setAccusing] = useState(false)
  const [asking, setAsking] = useState(false)

  const loadHeld = () => get<{ transaction_id: string }[]>(`/api/runs/${runId}/requests`)
    .then(rs => setHeld(new Set(rs.map(r => r.transaction_id)))).catch(() => {})
  useEffect(() => { loadHeld() }, [runId])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    get<Rule[]>('/api/rules').then(rs => setRules(Object.fromEntries(rs.map(r => [r.rule, r])))).catch(e => setErr(String(e)))
  }, [])
  useEffect(() => {
    setLeads([])
    get<Lead[]>(`/api/leads?kind=${kind}&limit=100`).then(setLeads).catch(e => setErr(String(e)))
  }, [kind])

  async function openLead(l: Lead, k: Kind = kind) {
    setSel(l); setKase(null); setOpen({})
    const path = k === 'person' ? `/api/case/person/${l.id}` : `/api/case/counterparty/${encodeURIComponent(l.id)}`
    try { setKase(await get<Case>(path)) } catch (e) { setErr(String(e)) }
  }

  async function openPerson(a: Around) {
    if (kind !== 'person') setKind('person')
    const known = leads.find(l => l.id === a.person_id)
    openLead(known ?? { id: a.person_id, name: a.name, title: a.title, score: 0, rules: [], flagged_entries: 0, is_processor: a.is_processor }, 'person')
  }

  const max = leads[0]?.score ?? 1
  const shown = useMemo(() => {
    const t = q.trim().toLowerCase()
    return leads.map((l, i) => ({ ...l, rank: i + 1 }))
      .filter(l => !t || `${l.name} ${l.title ?? ''} ${l.department ?? ''} ${l.kind ?? ''}`.toLowerCase().includes(t))
  }, [leads, q])

  const topReasons = (rs: string[]) =>
    [...rs].sort((a, b) => (rules[b]?.weight ?? 0) - (rules[a]?.weight ?? 0)).filter(r => (rules[r]?.weight ?? 0) > 0)

  // Reasons for the open case, strongest first.
  const reasons = useMemo(() => {
    const m = new Map<string, Signal[]>()
    for (const s of kase?.signals ?? []) m.set(s.rule, [...(m.get(s.rule) ?? []), s])
    return [...m.entries()].map(([rule, sigs]) => ({ rule, sigs, hits: Number(sigs[0].rule_hits) || sigs.length, weight: sigs[0].weight, title: sigs[0].title, innocent: sigs[0].innocent }))
      .sort((a, b) => b.weight - a.weight || b.hits - a.hits)
  }, [kase])

  const strong = reasons.filter(r => r.weight >= 25)
  const processor = Boolean(sel?.is_processor)

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="sidebar-head">
          <div className="segmented">
            <button className={kind === 'person' ? 'on' : ''} onClick={() => { setKind('person'); setSel(null); setKase(null) }}>People</button>
            <button className={kind === 'counterparty' ? 'on' : ''} onClick={() => { setKind('counterparty'); setSel(null); setKase(null) }}>Companies & payees</button>
          </div>
          <input className="search" placeholder={kind === 'person' ? 'Filter by name, role, department…' : 'Filter by name or type…'} value={q} onChange={e => setQ(e.target.value)} />
          <p className="hint">{shown.length} leads, most suspicious first.</p>
        </div>
        <div className="lead-list">
          {err && <p className="hint" style={{ padding: 10 }}>{err}</p>}
          {shown.map(l => (
            <button key={l.id} className={`lead ${sel?.id === l.id ? 'on' : ''}`} onClick={() => openLead(l)}>
              <span className="name"><span className="rank">{l.rank}</span>{l.name}</span>
              <span className="score"><ScoreDots score={l.score} max={max} /></span>
              <span className="role">{l.title ?? kindLabel[l.kind ?? ''] ?? l.kind}</span>
              <span className="why">{topReasons(l.rules).slice(0, 2).map(r => rules[r]?.title ?? r).join(' · ')}</span>
            </button>
          ))}
        </div>
      </aside>

      <section className="case">
        {!sel ? (
          <div className="empty">
            <div className="box">
              <h2>Pick a lead to open its case</h2>
              <p className="muted" style={{ margin: 0 }}>
                Leads come from rules and statistical checks run over the free ledger and company records.
                A high score means "look here first", never "guilty".
              </p>
              <ol className="steps">
                <li>Read why the lead was flagged and whether an innocent explanation fits.</li>
                <li>Request the documents for the one or two entries most likely to settle it. Each request costs 1 unit.</li>
                <li>Check who else touched those entries: the clerk who keyed it is usually just doing their job.</li>
              </ol>
            </div>
          </div>
        ) : (
          <div className="case-inner">
            <div className="case-head">
              <div>
                <h1>{sel.name}</h1>
                <div className="sub">{[sel.title ?? kindLabel[sel.kind ?? ''], sel.department].filter(Boolean).join(' · ')}</div>
              </div>
              {kind === 'person' && <div className="tl-buttons accuse-any"><button className="btn" onClick={() => setAsking(true)}>Ask about {sel.name.split(' ')[0]}</button>
                <button className="btn" onClick={() => setAccusing(true)}>Accuse {sel.name}…</button></div>}
              {sel.score > 0 && (
                <div className="score-big">
                  <b>{Math.round(sel.score)}</b>
                  <div>fraud score · rank {shown.find(l => l.id === sel.id)?.rank ?? '–'} of {leads.length}</div>
                </div>
              )}
            </div>

            {!kase ? <p className="muted">Loading case…</p> : (
              <>
                <div className="summary">
                  Linked to <b>{sel.flagged_entries || new Set(kase.signals.map(s => s.entry_number)).size}</b> flagged entries through <b>{reasons.length}</b> kinds of signal
                  {strong.length > 0 && <>; the strongest: {strong.slice(0, 3).map(r => r.title.toLowerCase()).join(', ')}</>}.
                </div>
                {processor && (
                  <div className="notice">
                    <b>Processing role.</b>
                    <span>{sel.title}s key or approve entries as their job, so they collect signals by volume. The score is halved; look for what goes beyond routine work.</span>
                  </div>
                )}

                <div className="card">
                  <div className="card-head"><span className="step">1</span><h2>Why it was flagged</h2><p>strongest first · click to see the entries</p></div>
                  {reasons.map(r => {
                    const sev = severity(r.weight)
                    const isOpen = open[r.rule] ?? false
                    return (
                      <div key={r.rule} className={`reason ${isOpen ? 'open' : ''}`}>
                        <button onClick={() => setOpen(o => ({ ...o, [r.rule]: !isOpen }))}>
                          <span className={`sev ${sev}`}>{r.weight === 0 ? 'Info' : severityLabel[sev]}</span>
                          <span>
                            <div className="title">{r.title}</div>
                            <div className="innocent">Could be innocent: {r.innocent.toLowerCase()}</div>
                          </span>
                          <span className="count">{r.hits === 0 ? 'pattern' : `${r.hits} ${r.hits === 1 ? 'entry' : 'entries'}`}</span>
                          <span className="chev">›</span>
                        </button>
                        {isOpen && (
                          <div className="rows rowlist">
                            {r.sigs.slice(0, 12).map((s, i) => (
                              <button key={i} className="row" disabled={!s.entry_number} onClick={() => s.entry_number && setEntry(s.entry_number)}>
                                <span><div className="id">{s.entry_number || '—'}</div><div className="meta">{s.date} {s.source && sourceLabel(s.source)}</div></span>
                                <span>{s.detail}{s.role && s.role !== 'named' && <span className="meta"> · {roleLabel[s.role] ?? s.role}</span>}
                                  {s.harmless_hint && <div className="meta">Already corrected: {s.harmless_hint}</div>}</span>
                                <span className="amt">{money(s.amount)}</span>
                              </button>
                            ))}
                            {r.hits > 12 && <div className="more">Showing the 12 highest-scoring of {r.hits} entries.</div>}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>

                <div className="card">
                  <div className="card-head"><span className="step">2</span><h2>Evidence to request</h2><p>each pick tests a different signal · 1 unit each</p></div>
                  {kase.picks.length === 0 ? <p className="hint" style={{ padding: '4px 16px 16px' }}>No single entry to request; the signals are about the pattern.</p> :
                    kase.picks.map(p => (
                      <div key={p.entry_number} className="pick">
                        <span className="n">{p.pick}</span>
                        <span className="what">
                          <div><b>{sourceLabel(p.source)}</b> <span className="id">{p.entry_number}</span></div>
                          <div className="muted">Tests: {p.rules.map(r => rules[r]?.title ?? r).join(', ')}{p.harmless_hint && ` · already corrected (${p.harmless_hint})`}</div>
                        </span>
                        {held.has(p.entry_number) ? <span className="tag ok">in this run</span> : null}
                        <button className="btn" onClick={() => setEntry(p.entry_number)}>Open</button>
                      </div>
                    ))}
                </div>

                <div className="card">
                  <div className="card-head"><span className="step">3</span><h2>People involved</h2><p>who else keyed or approved these entries</p></div>
                  <div className="people">
                    {kase.around.length === 0 && <p className="hint">Nobody else on these entries.</p>}
                    {kase.around.map(a => (
                      <button key={a.person_id} className="person" style={{ textAlign: 'left', color: 'inherit', cursor: 'pointer' }} onClick={() => openPerson(a)}>
                        <div className="pn">{a.name}</div>
                        <div className="pt">{a.title} · {a.shared_entries} shared {a.shared_entries === 1 ? 'entry' : 'entries'}</div>
                        <div>
                          {a.roles.map(r => <span key={r} className="tag">{roleLabel[r] ?? r}</span>)}
                          {Boolean(a.is_processor) && <span className="tag ok">likely bystander</span>}
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              </>
            )}
          </div>
        )}
      </section>

      {asking && sel && kind === 'person' && <ChatPanel runId={runId} personId={sel.id} subject={sel.name} onClose={() => setAsking(false)}
        onSpent={() => { onSpent(); loadHeld() }} onDraft={() => { setAsking(false); setAccusing(true) }}
        suggestions={[`Is ${sel.name.split(' ')[0]}'s activity normal for their job?`, 'Which flagged entry would settle this lead?', `What would clear ${sel.name.split(' ')[0]}?`]} />}
      {accusing && sel && kind === 'person' && <AccusePerson runId={runId} person={{ person_id: sel.id, name: sel.name, title: sel.title }}
        onClose={() => setAccusing(false)} onSent={() => { setAccusing(false); onSpent() }} onSpent={() => { onSpent(); loadHeld() }} />}
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={() => { onSpent(); loadHeld() }} />}
    </div>
  )
}
