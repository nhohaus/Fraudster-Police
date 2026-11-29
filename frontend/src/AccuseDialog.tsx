import { useEffect, useState } from 'react'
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
  // Company records ("rec:<path>") are not documents the API accepts: name them in the reasoning instead.
  const recs = (a.document_ids || []).filter(d => d.startsWith('rec:')).map(d => d.slice(4))
  const [reasoning, setReasoning] = useState(() => {
    const r = a.reasoning || ''
    const missing = recs.filter(x => !r.includes(x))
    return missing.length ? `${r.trimEnd()} Company records cited (records zip): ${missing.join(', ')}.` : r
  })
  const [txs, setTxs] = useState((a.transaction_ids || []).join('\n'))
  const [docs, setDocs] = useState((a.document_ids || []).filter(d => !d.startsWith('rec:')).join('\n'))
  const [checked, setChecked] = useState<string>('')
  const [reviewed, setReviewed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ correct: boolean | null; name: string; recovered?: boolean } | null>(null)
  const [err, setErr] = useState('')
  const [why, setWhy] = useState('')
  // Four eyes (Final): a second, named teammate signs off this exact draft before it can be sent.
  type Signoff = { by: string; reason: string; at: string }
  type Status = { signoff: Signoff | null; required: boolean; freeze_at: string; gate_ok: boolean; gate_why: string }
  const [four, setFour] = useState<Status | null>(null)
  const [sentBy, setSentBy] = useState('')
  const [soName, setSoName] = useState('')
  const [soNote, setSoNote] = useState('')
  const draft = () => ({ person_id: a.responsible_person_id, transaction_ids: txs.split(/\s+/).filter(Boolean), document_ids: docs.split(/\s+/).filter(Boolean), reasoning })
  useEffect(() => {  // the sign-off covers one exact draft: re-check whenever it changes
    const t = setTimeout(() => post<Status>(`/api/runs/${runId}/signoff/status`, draft()).then(setFour)
      .catch(() => setFour({ signoff: null, required: false, freeze_at: '', gate_ok: true, gate_why: '' })), 400)
    return () => clearTimeout(t)
  }, [runId, txs, docs, reasoning])  // draft() reads exactly these
  // Accusing against the gate (a "needs your judgement" case) caused wrong accusations: make it a deliberate act.
  // The server re-checks the gate at send time; the UI asks for the reason whenever either side says it fails.
  const override = verdict !== 'suggested' || (gate ? !gate.passed : false) || (four ? !four.gate_ok : false)
  const overrideOk = !override || why.trim().length >= 30
  const sameName = (x = '', y = '') => x.trim().toLowerCase() === y.trim().toLowerCase()
  async function signoff() {
    setErr('')
    try {
      const so = await post<Signoff>(`/api/runs/${runId}/signoff`, { ...draft(), by: soName, note: soNote })
      setFour(f => f && { ...f, signoff: so })
    } catch (e) { setErr(String(e)) }
  }
  const body = () => ({ ...draft(), sent_by: sentBy, override_reason: override ? why : '' })
  // Say why Send is greyed out, instead of a silent disabled button.
  const blockers = [
    override && !overrideOk && `write why you are overriding the gate (${why.trim().length} of 30 characters)`,
    reasoning.trim().length < 50 && `the reasoning needs at least 50 characters (${reasoning.trim().length} now)`,
    four?.required && !four.signoff && 'a second teammate must record their sign-off',
    four?.required && sentBy.trim().length < 2 && 'enter your name as the sender',
    four?.required && four.signoff && sameName(four.signoff.by, sentBy) && 'the sender must not be the reviewer',
    !reviewed && 'tick “I reviewed the person, entries, documents and reasoning”',
  ].filter(Boolean) as string[]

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
              {result.recovered && <p style={{ margin: '0 0 6px' }}>The connection dropped while sending; the organisers’ list shows it arrived, so it is recorded once.</p>}
              {result.correct === null ? <>Sent. The Final gives no feedback until after the event.</> :
                result.correct ? <><b>Correct.</b> {result.name} is responsible.</> : <><b>Wrong.</b> {result.name} is not responsible (counted as a wrong accusation).</>}
              <div style={{ marginTop: 8 }}><button className="btn" onClick={onSent}>Close</button></div>
            </div>
          ) : (
            <>
              {override && (
                <div className="notice danger">
                  <div>
                    <b>{verdict ? 'This case did not pass the gate.' : 'The investigation has not built a case against this person.'}</b> {(four?.gate_why || reason) && <>The investigation said: “{four?.gate_why || reason}”.</>}
                    {gate && <ul className="gate-fail">
                      <li className={gate.acted ? 'ok' : ''}>{gate.acted ? '✓' : '✕'} a document shows this person acted</li>
                      <li className={gate.money ? 'ok' : ''}>{gate.money ? '✓' : '✕'} a document ties the money to them</li>
                      {gate.tested != null && <li className={gate.refuted === gate.tested ? 'ok' : ''}>{gate.refuted === gate.tested ? '✓' : '✕'} innocent explanations refuted: {gate.refuted} of {gate.tested}</li>}
                    </ul>}
                    <p style={{ margin: '6px 0 0' }}>Earlier accusations made from cases like this were wrong. Send only if you have evidence the investigation missed.</p>
                  </div>
                </div>
              )}
              {recs.length > 0 && <div className="notice"><b>Company records:</b>&nbsp;{recs.join(', ')} cannot be cited as documents, so they are named at the end of the reasoning instead (as the organisers’ API expects).</div>}
              {override && <label className="field">Why you are overriding the gate (required, at least 30 characters; recorded in the register, not sent to the organisers)
                <textarea rows={3} value={why} onChange={e => setWhy(e.target.value)} placeholder="e.g. the registry extract shows the account holder lives at the employee's address" /></label>}
              <div className="notice"><b>Read before sending.</b> Accusations go to the organisers. In the Final, a wrong one counts against us and stays until withdrawn.</div>
              <label className="field">Reasoning (what judges read, 50–4000 characters)<textarea rows={9} value={reasoning} onChange={e => setReasoning(e.target.value)} /></label>
              <div className="field-row">
                <label className="field">Ledger entries (one per line)<textarea rows={5} value={txs} onChange={e => setTxs(e.target.value)} /></label>
                <label className="field">Documents received (one per line, max 20)<textarea rows={5} value={docs} onChange={e => setDocs(e.target.value)} /></label>
              </div>
              {checked && <div className="notice ok">{checked}</div>}
              {err && <div className="notice">{err}</div>}
              {four?.required && (
                <div className="card fourEyes">
                  <b>Four eyes: a second teammate must sign off</b>
                  {four.freeze_at && <p className="tl-small">Accusations freeze at <b>{four.freeze_at}</b>. Leave time for the sign-off.</p>}
                  {!four.freeze_at && <p className="tl-small muted">Check the freeze time the organisers announced: nothing can be sent or withdrawn after it.</p>}
                  {four.signoff ? <p className="tl-small oktext">✓ Signed off by <b>{four.signoff.by}</b> at {String(four.signoff.at).slice(0, 16)}{four.signoff.reason ? `: “${four.signoff.reason}”` : ''}</p> : <>
                    <p className="tl-small">Hand the screen to a teammate. They read the case and the draft, then sign with their own name.</p>
                    <div className="field-row">
                      <label className="field">Reviewer’s name<input className="search" value={soName} onChange={e => setSoName(e.target.value)} /></label>
                      <label className="field">Note (optional)<input className="search" value={soNote} onChange={e => setSoNote(e.target.value)} /></label>
                    </div>
                    <button className="btn" disabled={soName.trim().length < 2} onClick={signoff}>Record sign-off</button>
                  </>}
                  <label className="field">Your name (the person sending)<input className="search" value={sentBy} onChange={e => setSentBy(e.target.value)} /></label>
                  {four.signoff && sameName(four.signoff.by, sentBy) && <p className="tl-small flagtext">The sender and the reviewer must be different people.</p>}
                </div>
              )}
              {!four?.required && <label className="field">Your name (recorded with the accusation)<input className="search" value={sentBy} onChange={e => setSentBy(e.target.value)} /></label>}
              <label className="confirm"><input type="checkbox" checked={reviewed} onChange={e => setReviewed(e.target.checked)} /> I reviewed the person, entries, documents and reasoning.</label>
              {blockers.length > 0 && !busy && <p className="tl-small flagtext">To send: {blockers.join('; ')}.</p>}
              <div className="tl-buttons">
                <button className="btn" onClick={check}>Check</button>
                <button className="btn primary" disabled={blockers.length > 0 || busy} onClick={send}>{busy ? 'Sending…' : override ? 'Send anyway' : 'Send accusation'}</button>
              </div>
            </>
          )}
        </div>
      </div>
    </>
  )
}
