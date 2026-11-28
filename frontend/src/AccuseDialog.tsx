import { useState } from 'react'
import { post } from './api'
import type { Gate } from './caseInsights'

type Criterion = { met: boolean; evidence: string; document_ids: string[] }
export type Assessment = {
  responsible_name: string; responsible_person_id: string; title?: string; confidence: number
  knowledge: Criterion; benefit: Criterion; concealment: Criterion
  bystanders: { name: string; why_not: string }[]
  transaction_ids: string[]; document_ids: string[]; reasoning: string
  recommendation: 'accuse' | 'request_more' | 'drop'; next_entries: string[]; summary: string; also_via?: string[]
}

/** Review an AI-drafted accusation: everything editable, server-side check, explicit confirmation to send. */
export default function AccuseDialog({ a, runId, onClose, onSent, verdict = 'suggested', reason = '', gate }: {
  a: Assessment; runId: string; onClose: () => void; onSent: () => void; verdict?: string; reason?: string; gate?: Gate
}) {
  // Accusing against the gate (a "needs your judgement" case) caused wrong accusations: make it a deliberate act.
  const override = verdict !== 'suggested' || (gate ? !gate.passed : false)
  const [why, setWhy] = useState('')
  const overrideOk = !override || why.trim().length >= 30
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
              {override && (
                <div className="notice danger">
                  <div>
                    <b>This case did not pass the gate.</b> {reason && <>The investigation said: “{reason}”.</>}
                    {gate && <ul className="gate-fail">
                      <li className={gate.acted ? 'ok' : ''}>{gate.acted ? '✓' : '✕'} a document shows this person acted</li>
                      <li className={gate.money ? 'ok' : ''}>{gate.money ? '✓' : '✕'} a document ties the money to them</li>
                      {gate.tested != null && <li className={gate.refuted === gate.tested ? 'ok' : ''}>{gate.refuted === gate.tested ? '✓' : '✕'} innocent explanations refuted: {gate.refuted} of {gate.tested}</li>}
                    </ul>}
                    <p style={{ margin: '6px 0 0' }}>Earlier accusations made from cases like this were wrong. Send only if you have evidence the investigation missed.</p>
                  </div>
                </div>
              )}
              {override && <label className="field">Why you are overriding the gate (required, at least 30 characters; stays with you, not sent)
                <textarea rows={3} value={why} onChange={e => setWhy(e.target.value)} placeholder="e.g. the registry extract shows the account holder lives at the employee's address" /></label>}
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
                <button className="btn primary" disabled={!reviewed || busy || reasoning.trim().length < 50 || !overrideOk} onClick={send}>{busy ? 'Sending…' : override ? 'Send anyway' : 'Send accusation'}</button>
              </div>
            </>
          )}
        </div>
      </div>
    </>
  )
}
