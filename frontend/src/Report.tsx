import { useCallback, useEffect, useState } from 'react'
import AccuseDialog, { type Assessment } from './AccuseDialog'
import { get, post } from './api'
import EntryDrawer from './EntryPanel'
import type { Run } from './runStore'

type Job = {
  job_id?: string; status: 'none' | 'running' | 'done' | 'failed' | 'stalled' | 'stopped'; phase?: string; started_at?: string; updated_at?: string
  params?: { budget: number; max_leads: number; target?: number }
  progress?: { target?: number; found?: number; leads_total: number; leads_done: number; units_used: number; real_units: number; documents: number
    suggested: number; review: number; dismissed: number; events: { at: string; text: string }[] }
}
type Case = {
  case_id: string; lead_type: string; lead_id: string; lead_name: string; verdict: 'suggested' | 'review' | 'dismissed'
  person_id: string; person_name: string; title: string; confidence: number; reason: string; assessment: Assessment; entries: string[]
}

const phaseLabel: Record<string, string> = {
  plan: 'Choosing what to investigate', investigating: 'Requesting documents and assessing leads', concluding: 'Writing up the findings',
}

export default function Report({ run, onSpent }: { run: Run | undefined; onSpent: () => void }) {
  const runId = run?.run_id ?? 'baseline'
  const [job, setJob] = useState<Job>({ status: 'none' })
  const [cases, setCases] = useState<Case[]>([])
  const [target, setTarget] = useState(6)
  const [budget, setBudget] = useState(run?.unit_budget || 30)
  const [budgetEdited, setBudgetEdited] = useState(false)
  const [dataset, setDataset] = useState('practice')
  const [noLimit, setNoLimit] = useState(false)
  const NO_LIMIT = 400
  const UNITS_PER_PERSON = 5

  useEffect(() => {  // Practice has 6 people to find, the Final 20
    get<{ dataset: string }>('/api/health').then(h => {
      setDataset(h.dataset)
      const t = h.dataset === 'final' ? 20 : 6
      setTarget(t)
      if (!run?.unit_budget) setBudget(t * UNITS_PER_PERSON)
    }).catch(() => {})
  }, [run?.unit_budget])
  const changeTarget = (t: number) => { setTarget(t); if (!budgetEdited) setBudget(t * UNITS_PER_PERSON) }
  const [entry, setEntry] = useState<string | null>(null)
  const [accuse, setAccuse] = useState<Assessment | null>(null)
  const [showDismissed, setShowDismissed] = useState(false)
  const [err, setErr] = useState('')

  const load = useCallback(() => get<{ job: Job; cases: Case[] }>(`/api/runs/${runId}/investigation`)
    .then(r => { setJob(r.job); setCases(r.cases) }).catch(e => setErr(String(e))), [runId])
  useEffect(() => { setJob({ status: 'none' }); setCases([]); load() }, [load])
  useEffect(() => {  // follow a running investigation
    if (job.status !== 'running') return
    const t = setInterval(() => { load(); onSpent() }, 3000)
    return () => clearInterval(t)
  }, [job.status, load, onSpent])

  async function stop() {
    if (!confirm('Stop the investigation?\n\nIt starts no new leads or document requests, finishes the leads in progress and writes up what it found.')) return
    try { setJob(await post<Job>(`/api/runs/${runId}/investigation/stop`, {})); load() } catch (e) { setErr(String(e)) }
  }

  async function start() {
    const units = noLimit ? NO_LIMIT : budget
    if (!confirm(`Start a full investigation in "${run?.name ?? 'Baseline'}"?\n\nIt works through the leads until it has ${target} people to suggest${noLimit ? ' (no unit limit)' : `, or has used ${units} run units`}. Entries the team already has cost no real units. It never sends an accusation.`)) return
    setErr('')
    try { setJob((await post<Job>(`/api/runs/${runId}/investigate`, { target, budget: units }))) } catch (e) { setErr(String(e)) }
  }

  const p = job.progress
  const suggested = cases.filter(c => c.verdict === 'suggested')
  const review = cases.filter(c => c.verdict === 'review')
  const dismissed = cases.filter(c => c.verdict === 'dismissed')
  const running = job.status === 'running'

  return (
    <div className="ledger report">
      <div className="guide-head">
        <div>
          <h1>Investigation</h1>
          <p className="muted" style={{ margin: '2px 0 0' }}>Run <b>{run?.name ?? 'Baseline'}</b> · {run?.run_units ?? 0} run units used so far</p>
        </div>
      </div>

      {err && <div className="notice">{err}</div>}

      {!running && (
        <div className="card start">
          <div>
            <h2>{job.status === 'none' ? 'Run the whole investigation automatically' : 'Run it again'}</h2>
            <p className="muted">Tell it how many people to find. The AI works through the most promising leads (several at a time),
              requests and reads their documents, decides who is responsible and stops once it has that many suggested
              accusations or the budget is used. You review and send them. Takes about 10–20 minutes.</p>
          </div>
          <div className="start-controls">
            <label>People to find<input className="search" inputMode="numeric" value={target} onChange={e => changeTarget(Number(e.target.value.replace(/\D/g, '')) || 0)} /></label>
            <label>Unit budget<input className="search" inputMode="numeric" value={noLimit ? '∞' : budget} disabled={noLimit} onChange={e => { setBudgetEdited(true); setBudget(Number(e.target.value.replace(/\D/g, '')) || 0) }} /></label>
            {dataset === 'practice' && <label className="nolimit" title="Practice units don't count for judging"><input type="checkbox" checked={noLimit} onChange={e => setNoLimit(e.target.checked)} /> No unit limit</label>}
            <button className="btn primary big" onClick={start} disabled={(!budget && !noLimit) || !target}>Start investigation</button>
          </div>
        </div>
      )}

      {running && p && (
        <div className="card progress-card">
          <div className="progress-top">
            <span className="spinner" />
            <b>{phaseLabel[job.phase ?? ''] ?? 'Working'}</b>
            <span className="muted">{p.found ?? 0} of {p.target ?? '…'} people found · {p.leads_done} leads examined · {p.units_used} of {job.params?.budget} units</span>
          </div>
          <div className="bigbar"><i style={{ width: `${p.target ? Math.max(3, ((p.found ?? 0) / p.target) * 100) : 3}%` }} /></div>
          <div className="bigbar thin"><i style={{ width: `${Math.min(100, (p.units_used / (job.params?.budget || 1)) * 100)}%` }} /></div>
          <ul className="feed">{[...p.events].reverse().slice(0, 8).map((e, i) => <li key={i}><span className="muted">{e.at}</span> {e.text}</li>)}</ul>
          <div className="cc-actions"><p className="hint" style={{ margin: 0 }}>You can leave this page; the investigation keeps running.</p>
            <span className="spacer" /><button className="btn" onClick={stop}>Stop</button></div>
        </div>
      )}

      {job.status === 'failed' && (
        <div className="notice">The last investigation stopped with an error. Start it again; documents already requested are reused for free.</div>
      )}
      {job.status === 'stalled' && (
        <div className="notice" style={{ alignItems: 'center' }}>
          <span>The last investigation was interrupted (the server restarted, e.g. for an update). Leads it finished are saved.</span>
          <button className="btn" style={{ marginLeft: 'auto' }} onClick={stop}>Write up what it found</button>
        </div>
      )}
      {job.status === 'stopped' && <div className="notice ok">Stopped by a person. The report below covers the leads it finished.</div>}

      {p && job.status !== 'none' && (
        <div className="kpis">
          <div className="kpi"><b>{p.leads_done}</b><span>leads examined</span></div>
          <div className="kpi"><b>{p.units_used}</b><span>units used ({p.real_units} new to the team)</span></div>
          <div className="kpi"><b>{p.documents}</b><span>documents read</span></div>
          <div className="kpi hl"><b>{suggested.length}{p.target ? <small> / {p.target}</small> : null}</b><span>suggested accusations</span></div>
          <div className="kpi"><b>{review.length}</b><span>need your judgement</span></div>
        </div>
      )}

      {suggested.length > 0 && <Section title="Suggested accusations" hint="money link plus at least two of three checks, each backed by documents">
        {suggested.map(c => <CaseCard key={c.case_id} c={c} onOpen={setEntry} onAccuse={setAccuse} />)}
      </Section>}

      {review.length > 0 && <Section title="Needs your judgement" hint="something is off, but the evidence is not enough to accuse yet">
        {review.map(c => <CaseCard key={c.case_id} c={c} onOpen={setEntry} onAccuse={setAccuse} />)}
      </Section>}

      {dismissed.length > 0 && (
        <div className="card">
          <button className="linkish card-head" style={{ width: '100%' }} onClick={() => setShowDismissed(s => !s)}>
            <h2>{showDismissed ? '▾' : '▸'} Dismissed leads ({dismissed.length})</h2><p>the documents explain them</p>
          </button>
          {showDismissed && <div className="rowlist" style={{ padding: '0 16px 12px' }}>
            {dismissed.map(c => <div key={c.case_id} className="row" style={{ cursor: 'default' }}>
              <span><b>{c.lead_name}</b><div className="meta">{c.lead_type}</div></span><span className="meta">{c.reason}</span><span />
            </div>)}
          </div>}
        </div>
      )}

      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={onSpent} />}
      {accuse && <AccuseDialog a={accuse} runId={runId} onClose={() => setAccuse(null)} onSent={() => { setAccuse(null); onSpent() }} />}
    </div>
  )
}

function Section({ title, hint, children }: { title: string; hint: string; children: React.ReactNode }) {
  return <div className="section"><div className="section-head"><h2>{title}</h2><p className="muted">{hint}</p></div><div className="cases">{children}</div></div>
}

function CaseCard({ c, onOpen, onAccuse }: { c: Case; onOpen: (t: string) => void; onAccuse: (a: Assessment) => void }) {
  const a = c.assessment
  const [open, setOpen] = useState(false)
  const checks: [string, boolean | undefined][] = [['Knowledge', a.knowledge?.met], ['Money link', a.benefit?.met], ['Concealment', a.concealment?.met]]
  return (
    <div className={`card casecard ${c.verdict}`}>
      <div className="cc-top">
        <div>
          <div className="cc-name">{c.person_name || c.lead_name}</div>
          <div className="muted cc-sub">{c.title}{c.title && ' · '}found via {c.lead_type === 'person' ? 'person' : 'supplier/payee'} lead {c.lead_name}
            {a.also_via?.length ? ` and ${a.also_via.join(', ')}` : ''}</div>
        </div>
        <div className="conf"><div className="conf-bar"><i style={{ width: `${Math.round(c.confidence * 100)}%` }} /></div><span>{Math.round(c.confidence * 100)}% confident</span></div>
      </div>
      <div className="pills">{checks.map(([k, v]) => <span key={k} className={`pill ${v ? 'yes' : 'no'}`}>{v ? '✓' : '✕'} {k}</span>)}</div>
      <p className="cc-reason">{c.verdict === 'review' ? <><b>Why not yet:</b> {c.reason}</> : c.reason}</p>
      <p className={`cc-text ${open ? '' : 'clamp'}`}>{a.reasoning}</p>
      <div className="cc-actions">
        <button className="linkish muted" onClick={() => setOpen(o => !o)}>{open ? 'Less' : 'Full reasoning and evidence'}</button>
        <span className="spacer" />
        {c.person_id && <button className={`btn ${c.verdict === 'suggested' ? 'primary' : ''}`} onClick={() => onAccuse({ ...a, title: c.title })}>Review & send…</button>}
      </div>
      {open && (
        <div className="cc-evidence">
          {(['knowledge', 'benefit', 'concealment'] as const).map(k => a[k] && (
            <div key={k} className={`crit ${a[k].met ? 'met' : 'unmet'}`}><span className="mark">{a[k].met ? '✓' : '–'}</span>
              <span><b>{k === 'benefit' ? 'Money link' : k[0].toUpperCase() + k.slice(1)}:</b> {a[k].evidence}</span></div>
          ))}
          {!!a.bystanders?.length && <p className="tl-small"><b>Not responsible:</b> {a.bystanders.map(b => `${b.name} (${b.why_not})`).join('; ')}</p>}
          <div className="tl-entries">{(a.transaction_ids || []).slice(0, 12).map(t => <button key={t} className="tag code clickable" onClick={() => onOpen(t)}>{t}</button>)}
            <span className="muted tl-small">{a.document_ids?.length || 0} documents cited</span></div>
        </div>
      )}
    </div>
  )
}
