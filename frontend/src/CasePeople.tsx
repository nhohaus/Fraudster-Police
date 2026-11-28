import { useEffect, useState } from 'react'
import { get } from './api'
import { type PersonRole, roleInfo } from './caseInsights'
import { money, sourceLabel } from './format'

type Delegation = { from: string; to: string; valid_from: string; valid_to: string; scope: string; source: string }
export type Profile = {
  person_id: string; name: string; title: string; department: string; site: string; approval_limit: number | null; unlimited: boolean
  chain: { person_id: string; name: string; title: string }[]; rights: string[]; delegations: Delegation[]
  activity: { prepared: number; approved: number; approved_amount: number; max_approved: number; prepared_amount: number; prep_sources: string[]; appr_sources: string[] }
  normal: { people?: number; prepared?: number; approved?: number; max_approved?: number }
  acts: { link_type: string; transaction_id: string; detail: string }[]; approvals: { entry_number: string; amount: number; date: string }[]
  prepared_here: string[]; named_only: string[]; deviations: string[]; deviates: boolean; suspect: boolean
}

const limitText = (p: Profile) => p.unlimited ? 'unlimited' : p.approval_limit == null ? 'none set' : p.approval_limit === 0 ? 'no approval authority' : money(p.approval_limit)

/** The people in one case: reporting lines, responsibilities, what is normal for their role and how this case differs. */
export default function CasePeople({ runId, caseId, roles, onRecord }: { runId: string; caseId: string; roles: PersonRole[]; onRecord: (path: string) => void }) {
  const [data, setData] = useState<{ people: Profile[]; more: number } | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    setData(null)
    get<{ people: Profile[]; more: number }>(`/api/runs/${runId}/cases/${encodeURIComponent(caseId)}/people`).then(setData).catch(e => setErr(String(e)))
  }, [runId, caseId])
  if (err) return null
  if (!data) return <section className="cp-section"><h2>The people involved</h2><p className="muted">Loading reporting lines and role normals…</p></section>
  if (!data.people.length) return null
  const ids = new Set(data.people.map(p => p.person_id))
  const roleOf = (p: Profile) => roles.find(r => (r.person_id && r.person_id === p.person_id) || r.name.toLowerCase() === p.name.toLowerCase())

  return (
    <section className="cp-section">
      <h2>The people involved <span className="h2-hint">· role, reporting line and what is normal for their job</span></h2>
      <div className="card casepeople">
        {data.people.map(p => {
          const r = roleOf(p)
          const boss = p.chain.find(m => ids.has(m.person_id))
          const isOpen = open === p.person_id
          return (
            <div key={p.person_id} className={`pp-row ${p.suspect ? 'suspect' : ''}`}>
              <button className="pp-head linkish" onClick={() => setOpen(isOpen ? null : p.person_id)} aria-expanded={isOpen}>
                <span className={`role-tag r-${r?.role ?? 'bystander'}`} title={r ? roleInfo[r.role].hint : ''}>{r ? roleInfo[r.role].label : 'Involved'}</span>
                <span className="pp-main">
                  <b>{p.name}</b> <span className="muted">· {p.title}{p.department ? `, ${p.department}` : ''}</span>
                  <span className={`pp-dev ${p.deviates ? 'off' : ''}`}>{p.deviates ? '⚠ ' : ''}{p.deviations[0]}</span>
                  {boss && <span className="tl-small muted">reports {p.chain[0]?.person_id === boss.person_id ? 'directly ' : ''}to {boss.name}, also in this case</span>}
                </span>
                <span className="chev">{isOpen ? '▾' : '▸'}</span>
              </button>
              {isOpen && (
                <div className="pp-body">
                  {p.deviations.length > 1 && <ul className="why">{p.deviations.slice(1).map((d, i) => <li key={i}>{d}</li>)}</ul>}
                  <div className="pp-grid">
                    <div>
                      <b className="nc-label">Reporting line</b>
                      <ol className="chain">
                        <li><b>{p.name}</b> <span className="muted">{p.title}</span></li>
                        {p.chain.map(m => <li key={m.person_id} className={ids.has(m.person_id) ? 'inv' : ''}>{m.name} <span className="muted">{m.title}</span></li>)}
                      </ol>
                    </div>
                    <div>
                      <b className="nc-label">Responsibilities</b>
                      <p className="tl-small">Approval limit: <b>{limitText(p)}</b></p>
                      <p className="tl-small">Access rights: {p.rights.length ? p.rights.join(' · ') : <span className="muted">none listed for this title</span>}
                        {' '}<button className="linkish src-link" onClick={() => onRecord('company/access-rights.csv')}>source</button></p>
                      {p.delegations.length > 0 && <p className="tl-small">Delegations: {p.delegations.slice(0, 4).map((d, i) =>
                        <span key={i} className="deleg">{d.scope} {d.to.includes(p.person_id) ? `from ${d.from.replace(/\s*\(p-\d+\)/, '')}` : `to ${d.to.replace(/\s*\(p-\d+\)/, '')}`} {d.valid_from}–{d.valid_to}</span>)}
                        {p.delegations.length > 4 && <span className="muted"> +{p.delegations.length - 4} more</span>}</p>}
                    </div>
                  </div>
                  <table className="normals">
                    <thead><tr><th /> <th>{p.name.split(' ')[0]}</th><th>typical {p.title}<small> (median of {p.normal.people ?? 0})</small></th></tr></thead>
                    <tbody>
                      <tr><td>Entries prepared</td><td>{p.activity.prepared}</td><td>{p.normal.prepared ?? '–'}</td></tr>
                      <tr><td>Entries approved</td><td>{p.activity.approved}</td><td>{p.normal.approved ?? '–'}</td></tr>
                      <tr><td>Largest approval</td><td>{money(p.activity.max_approved) || '–'}</td><td>{money(p.normal.max_approved) || '–'}</td></tr>
                    </tbody>
                  </table>
                  <p className="tl-small muted">Usually prepares {p.activity.prep_sources.map(sourceLabel).join(', ') || 'nothing'}; usually approves {p.activity.appr_sources.map(sourceLabel).join(', ') || 'nothing'}.
                    {p.prepared_here.length > 0 && ` In this case keyed ${p.prepared_here.join(', ')}.`}
                    {p.approvals.length > 0 && ` Approved ${p.approvals.map(a => a.entry_number).join(', ')} in this case.`}</p>
                  {p.acts.length > 0 && <ul className="why">{p.acts.map((a, i) => <li key={i}><span className="muted">{a.transaction_id}:</span> {a.detail}</li>)}</ul>}
                </div>
              )}
            </div>
          )
        })}
        {data.more > 0 && <p className="tl-small muted" style={{ padding: '8px 0' }}>+{data.more} more people appear in the paperwork.</p>}
      </div>
    </section>
  )
}
