import { useCallback, useEffect, useState } from 'react'
import { type Assessment } from './AccuseDialog'
import CaseView from './CaseView'
import { get, post } from './api'
import { type LeadOrigin, gate, nextStep, originText } from './caseInsights'
import DocRequests, { useDocRequests } from './DocRequests'
import { GatePills } from './CaseSections'
import type { Run } from './runStore'

type Job = {
  job_id?: string; status: 'none' | 'running' | 'done' | 'failed' | 'stalled' | 'stopped'; phase?: string; started_at?: string; updated_at?: string
  params?: { budget: number | null; max_leads: number; target?: number }
  progress?: { parallel?: number; target?: number; found?: number; leads_total: number; leads_done: number; units_used: number; real_units: number; documents: number
    suggested: number; review: number; dismissed: number; unfinished?: number; doc_requests_waiting?: number; events: { at: string; text: string }[] }
  doc_requests_waiting?: number
}
type Team = { confirmed: number; wrong: number; pending: number; people_to_find: number }
type Case = {
  case_id: string; lead_type: string; lead_id: string; lead_name: string; verdict: 'suggested' | 'review' | 'unfinished' | 'dismissed'
  person_id: string; person_name: string; title: string; confidence: number; reason: string; assessment: Assessment & { headline?: string }; entries: string[]; accused?: number | null
}

const phaseLabel: Record<string, string> = {
  plan: 'Choosing what to investigate', investigating: 'Requesting documents and assessing leads', concluding: 'Writing up the findings',
}

export default function Report({ run, onSpent }: { run: Run | undefined; onSpent: () => void }) {
  const runId = run?.run_id ?? 'baseline'
  const [job, setJob] = useState<Job>({ status: 'none' })
  const [cases, setCases] = useState<Case[]>([])
  const [target, setTarget] = useState(3)
  const [targetEdited, setTargetEdited] = useState(false)
  const [newOnly, setNewOnly] = useState(true)
  const [team, setTeam] = useState<Team | null>(null)
  const [openCase, setOpenCaseState] = useState<string | null>(() => new URLSearchParams(location.hash.slice(1)).get('case'))
  const setOpenCase = useCallback((id: string | null) => {  // keep the open case in the URL so it can be shared or reloaded
    setOpenCaseState(id)
    history.replaceState(null, '', id ? `#case=${encodeURIComponent(id)}` : location.pathname + location.search)
  }, [])
  const [showDismissed, setShowDismissed] = useState(false)
  const [warnings, setWarnings] = useState<Record<string, string[]>>({})
  const [err, setErr] = useState('')
  const req = useDocRequests(runId)
  const [showRequests, setShowRequests] = useState(() => location.hash.includes('requests'))
  const [origins, setOrigins] = useState<Record<string, LeadOrigin>>({})

  const load = useCallback(() => get<{ job: Job; cases: Case[]; team: Team }>(`/api/runs/${runId}/investigation`)
    .then(r => { setJob(r.job); setCases(r.cases); setTeam(r.team) }).catch(e => setErr(String(e))), [runId])
  useEffect(() => { setJob({ status: 'none' }); setCases([]); load() }, [load])
  useEffect(() => { if (showDismissed) get<Record<string, string[]>>(`/api/runs/${runId}/warnings`).then(setWarnings).catch(() => setWarnings({})) }, [showDismissed, runId])
  useEffect(() => { get<Record<string, LeadOrigin>>(`/api/runs/${runId}/lead-origins`).then(setOrigins).catch(() => setOrigins({})) }, [runId, cases.length])
  const settled = req.data?.requests.filter(r => r.status === 'done').length ?? 0
  useEffect(() => { if (settled) load() }, [settled, load])  // a re-checked case has a new verdict: re-read the cases
  useEffect(() => {  // follow a running investigation
    if (job.status !== 'running') return
    const t = setInterval(() => { load(); onSpent() }, 3000)
    return () => clearInterval(t)
  }, [job.status, load, onSpent])

  async function stop() {
    if (!confirm('Stop the investigation?\n\nIt starts no new leads or document requests, finishes the leads in progress and writes up what it found.')) return
    try { setJob(await post<Job>(`/api/runs/${runId}/investigation/stop`, {})); load() } catch (e) { setErr(String(e)) }
  }

  const missing = team ? Math.max(1, team.people_to_find - team.confirmed) : 3
  useEffect(() => { if (!targetEdited) setTarget(newOnly ? missing : (team?.people_to_find ?? 6)) }, [missing, newOnly, team, targetEdited])

  async function start() {
    if (!confirm(`Start a full investigation in "${run?.name ?? 'Baseline'}"?\n\nIt works through the leads until it has ${target} ${newOnly ? 'new ' : ''}people to suggest, or runs out of leads. Entries the team already has cost no real units. It never sends an accusation.`)) return
    setErr('')
    try { setJob((await post<Job>(`/api/runs/${runId}/investigate`, { target, new_only: newOnly }))) } catch (e) { setErr(String(e)) }
  }

  if (openCase && !run) return <div className="ledger"><p className="muted">Opening the case…</p></div>
  if (openCase) return <CaseView key={openCase} runId={runId} caseId={openCase} onBack={() => { setOpenCase(null); load() }} onSpent={onSpent} />

  const p = job.progress
  const suggested = cases.filter(c => c.verdict === 'suggested')
  const review = cases.filter(c => c.verdict === 'review')
  const dismissed = cases.filter(c => c.verdict === 'dismissed')
  const unfinished = cases.filter(c => c.verdict === 'unfinished' && c.accused == null)
  const waitingN = req.data ? req.data.requests.filter(r => r.status === 'waiting').length : job.doc_requests_waiting ?? p?.doc_requests_waiting ?? 0
  const verdictNow: Record<string, string> = {}
  for (const c of cases) { verdictNow[`${c.lead_type}:${c.lead_id}`] = c.verdict; if (c.person_id) verdictNow[c.person_id] ??= c.verdict }
  const open = (v: Case['verdict']) => cases.filter(c => c.verdict === v && c.accused == null)
  const toAccuse = open('suggested'), toJudge = open('review')
  const accused = cases.filter(c => c.verdict !== 'dismissed' && c.accused != null)
    .sort((a, b) => Number(b.accused === 1) - Number(a.accused === 1) || b.confidence - a.confidence)
  const correct = accused.filter(c => c.accused === 1), wrong = accused.filter(c => c.accused === 0), pending = accused.filter(c => c.accused !== 1 && c.accused !== 0)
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
              accusations or runs out of leads. You review and send them. Takes about 10–20 minutes.</p>
            {team && <p className="teamline">Team so far: <b>{team.confirmed} of {team.people_to_find}</b> confirmed{team.wrong ? `, ${team.wrong} wrong` : ''}{team.pending ? `, ${team.pending} awaiting result` : ''}.</p>}
          </div>
          <div className="start-controls">
            <label>{newOnly ? 'New people to find' : 'People to find'}<input className="search" inputMode="numeric" value={target} onChange={e => { setTargetEdited(true); setTarget(Number(e.target.value.replace(/\D/g, '')) || 0) }} /></label>
            <label className="nolimit" title="Skip people the team already accused and leads examined in earlier investigations">
              <input type="checkbox" checked={newOnly} onChange={e => setNewOnly(e.target.checked)} /> Only new people and leads</label>
            <button className="btn primary big" onClick={start} disabled={!target}>Start investigation</button>
          </div>
        </div>
      )}

      {running && p && (
        <div className="card progress-card">
          <div className="progress-top">
            <span className="spinner" />
            <b>{phaseLabel[job.phase ?? ''] ?? 'Working'}</b>
            <span className="muted">{p.found ?? 0} of {p.target ?? '…'} people found · {p.leads_done} of {p.leads_total} leads examined · {p.units_used} units used{p.parallel ? ` · ${p.parallel} leads at a time` : ''}</span>
          </div>
          <div className="bigbar"><i style={{ width: `${p.target ? Math.max(3, ((p.found ?? 0) / p.target) * 100) : 3}%` }} /></div>
          <div className="bigbar thin"><i style={{ width: `${p.leads_total ? Math.min(100, (p.leads_done / p.leads_total) * 100) : 0}%` }} /></div>
          <ul className="feed">{[...p.events].reverse().slice(0, 8).map((e, i) => <li key={i}><span className="muted">{e.at}</span> {e.text}</li>)}</ul>
          <div className="cc-actions"><p className="hint" style={{ margin: 0 }}>Findings appear below as soon as they are found: open them while the rest is checked. You can leave this page.</p>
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

      {(waitingN > 0 || showRequests) && (
        <div className={`card dr-banner ${waitingN ? 'waiting' : ''}`}>
          <button className="linkish card-head" style={{ width: '100%' }} onClick={() => setShowRequests(s => !s)} aria-expanded={showRequests}>
            <h2>{showRequests ? '▾' : '▸'} Document requests waiting ({waitingN})</h2>
            <p>cases asked for more documents than the investigation may request on its own: approve or reject each</p>
          </button>
          {showRequests && <div style={{ padding: '0 16px 14px' }}><DocRequests runId={runId} req={req} verdictNow={verdictNow} onSpent={onSpent} onOpenCase={setOpenCase} /></div>}
        </div>
      )}
      {waitingN === 0 && !showRequests && (req.data?.requests.length ?? 0) > 0 && <button className="linkish tl-small" onClick={() => setShowRequests(true)}>Document requests: none waiting · show history</button>}

      {(accused.length > 0 || toAccuse.length > 0) && (
        <div className="scoreboard">
          <Score cls="ok" n={correct.length} label="accused · confirmed correct" names={correct} onOpen={setOpenCase} />
          <Score cls="bad" n={wrong.length} label="accused · wrong" names={wrong} onOpen={setOpenCase} />
          {pending.length > 0 && <Score cls="" n={pending.length} label="accused · result pending" names={pending} onOpen={setOpenCase} />}
          <Score cls="todo" n={toAccuse.length} label="suggested · not yet accused" names={toAccuse} onOpen={setOpenCase} />
          {team && <div className="sb team"><b>{team.confirmed}<small> / {team.people_to_find}</small></b><span>people the team has found so far (all runs)</span></div>}
        </div>
      )}

      {toAccuse.length > 0 && <Section title={running ? 'Ready to accuse · found so far' : 'Ready to accuse'} hint={running ? 'the run is still checking other leads; new findings appear here' : 'they acted and the money is tied to them, both shown by documents. Open one to review and send.'}>
        {toAccuse.map(c => <CaseCard key={c.case_id} c={c} origin={origins[`${c.lead_type}:${c.lead_id}`]} onOpen={() => setOpenCase(c.case_id)} />)}
      </Section>}

      {toJudge.length > 0 && <Section title="Needs your judgement" hint="something is off, but the evidence is not enough to accuse yet: each says why and what to check">
        {toJudge.map(c => <CaseCard key={c.case_id} c={c} origin={origins[`${c.lead_type}:${c.lead_id}`]} onOpen={() => setOpenCase(c.case_id)} />)}
      </Section>}

      {unfinished.length > 0 && <Section title="Needs more documents" hint="the lead ran out of units or allowed entries while the AI still wanted documents; a follow-up pass revisits them, or approve their requests above">
        {unfinished.map(c => <CaseCard key={c.case_id} c={c} origin={origins[`${c.lead_type}:${c.lead_id}`]} onOpen={() => setOpenCase(c.case_id)} />)}
      </Section>}

      {accused.length > 0 && <Section title="Already accused" hint="the result the organisers returned for each accusation">
        {accused.map(c => <CaseCard key={c.case_id} c={c} origin={origins[`${c.lead_type}:${c.lead_id}`]} onOpen={() => setOpenCase(c.case_id)} />)}
      </Section>}

      {dismissed.length > 0 && (
        <div className="card">
          <button className="linkish card-head" style={{ width: '100%' }} onClick={() => setShowDismissed(s => !s)}>
            <h2>{showDismissed ? '▾' : '▸'} Dismissed leads ({dismissed.length})</h2><p>the documents explain them{showDismissed && Object.keys(warnings).length ? ` · ${dismissed.filter(c => warnings[c.case_id]).length} with a soft warning, listed first` : ''}</p>
          </button>
          {showDismissed && <div className="rowlist" style={{ padding: '0 16px 12px' }}>
            {[...dismissed].sort((a, b) => Number(!!warnings[b.case_id]) - Number(!!warnings[a.case_id])).map(c => <button key={c.case_id} className={`row ${warnings[c.case_id] ? 'warned' : ''}`} onClick={() => setOpenCase(c.case_id)}>
              <span><b>{c.lead_name}</b><div className="meta">{c.lead_type === 'person' ? 'person' : 'supplier / payee'}</div>
                {warnings[c.case_id]?.map((w, i) => <span key={i} className="warnbadge" title="a soft warning in the paperwork: worth a second look">⚠ {w}</span>)}</span>
              <span className="meta">{c.reason}</span><span className="muted">›</span>
            </button>)}
          </div>}
        </div>
      )}

    </div>
  )
}

function Section({ title, hint, children }: { title: string; hint: string; children: React.ReactNode }) {
  return <div className="section"><div className="section-head"><h2>{title}</h2><p className="muted">{hint}</p></div><div className="cases">{children}</div></div>
}

function CaseCard({ c, onOpen, origin }: { c: Case; onOpen: () => void; origin?: LeadOrigin }) {
  const a = c.assessment
  const why = originText(origin, a as unknown as Record<string, unknown>)
  const headline = a.headline || a.reasoning
  return (
    <button className={`card casecard ${c.accused === 1 ? 'right' : c.accused === 0 ? 'wrong' : c.verdict}`} onClick={onOpen}>
      <div className="cc-top">
        <div>
          <div className="cc-name">{c.person_name || c.lead_name} {c.accused != null && <span className={`tag ${c.accused === 1 ? 'ok' : c.accused === 0 ? 'bad' : ''}`}>{c.accused === 1 ? 'accused · confirmed correct' : c.accused === 0 ? 'accused · wrong' : 'accused · result pending'}</span>}</div>
          <div className="muted cc-sub">{c.title}{c.title && ' · '}via {c.lead_type === 'person' ? 'person' : 'supplier/payee'} lead {c.lead_name}</div>
        </div>
        <span className={`sev ${c.verdict === 'suggested' ? 'high' : c.verdict === 'unfinished' ? 'low' : 'med'}`}>{c.verdict === 'suggested' ? 'passes the gate' : c.verdict === 'unfinished' ? 'needs more documents' : 'fails the gate'}</span>
      </div>
      <p className="cc-headline clamp">{headline}</p>
      {why && <p className="cc-origin tl-small"><span className="tag">{origin?.branches.find(b => b.endsWith('actor')) ?? 'Pattern actor'}</span> {why}</p>}
      {c.verdict === 'review' && c.accused == null && (() => {
        const n = nextStep(c.reason, c.assessment as unknown as Record<string, unknown>)
        return <div className="cc-next"><p><b>Why not yet:</b> {c.reason}</p><p><b>Check next:</b> {n.check}{n.entries.length ? ` Suggested entries: ${n.entries.join(', ')}.` : ''}</p></div>
      })()}
      <div className="cc-actions">
        <GatePills g={gate(a as Parameters<typeof gate>[0], c.verdict)} />
        <span className="spacer" /><span className="open-case">Open case →</span>
      </div>
    </button>
  )
}

function Score({ cls, n, label, names, onOpen }: { cls: string; n: number; label: string; names: Case[]; onOpen: (id: string) => void }) {
  return (
    <div className={`sb ${cls}`}>
      <b>{n}</b><span>{label}</span>
      {names.length > 0 && <div className="sb-names">{names.map(c => <button key={c.case_id} className="linkish" onClick={() => onOpen(c.case_id)}>{c.person_name || c.lead_name}</button>)}</div>}
    </div>
  )
}
