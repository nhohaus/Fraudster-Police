import { useEffect, useMemo, useState } from 'react'
import { get } from './api'
import AccusePerson from './AccusePerson'
import ChatPanel from './ChatPanel'
import { ledgerLink } from './Ledger'
import { money } from './format'

type Policy = { key: string; title: string; meta: Record<string, string>; rules: { rule: string; text: string }[]; files: { path: string; kind: string }[]; source: string }
type Row = Record<string, string>
type Policies = { policies: Policy[]; authority: Row[]; access_rights: Row[]; delegations: Row[] }
type Person = {
  person_id: string; name: string; title: string; department: string; site: string; manager_id: string
  approval_limit: number | null; unlimited: number; score: number; verdict: string; accused: number | null; was_accused: boolean
}
type Branch = { branch: string; planned: number; examined: number; units: number; suggested: number; review: number; dismissed: number
  by_type: Record<string, number>; top_unexamined: { target_type: string; target_name: string; score: number; n_entries: number; best_entry: string; rules: string[] }[] }
type Lead = { lead_type: string; lead_id: string; lead_name: string; units: number; score: number | null; verdict: string; case_id: string
  entries: { entry: string; why: { rule: string; title: string; weight: number }[] }[] }

const recordUrl = (path: string) => `/api/records/file/${path.split('/').map(encodeURIComponent).join('/')}`
const tabs = [['policies', 'Policies'], ['org', 'Organisation'], ['coverage', 'Coverage']] as const
type Tab = typeof tabs[number][0]

export default function Company({ runId, onOpenCase, onSpent = () => {} }: { runId: string; onOpenCase: (caseId: string) => void; onSpent?: () => void }) {
  const [tab, setTab] = useState<Tab>(() => (new URLSearchParams(location.hash.slice(1)).get('company') as Tab) || 'policies')
  const pick = (t: Tab) => { setTab(t); history.replaceState(null, '', `#company=${t}`) }
  return (
    <div className="ledger company">
      <div className="guide-head"><div><h1>Company</h1>
        <p className="muted" style={{ margin: '2px 0 0' }}>The rules people work under, who reports to whom, and how much of the ground the investigation covered.</p></div></div>
      <div className="segmented tabs3">{tabs.map(([k, l]) => <button key={k} className={tab === k ? 'on' : ''} onClick={() => pick(k)}>{l}</button>)}</div>
      {tab === 'policies' && <PoliciesView />}
      {tab === 'org' && <OrgView runId={runId} onOpenCase={onOpenCase} onSpent={onSpent} />}
      {tab === 'coverage' && <CoverageView runId={runId} onOpenCase={onOpenCase} />}
    </div>
  )
}

// ---------------------------------------------------------------- policies

function PoliciesView() {
  const [p, setP] = useState<Policies | null>(null)
  const [err, setErr] = useState('')
  const [q, setQ] = useState('')
  useEffect(() => { get<Policies>('/api/company/policies').then(setP).catch(e => setErr(String(e))) }, [])
  if (err) return <div className="notice">{err}</div>
  if (!p) return <p className="muted">Reading the policies…</p>
  const rights: Record<string, string[]> = {}
  for (const r of p.access_rights) (rights[r.Title ?? r.title ?? r.Role ?? ''] ??= []).push(r.Right ?? r.right ?? Object.values(r).slice(-1)[0] ?? '')
  const deleg = p.delegations.filter(d => !q || JSON.stringify(d).toLowerCase().includes(q.toLowerCase()))
  const cols = (rows: Row[]) => Object.keys(rows[0] ?? {}).filter(k => !k.startsWith('_') && k !== 'source')
  return (
    <>
      {p.policies.length === 0 && <div className="notice">No policy documents were loaded for this company.</div>}
      <div className="policies">
        {p.policies.map(pol => (
          <div key={pol.key} className="card policy">
            <div className="pol-head">
              <h3>{pol.title || pol.key}</h3>
              <span className="muted tl-small">{[pol.meta.Owner && `owner: ${pol.meta.Owner}`, pol.meta.Effective && `effective ${pol.meta.Effective}`].filter(Boolean).join(' · ')}</span>
            </div>
            {pol.rules.length ? <dl className="rules">{pol.rules.map((r, i) => <div key={i}><dt>{r.rule}</dt><dd>{r.text}</dd></div>)}</dl>
              : <p className="muted tl-small">No text could be read from this file: open the original.</p>}
            <div className="docchips">{pol.files.map(f => <a key={f.path} className="docchip" href={recordUrl(f.path)} target="_blank" rel="noreferrer">📄 {f.path}</a>)}</div>
          </div>
        ))}
      </div>

      {p.authority.length > 0 && <div className="card tablecard">
        <div className="card-head"><h2>Approval limits by job title</h2><p>the most each role may approve <a href={recordUrl(p.authority[0]._path || 'company/authority-matrix.csv')} target="_blank" rel="noreferrer">source</a></p></div>
        <div className="scroll-x"><table className="simple"><thead><tr>{cols(p.authority).map(k => <th key={k}>{k}</th>)}</tr></thead>
          <tbody>{p.authority.map((r, i) => <tr key={i}>{cols(p.authority).map(k => <td key={k} className={/limit/i.test(k) ? 'num' : ''}>{/limit/i.test(k) && !isNaN(Number(r[k])) ? money(r[k]) : r[k]}</td>)}</tr>)}</tbody></table></div>
      </div>}

      {Object.keys(rights).length > 0 && <div className="card tablecard">
        <div className="card-head"><h2>System access rights by job title</h2><p>what each role can do in the systems <a href={recordUrl(p.access_rights[0]._path || 'company/access-rights.csv')} target="_blank" rel="noreferrer">source</a></p></div>
        <div className="rights">{Object.entries(rights).map(([t, rs]) => <div key={t}><b>{t}</b><div className="pills">{rs.map(r => <span key={r} className="pill">{r}</span>)}</div></div>)}</div>
      </div>}

      {p.delegations.length > 0 && <details className="card tablecard">
        <summary className="card-head"><h2>Delegations ({p.delegations.length}{p.delegations.length >= 500 ? '+' : ''})</h2><p>who may approve for whom, and when</p></summary>
        <div style={{ padding: '0 16px 12px' }}><input className="search" placeholder="Filter by name or scope" value={q} onChange={e => setQ(e.target.value)} /></div>
        <div className="scroll-x"><table className="simple"><thead><tr>{cols(p.delegations).map(k => <th key={k}>{k.replace(/_/g, ' ')}</th>)}</tr></thead>
          <tbody>{deleg.slice(0, 100).map((r, i) => <tr key={i}>{cols(p.delegations).map(k => <td key={k}>{r[k]}</td>)}</tr>)}</tbody></table></div>
        {deleg.length > 100 && <p className="muted tl-small" style={{ padding: '0 16px' }}>Showing 100 of {deleg.length}: filter to narrow down.</p>}
      </details>}
    </>
  )
}

// ---------------------------------------------------------------- organisation

const statusOf = (p: Person) => p.accused === 1 ? ['ok', 'confirmed'] : p.accused === 0 ? ['bad', 'accused · wrong'] : p.was_accused ? ['', 'accused']
  : p.verdict === 'suggested' ? ['high', 'suggested'] : p.verdict === 'review' ? ['med', 'review'] : p.verdict === 'dismissed' ? ['low', 'cleared'] : null

function OrgView({ runId, onOpenCase, onSpent }: { runId: string; onOpenCase: (caseId: string) => void; onSpent: () => void }) {
  const [accusing, setAccusing] = useState<Person | null>(null)
  const [asking, setAsking] = useState<Person | null>(null)
  const [people, setPeople] = useState<Person[] | null>(null)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [q, setQ] = useState('')
  const [sel, setSel] = useState<string | null>(null)
  const [onlyFlagged, setOnlyFlagged] = useState(false)
  const [showAll, setShowAll] = useState<Record<string, boolean>>({})
  const [selCases, setSelCases] = useState<{ case_id: string; lead_name: string; verdict: string; person_name: string; how: string }[] | null>(null)
  useEffect(() => {
    setSelCases(null)
    if (sel) get<typeof selCases>(`/api/runs/${runId}/people/${sel}/cases`).then(setSelCases).catch(() => setSelCases([]))
  }, [sel, runId])
  useEffect(() => { get<{ people: Person[] }>(`/api/runs/${runId}/org`).then(r => setPeople(r.people)).catch(() => setPeople([])) }, [runId])

  const byId = useMemo(() => Object.fromEntries((people ?? []).map(p => [p.person_id, p])), [people])
  const kids = useMemo(() => {
    const m: Record<string, Person[]> = {}
    for (const p of people ?? []) (m[p.manager_id || ''] ??= []).push(p)
    return m
  }, [people])
  const chain = (id: string | null) => {
    const out: Person[] = []; const seen = new Set<string>()
    for (let p = id ? byId[id] : undefined; p && !seen.has(p.person_id); p = byId[p.manager_id]) { seen.add(p.person_id); out.push(p) }
    return out
  }
  const path = new Set(chain(sel).map(p => p.person_id))
  const depts = useMemo(() => {
    const m: Record<string, Person[]> = {}
    for (const p of people ?? []) (m[p.department || 'No department'] ??= []).push(p)
    return Object.entries(m).sort((a, b) => b[1].filter(statusOf).length - a[1].filter(statusOf).length || a[0].localeCompare(b[0]))
  }, [people])

  if (!people) return <p className="muted">Loading the staff directory…</p>
  const hits = q.trim().length >= 2 ? people.filter(p => `${p.name} ${p.title} ${p.person_id}`.toLowerCase().includes(q.toLowerCase())).slice(0, 12) : []
  const choose = (p: Person) => { setSel(p.person_id); setOpen(o => ({ ...o, [p.department || 'No department']: true })); setQ('') }

  // Department members in tree order (a manager, then the people under them who sit in the same department).
  const ordered = (members: Person[]) => {
    const inDept = new Set(members.map(m => m.person_id))
    const roots = members.filter(m => !inDept.has(m.manager_id))
    const out: { p: Person; depth: number }[] = []
    const walk = (p: Person, depth: number) => { out.push({ p, depth }); for (const k of kids[p.person_id] ?? []) if (inDept.has(k.person_id)) walk(k, depth + 1) }
    roots.sort((a, b) => (kids[b.person_id]?.length ?? 0) - (kids[a.person_id]?.length ?? 0)).forEach(r => walk(r, 0))
    return out
  }
  const selP = sel ? byId[sel] : null

  return (
    <div className="org">
      <div className="org-tools">
        <div className="org-search">
          <input className="search" placeholder={`Search ${people.length} people by name, title or id`} value={q} onChange={e => setQ(e.target.value)} />
          {hits.length > 0 && <div className="org-hits">{hits.map(p => <button key={p.person_id} onClick={() => choose(p)}>
            <b>{p.name}</b> <span className="muted">{p.title} · {p.department}</span></button>)}</div>}
        </div>
        <label className="nolimit"><input type="checkbox" checked={onlyFlagged} onChange={e => setOnlyFlagged(e.target.checked)} /> Only people in the investigation</label>
      </div>
      <div className="org-legend tl-small muted">
        <span><i className="dot high" /> suggested</span><span><i className="dot med" /> review</span><span><i className="dot ok" /> confirmed</span>
        <span><i className="dot bad" /> accused · wrong</span><span><i className="dot low" /> cleared</span><span>▮ lead score</span>
      </div>

      {selP && (
        <div className="card org-sel">
          <div><b>{selP.name}</b> <span className="muted">· {selP.title}, {selP.department}{selP.site ? ` · ${selP.site}` : ''}</span>
            <button className="x" style={{ float: 'right' }} onClick={() => setSel(null)} aria-label="Clear">×</button></div>
          <p className="tl-small">Approval limit: <b>{selP.unlimited ? 'unlimited' : selP.approval_limit == null ? 'none set' : selP.approval_limit === 0 ? 'no approval authority' : money(selP.approval_limit)}</b>
            {statusOf(selP) && <> · <span className={`sev ${statusOf(selP)![0]}`}>{statusOf(selP)![1]}</span></>}</p>
          <ol className="chain horiz">{chain(sel).reverse().map(p => <li key={p.person_id}><button className="linkish" onClick={() => choose(p)}>{p.name}</button> <span className="muted">{p.title}</span></li>)}</ol>
          {selCases && (selCases.length ? <div className="sel-cases tl-small"><b>Appears in {selCases.length} case{selCases.length > 1 ? 's' : ''} of this run:</b>
            {selCases.map(c => <button key={c.case_id} className="docchip" onClick={() => onOpenCase(c.case_id)} title={c.how}>
              <i className={`dot ${c.verdict === 'suggested' ? 'high' : c.verdict === 'review' ? 'med' : 'low'}`} />{c.person_name || c.lead_name} <span className="muted">· {c.how}</span></button>)}</div>
            : <p className="tl-small muted">Not in any case of this run.</p>)}
          <div className="tl-buttons"><button className="btn" onClick={() => setAsking(selP)}>Ask about {selP.name.split(' ')[0]}</button><a className="btn" href={ledgerLink({ person_id: selP.person_id })}>See their entries in the Ledger</a><button className="btn" onClick={() => setAccusing(selP)}>Accuse {selP.name}…</button></div>
          {(kids[selP.person_id]?.length ?? 0) > 0 && <p className="tl-small muted">Manages {kids[selP.person_id].length}: {kids[selP.person_id].slice(0, 8).map(k => k.name).join(', ')}{kids[selP.person_id].length > 8 ? '…' : ''}</p>}
        </div>
      )}

      {asking && <ChatPanel runId={runId} personId={asking.person_id} subject={asking.name} onClose={() => setAsking(null)} onSpent={onSpent}
        onDraft={() => { setAccusing(asking); setAsking(null) }}
        suggestions={[`Is ${asking.name.split(' ')[0]}'s activity normal for a ${asking.title}?`, `What did the rules flag for ${asking.name.split(' ')[0]}?`, 'Who do they work with most?']} />}
      {accusing && <AccusePerson runId={runId} person={accusing} onClose={() => setAccusing(null)} onSent={() => { setAccusing(null); onSpent() }} onSpent={onSpent} />}
      <div className="card depts">
        {depts.map(([dept, members]) => {
          const flagged = members.filter(statusOf)
          const isOpen = open[dept] || (onlyFlagged && flagged.length > 0)
          if (onlyFlagged && !flagged.length) return null
          const rows = ordered(members).filter(r => !onlyFlagged || statusOf(r.p) || path.has(r.p.person_id))
          const limit = showAll[dept] ? rows.length : 150
          return (
            <div key={dept} className="dept">
              <button className="dept-head linkish" onClick={() => setOpen(o => ({ ...o, [dept]: !isOpen }))} aria-expanded={!!isOpen}>
                <span className="chev">{isOpen ? '▾' : '▸'}</span><b>{dept}</b><span className="muted">{members.length} people</span>
                {flagged.length > 0 && <span className="dept-flags">{flagged.slice(0, 6).map(p => <i key={p.person_id} className={`dot ${statusOf(p)![0]}`} title={`${p.name}: ${statusOf(p)![1]}`} />)}{flagged.length} in the investigation</span>}
              </button>
              {isOpen && <ul className="tree">
                {rows.slice(0, limit).map(({ p, depth }) => {
                  const st = statusOf(p)
                  return <li key={p.person_id} style={{ paddingLeft: 8 + Math.min(depth, 6) * 16 }} className={`${path.has(p.person_id) ? 'onpath' : ''} ${sel === p.person_id ? 'sel' : ''}`}>
                    <button className="linkish" onClick={() => setSel(p.person_id)}>
                      {st && <i className={`dot ${st[0]}`} />}<b>{p.name}</b> <span className="muted">{p.title}</span>
                      {p.score > 0 && <span className="score" title={`lead score ${p.score}`}><i style={{ width: Math.min(40, p.score / 2) }} /></span>}
                      {(kids[p.person_id]?.length ?? 0) > 0 && <span className="muted tl-small">· {kids[p.person_id].length} report{kids[p.person_id].length > 1 ? 's' : ''}</span>}
                    </button>
                  </li>
                })}
                {rows.length > limit && <li><button className="linkish muted tl-small" onClick={() => setShowAll(s => ({ ...s, [dept]: true }))}>Show all {rows.length}</button></li>}
              </ul>}
            </div>
          )
        })}
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- coverage

function CoverageView({ runId, onOpenCase }: { runId: string; onOpenCase: (caseId: string) => void }) {
  const [branches, setBranches] = useState<Branch[] | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [leads, setLeads] = useState<{ total: number; offset: number; leads: Lead[] } | null>(null)
  const [offset, setOffset] = useState(0)
  useEffect(() => { get<{ branches: Branch[] }>(`/api/runs/${runId}/coverage`).then(r => setBranches(r.branches)).catch(() => setBranches([])) }, [runId])
  useEffect(() => { get<{ total: number; offset: number; leads: Lead[] }>(`/api/runs/${runId}/leads-examined?offset=${offset}&limit=25`).then(setLeads).catch(() => setLeads(null)) }, [runId, offset])
  if (!branches) return <p className="muted">Counting what was covered…</p>
  const tot = branches.reduce((t, b) => ({ planned: t.planned + b.planned, examined: t.examined + b.examined, units: t.units + b.units }), { planned: 0, examined: 0, units: 0 })
  return (
    <>
      <div className="kpis three">
        <div className="kpi"><b>{tot.examined}<small> / {tot.planned}</small></b><span>planned targets examined in this run</span></div>
        <div className="kpi"><b>{tot.planned - tot.examined}</b><span>targets never examined</span></div>
        <div className="kpi"><b>{tot.units}</b><span>units spent on them</span></div>
      </div>
      <div className="card tablecard">
        <div className="card-head"><h2>Coverage by kind of fraud</h2><p>which branches the investigation looked at, and which it left alone. Open one for its strongest unexamined targets.</p></div>
        <div className="cov">
          {branches.map(b => (
            <div key={b.branch} className="cov-row">
              <button className="linkish cov-head" onClick={() => setOpen(open === b.branch ? null : b.branch)} aria-expanded={open === b.branch}>
                <span className="cov-name"><span className="chev">{open === b.branch ? '▾' : '▸'}</span> <b>{b.branch}</b>
                  <span className="muted tl-small"> {Object.entries(b.by_type).map(([k, v]) => `${v} ${v > 1 ? k.replace(/y$/, 'ie') + 's' : k}`).join(', ')}</span></span>
                <span className="cov-bar" title={`${b.examined} of ${b.planned} examined`}><i style={{ width: `${b.planned ? (b.examined / b.planned) * 100 : 0}%` }} /></span>
                <span className="cov-num">{b.examined}/{b.planned}</span>
                <span className="cov-out tl-small">{b.units} units · <span className="hightext">{b.suggested} suggested</span> · <span className="medtext">{b.review} review</span> · {b.dismissed} dismissed</span>
              </button>
              {open === b.branch && (b.top_unexamined.length ? <ul className="why cov-un">{b.top_unexamined.map(t =>
                <li key={t.target_name}><b>{t.target_name}</b> <span className="muted">· {t.target_type} · score {t.score} · {t.n_entries} flagged entr{t.n_entries === 1 ? 'y' : 'ies'} · best {t.best_entry} · rules {t.rules.join(', ')}</span></li>)}</ul>
                : <p className="tl-small muted cov-un">Every planned target in this branch was examined.</p>)}
            </div>
          ))}
          {branches.length === 0 && <p className="muted" style={{ padding: 16 }}>No investigation plan (hypotheses) is loaded for this company yet.</p>}
        </div>
      </div>

      {leads && <div className="card tablecard">
        <div className="card-head"><h2>Leads examined ({leads.total})</h2><p>which entry was tested for each lead, and why that one (the rules it hits)</p></div>
        <div className="rowlist" style={{ padding: '0 16px 8px' }}>
          {leads.leads.map(l => (
            <button key={l.lead_type + l.lead_id} className="row lead-ex" onClick={() => l.case_id && onOpenCase(l.case_id)} disabled={!l.case_id}>
              <span><b>{l.lead_name}</b><div className="meta">{l.lead_type === 'person' ? 'person' : 'supplier / payee'} · {l.units} unit{l.units === 1 ? '' : 's'}{l.score != null ? ` · score ${l.score}` : ''}</div></span>
              <span className="meta">{l.entries.map(e => <span key={e.entry} className="lx-entry"><b>{e.entry}</b>{e.why.length ? `: ${e.why.map(w => w.title).join(', ')}` : ''}</span>)}</span>
              <span className={`sev ${l.verdict === 'suggested' ? 'high' : l.verdict === 'review' ? 'med' : 'low'}`}>{l.verdict || 'no result'}</span>
            </button>
          ))}
        </div>
        <div className="pager">
          <button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))}>← Newer</button>
          <span className="muted tl-small">{leads.offset + 1}–{Math.min(leads.total, leads.offset + 25)} of {leads.total}</span>
          <button className="btn" disabled={offset + 25 >= leads.total} onClick={() => setOffset(offset + 25)}>Older →</button>
        </div>
      </div>}
    </>
  )
}
