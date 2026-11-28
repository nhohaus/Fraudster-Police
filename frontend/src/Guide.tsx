import { useCallback, useEffect, useState } from 'react'
import { get, post } from './api'
import EntryDrawer from './EntryPanel'
import type { Run } from './runStore'

type Criterion = { met: boolean; evidence: string; document_ids: string[] }
type Assessment = {
  responsible_name: string; responsible_person_id: string; title?: string; confidence: number
  knowledge: Criterion; benefit: Criterion; concealment: Criterion
  bystanders: { name: string; why_not: string }[]
  transaction_ids: string[]; document_ids: string[]; reasoning: string
  recommendation: 'accuse' | 'request_more' | 'drop'; next_entries: string[]; summary: string
}
type Step = {
  step_id: string; created_at: string; kind: 'request' | 'assess' | 'stop'; status: 'proposed' | 'done' | 'skipped' | 'failed'
  payload: { action: string; lead_type?: string; lead_id?: string; lead_name?: string; transaction_ids?: string[]; rationale?: string; expected_finding?: string; cost?: { run_units: number; real_units: number } }
  result: Partial<Assessment> & { summary?: string; requested?: string[]; documents?: number }
}

const kindLabel = { request: 'Request documents', assess: 'Assess the case', stop: 'Stop' }
const recLabel = { accuse: 'Ready to accuse', request_more: 'Needs more evidence', drop: 'Drop this lead' }

export default function Guide({ run, onSpent }: { run: Run | undefined; onSpent: () => void }) {
  const [steps, setSteps] = useState<Step[]>([])
  const [busy, setBusy] = useState<string>('')
  const [err, setErr] = useState('')
  const [entry, setEntry] = useState<string | null>(null)
  const [accuse, setAccuse] = useState<Assessment | null>(null)
  const [autoSteps, setAutoSteps] = useState(3)
  const runId = run?.run_id ?? 'baseline'

  const load = useCallback(() => get<Step[]>(`/api/runs/${runId}/steps`).then(setSteps).catch(e => setErr(String(e))), [runId])
  useEffect(() => { setSteps([]); load() }, [load])

  async function act(label: string, fn: () => Promise<unknown>) {
    setBusy(label); setErr('')
    try { await fn() } catch (e) { setErr(String(e)) } finally { setBusy(''); load(); onSpent() }
  }

  const budget = run?.unit_budget || 30
  const used = run?.run_units ?? 0
  const pending = steps.find(s => s.status === 'proposed')

  return (
    <div className="ledger guide">
      <div className="guide-head">
        <div>
          <h1>AI-guided investigation</h1>
          <p className="muted" style={{ margin: '2px 0 0' }}>
            Run <b>{run?.name ?? 'Baseline'}</b> · {used} of {budget} run units used{run?.unit_budget ? '' : ' (default budget)'}
          </p>
        </div>
        <div className="guide-actions">
          <button className="btn primary" disabled={!!busy || !!pending} onClick={() => act('Thinking about the next step…', () => post(`/api/runs/${runId}/propose`, {}))}>
            Suggest next step
          </button>
          <span className="autobox">
            <select value={autoSteps} onChange={e => setAutoSteps(Number(e.target.value))} disabled={!!busy}>
              {[2, 3, 5, 10].map(n => <option key={n} value={n}>{n} steps</option>)}
            </select>
            <button className="btn" disabled={!!busy || !!pending} onClick={() => {
              if (confirm(`Let the AI run up to ${autoSteps} steps on its own?\n\nIt may request documents (up to the run's budget of ${budget} units) and assess cases. It never sends an accusation.`))
                act(`Autopilot running up to ${autoSteps} steps… this can take a few minutes`, () => post(`/api/runs/${runId}/autopilot`, { max_steps: autoSteps }))
            }}>Autopilot</button>
          </span>
        </div>
      </div>

      <div className="summary">
        The AI reads the ranked leads and the documents this run holds, then proposes <b>one step at a time</b>: request the
        documents of an entry, assess a case, or stop. You approve or skip each step. Accusations are never sent automatically:
        you review and confirm every one.
      </div>

      {busy && <div className="notice thinking"><span className="spinner" /> {busy}</div>}
      {err && <div className="notice">{err}</div>}

      {steps.length === 0 && !busy && <p className="hint">No steps in this run yet. Click <b>Suggest next step</b> to start.</p>}

      <ol className="timeline">
        {steps.map((s, i) => (
          <li key={s.step_id} className={`tl ${s.status}`}>
            <div className="tl-dot">{i + 1}</div>
            <div className="card tl-card">
              <div className="tl-top">
                <b>{kindLabel[s.kind] ?? s.kind}</b>
                {s.payload.lead_name || s.payload.lead_id ? <span className="muted">· {s.payload.lead_name || s.payload.lead_id}</span> : null}
                <span className={`tag status-${s.status}`}>{s.status}</span>
              </div>
              {s.payload.rationale && <p className="tl-why">{s.payload.rationale}</p>}
              {s.payload.expected_finding && <p className="muted tl-small">Expect: {s.payload.expected_finding}</p>}
              {!!s.payload.transaction_ids?.length && (
                <div className="tl-entries">
                  {s.payload.transaction_ids.map(t => <button key={t} className="tag code clickable" onClick={() => setEntry(t)}>{t}</button>)}
                  {s.payload.cost && <span className="muted tl-small">
                    costs {s.payload.cost.run_units} run unit{s.payload.cost.run_units === 1 ? '' : 's'}, {s.payload.cost.real_units} real
                  </span>}
                </div>
              )}

              {s.status === 'proposed' && (
                <div className="tl-buttons">
                  <button className="btn primary" disabled={!!busy} onClick={() => act(s.kind === 'request' ? 'Requesting and reading the documents…' : 'Assessing the case…', () => post(`/api/runs/${runId}/steps/${s.step_id}/approve`, {}))}>
                    {s.kind === 'request' ? `Approve · ${s.payload.cost?.real_units ? `${s.payload.cost.real_units} real unit${s.payload.cost.real_units === 1 ? '' : 's'}` : 'from cache'}` : s.kind === 'assess' ? 'Approve · free' : 'Accept'}
                  </button>
                  <button className="btn" disabled={!!busy} onClick={() => act('Skipping…', () => post(`/api/runs/${runId}/steps/${s.step_id}/skip`, {}))}>Skip</button>
                </div>
              )}

              {s.status !== 'proposed' && s.kind === 'request' && s.result.summary && <p className="tl-result">{s.result.summary}</p>}
              {s.status === 'failed' && <p className="tl-result warn">{s.result.summary}</p>}
              {s.status === 'done' && s.kind === 'assess' && <AssessmentCard a={s.result as Assessment} onAccuse={setAccuse} onOpen={setEntry} />}
            </div>
          </li>
        ))}
      </ol>

      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={() => { onSpent(); load() }} />}
      {accuse && <AccuseDialog a={accuse} runId={runId} onClose={() => setAccuse(null)} onSent={() => { setAccuse(null); onSpent() }} />}
    </div>
  )
}

function Check({ label, c }: { label: string; c?: Criterion }) {
  if (!c) return null
  return (
    <div className={`crit ${c.met ? 'met' : 'unmet'}`}>
      <span className="mark">{c.met ? '✓' : '–'}</span>
      <span><b>{label}</b> {c.evidence}{c.document_ids?.length ? <span className="muted"> ({c.document_ids.length} doc{c.document_ids.length > 1 ? 's' : ''})</span> : null}</span>
    </div>
  )
}

function AssessmentCard({ a, onAccuse, onOpen }: { a: Assessment; onAccuse: (a: Assessment) => void; onOpen: (t: string) => void }) {
  const met = [a.knowledge, a.benefit, a.concealment].filter(c => c?.met).length
  return (
    <div className="assess">
      <div className="assess-top">
        <div>
          <div className="muted tl-small">Responsible, according to the documents</div>
          <div className="assess-name">{a.responsible_name || 'Nobody identified'} {a.title && <span className="muted">· {a.title}</span>}</div>
        </div>
        <div className="conf">
          <div className="conf-bar"><i style={{ width: `${Math.round((a.confidence || 0) * 100)}%` }} /></div>
          <span>{Math.round((a.confidence || 0) * 100)}% confident</span>
        </div>
        <span className={`sev ${a.recommendation === 'accuse' ? 'high' : a.recommendation === 'drop' ? 'low' : 'med'}`}>{recLabel[a.recommendation] ?? a.recommendation}</span>
      </div>
      <div className="crits">
        <Check label="Knowledge:" c={a.knowledge} />
        <Check label="Benefit:" c={a.benefit} />
        <Check label="Concealment:" c={a.concealment} />
      </div>
      <p className="muted tl-small">{met} of 3 attribution points met. Accuse only with at least 2, each backed by a document.</p>
      {a.recommendation === 'accuse' && !a.benefit?.met && (
        <div className="notice"><b>No money link.</b> No document ties the money to this person. A control breach alone
          (self-approval, override) is how decoys look: find a hard link first (an account, address or company tied to them,
          or a record they created) before accusing.</div>
      )}
      {!!a.bystanders?.length && (
        <div className="tl-small"><b>Not responsible:</b> {a.bystanders.map(b => `${b.name} (${b.why_not})`).join('; ')}</div>
      )}
      {!!a.transaction_ids?.length && (
        <div className="tl-entries">{a.transaction_ids.slice(0, 8).map(t => <button key={t} className="tag code clickable" onClick={() => onOpen(t)}>{t}</button>)}</div>
      )}
      {a.recommendation === 'accuse' && a.responsible_person_id && (
        <div className="tl-buttons"><button className="btn primary" onClick={() => onAccuse(a)}>Review accusation…</button></div>
      )}
    </div>
  )
}

function AccuseDialog({ a, runId, onClose, onSent }: { a: Assessment; runId: string; onClose: () => void; onSent: () => void }) {
  const [reasoning, setReasoning] = useState(a.reasoning || '')
  const [txs, setTxs] = useState((a.transaction_ids || []).join('\n'))
  const [docs, setDocs] = useState((a.document_ids || []).join('\n'))
  const [checked, setChecked] = useState<string>('')
  const [reviewed, setReviewed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ correct: boolean | null; name: string } | null>(null)
  const [err, setErr] = useState('')
  const body = () => ({ person_id: a.responsible_person_id, transaction_ids: txs.split(/\s+/).filter(Boolean), document_ids: docs.split(/\s+/).filter(Boolean), reasoning })

  async function check() {
    setErr(''); setChecked('')
    try { await post(`/api/runs/${runId}/accuse/check`, body()); setChecked('Looks valid: the person, entries and documents pass the checks.') } catch (e) { setErr(String(e)) }
  }
  async function send() {
    setBusy(true); setErr('')
    try { setResult(await post(`/api/runs/${runId}/accuse`, { ...body(), confirm: true })) } catch (e) { setErr(String(e)) } finally { setBusy(false) }
  }

  return (
    <>
      <div className="scrim" onClick={onClose} />
      <div className="dialog" role="dialog" aria-label="Review accusation">
        <div className="drawer-head"><h3 style={{ fontFamily: 'inherit' }}>Accuse {a.responsible_name}</h3><button className="x" onClick={onClose} aria-label="Close">×</button></div>
        <div className="drawer-body">
          {result ? (
            <div className={`notice ${result.correct ? 'ok' : ''}`}>
              {result.correct === null ? <>Sent. The Final gives no feedback until after the event.</> :
                result.correct ? <><b>Correct.</b> {result.name} is responsible.</> : <><b>Wrong.</b> {result.name} is not responsible (counted as a wrong accusation).</>}
              <div style={{ marginTop: 8 }}><button className="btn" onClick={onSent}>Close</button></div>
            </div>
          ) : (
            <>
              <div className="notice"><b>Read before sending.</b> Accusations go to the organisers. In the Final, a wrong one counts against us and stays until withdrawn.</div>
              <label className="field">Reasoning (what judges read, 50–4000 characters)<textarea rows={9} value={reasoning} onChange={e => setReasoning(e.target.value)} /></label>
              <div className="field-row">
                <label className="field">Ledger entries (one per line)<textarea rows={5} value={txs} onChange={e => setTxs(e.target.value)} /></label>
                <label className="field">Documents received (one per line, max 20)<textarea rows={5} value={docs} onChange={e => setDocs(e.target.value)} /></label>
              </div>
              {checked && <div className="notice ok">{checked}</div>}
              {err && <div className="notice">{err}</div>}
              <label className="confirm"><input type="checkbox" checked={reviewed} onChange={e => setReviewed(e.target.checked)} /> I reviewed the person, entries, documents and reasoning.</label>
              <div className="tl-buttons">
                <button className="btn" onClick={check}>Check</button>
                <button className="btn primary" disabled={!reviewed || busy || reasoning.trim().length < 50} onClick={send}>{busy ? 'Sending…' : 'Send accusation'}</button>
              </div>
            </>
          )}
        </div>
      </div>
    </>
  )
}
