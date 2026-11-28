import { useCallback, useEffect, useState } from 'react'
import { get, post } from './api'

type Gate = { scheme_kind?: string; run_id: string; case_id: string; verdict: string; reason: string; acted: boolean; money: boolean; trial: string | null; trial_reason: string; refuted: number; tested: number | null }
type Alt = { person_id: string; name: string; did: string[]; entries: string[]; gate?: Gate }
type Acc = {
  accusation_id: string; run_id: string; person_id: string; name: string; transaction_ids: string[]; document_ids: string[]; reasoning: string
  correct: number | null; sent_at: string; withdrawn: boolean; sent_by: string; signed_off_by: string; events: { event: string; by: string; reason: string; at: string }[]
  gate?: Gate; alternatives: Alt[]; conflicts: string[]; branches: string[]
}
type Register = { dataset: string; total: number; offset: number; accusations: Acc[]; freeze_at: string; sync_error: string }
type QItem = { case_id: string; name: string; reason: string }
type Portfolio = {
  dataset: string; accusations: number; by_branch: { branch: string; count: number; names: string[] }[]; concentration_warning: string
  units: number; people_found: number; units_per_person: number | null; freeze_at: string
  queue: { suggested_not_sent: QItem[]; needs_judgement: QItem[]; weakened: (Gate & { person_id: string; name: string; correct: number | null })[] }
}

const PAGE = 20

/** Review before and during the Final, where the organisers give no feedback. */
export default function Review({ runId, onOpenCase }: { runId: string; onOpenCase: (caseId: string, runId?: string) => void }) {
  const [p, setP] = useState<Portfolio | null>(null)
  const [reg, setReg] = useState<Register | null>(null)
  const [offset, setOffset] = useState(0)
  const [busy, setBusy] = useState(false)
  const [withdraw, setWithdraw] = useState<Acc | null>(null)
  const [err, setErr] = useState('')
  const loadReg = useCallback((sync = false) => {
    setBusy(true)
    return get<Register>(`/api/accusations/register?offset=${offset}&limit=${PAGE}${sync ? '&sync=true' : ''}`).then(setReg).catch(e => setErr(String(e))).finally(() => setBusy(false))
  }, [offset])
  useEffect(() => { get<Portfolio>(`/api/runs/${runId}/portfolio`).then(setP).catch(e => setErr(String(e))) }, [runId])
  useEffect(() => { loadReg() }, [loadReg])
  const final = (reg?.dataset ?? p?.dataset) === 'final'
  const freeze = reg?.freeze_at || p?.freeze_at

  return (
    <div className="ledger review">
      <div className="guide-head"><div><h1>Review</h1>
        <p className="muted" style={{ margin: '2px 0 0' }}>Every accusation we sent, whether it still holds, what else could explain it, and what is left to decide.</p></div></div>
      {err && <div className="notice">{err}</div>}
      <div className="notice freeze"><b>Freeze time.</b>&nbsp;{freeze ? <>Accusations freeze at <b>{freeze}</b>: send, sign off and withdraw before then.</>
        : <>Nothing can be sent or withdrawn after the freeze the organisers announce. {final ? 'Note it here (FINAL_FREEZE_AT) so everyone sees it.' : 'In the Final there is no feedback: review here before sending.'}</>}</div>

      {p && <>
        <div className="kpis">
          <div className="kpi"><b>{p.accusations}</b><span>accusations active</span></div>
          <div className="kpi"><b>{p.people_found}</b><span>{p.dataset === 'practice' ? 'confirmed correct' : 'people accused'}</span></div>
          <div className="kpi"><b>{p.units}</b><span>units in this run</span></div>
          <div className="kpi"><b>{p.units_per_person ?? '–'}</b><span>units per person found</span></div>
          <div className="kpi hl"><b>{p.queue.suggested_not_sent.length + p.queue.needs_judgement.length + p.queue.weakened.length}</b><span>items to review</span></div>
        </div>

        <div className="cp-two">
          <div className="card">
            <h3>Accusations by kind of fraud</h3>
            {p.concentration_warning && <div className="notice" style={{ marginBottom: 8 }}><b>Concentrated:</b>&nbsp;{p.concentration_warning}</div>}
            <div className="branchbars">{p.by_branch.map(b => (
              <div key={b.branch} className="bb-row"><span className="bb-name">{b.branch}</span>
                <span className="bb-bar"><i style={{ width: `${(b.count / Math.max(1, p.accusations)) * 100}%` }} /></span><b>{b.count}</b>
                <span className="tl-small muted bb-names">{[...new Set(b.names)].join(', ')}</span></div>))}
              {!p.by_branch.length && <p className="muted tl-small">No accusations yet.</p>}</div>
          </div>
          <div className="card">
            <h3>Review queue</h3>
            <Queue title="Suggested, not sent" hint="passed the gate: review and send" items={p.queue.suggested_not_sent} onOpen={id => onOpenCase(id)} />
            <Queue title="Needs your judgement" hint="something is off, the evidence is not enough" items={p.queue.needs_judgement} onOpen={id => onOpenCase(id)} />
            <div className="queue"><b>Accused, but the evidence weakened</b> <span className="muted tl-small">· the latest case no longer passes the gate</span>
              {p.queue.weakened.length ? <ul>{p.queue.weakened.map(w => <li key={w.person_id}>
                <button className="linkish" onClick={() => onOpenCase(w.case_id, w.run_id)}><b>{w.name}</b></button>
                {w.correct === 1 && <span className="tag ok">confirmed correct</span>}{w.correct === 0 && <span className="tag bad">wrong</span>}
                <span className="muted tl-small"> · {w.trial === 'review' && w.trial_reason ? `trial: ${w.trial_reason}` : w.reason}</span></li>)}</ul>
                : <p className="muted tl-small">None.</p>}</div>
          </div>
        </div>
      </>}

      <div className="card tablecard">
        <div className="card-head reg-head">
          <div><h2>Accusation register ({reg?.total ?? '…'})</h2><p>who sent each one and when, whether it still passes the gate, others who acted on the same entries, and conflicts</p></div>
          <button className="btn" disabled={busy} onClick={() => loadReg(true)} title="fetch the organisers' list of our accusations (free)">{busy ? 'Syncing…' : 'Sync with the organisers'}</button>
        </div>
        {reg?.sync_error && <div className="notice" style={{ margin: '0 16px 10px' }}>Sync failed: {reg.sync_error}</div>}
        <div className="register">
          {reg?.accusations.map(a => <AccCard key={a.accusation_id} a={a} final={final} onOpenCase={onOpenCase} onWithdraw={() => setWithdraw(a)} />)}
          {reg && !reg.accusations.length && <p className="muted" style={{ padding: 16 }}>No accusations recorded yet.</p>}
        </div>
        {reg && reg.total > PAGE && <div className="pager">
          <button className="btn" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>← Newer</button>
          <span className="muted tl-small">{offset + 1}–{Math.min(reg.total, offset + PAGE)} of {reg.total}</span>
          <button className="btn" disabled={offset + PAGE >= reg.total} onClick={() => setOffset(offset + PAGE)}>Older →</button>
        </div>}
      </div>
      {withdraw && <WithdrawDialog a={withdraw} onClose={() => setWithdraw(null)} onDone={() => { setWithdraw(null); loadReg() }} />}
    </div>
  )
}

function Queue({ title, hint, items, onOpen }: { title: string; hint: string; items: QItem[]; onOpen: (id: string) => void }) {
  return (
    <div className="queue"><b>{title}</b> <span className="muted tl-small">· {hint}</span>
      {items.length ? <ul>{items.slice(0, 8).map(q => <li key={q.case_id}><button className="linkish" onClick={() => onOpen(q.case_id)}><b>{q.name}</b></button> <span className="muted tl-small">· {q.reason}</span></li>)}
        {items.length > 8 && <li className="muted tl-small">+{items.length - 8} more in the report</li>}</ul> : <p className="muted tl-small">None.</p>}
    </div>
  )
}

function GateLine({ g }: { g?: Gate }) {
  if (!g) return <span className="muted tl-small">no case on file</span>
  return (
    <span className="pills gate">
      <span className={`pill ${g.acted ? 'yes' : 'no'}`}>{g.acted ? '✓' : '✕'} acted</span>
      <span className={`pill ${g.money ? 'yes' : 'no'}`}>{g.money ? '✓' : '✕'} {g.scheme_kind === 'books_misstated' ? 'motive' : 'money'}</span>
      {g.tested != null && <span className={`pill ${g.refuted === g.tested ? 'yes' : 'no'}`}>{g.refuted}/{g.tested} refuted</span>}
      <span className={`sev ${g.verdict === 'suggested' ? 'high' : g.verdict === 'review' ? 'med' : 'low'}`}>{g.verdict === 'suggested' ? 'passes' : g.verdict === 'review' ? 'review' : g.verdict}</span>
    </span>
  )
}

function AccCard({ a, final, onOpenCase, onWithdraw }: { a: Acc; final: boolean; onOpenCase: (id: string, run?: string) => void; onWithdraw: () => void }) {
  const [open, setOpen] = useState(false)
  const status = a.withdrawn ? ['low', 'withdrawn'] : a.correct === 1 ? ['ok', 'confirmed correct'] : a.correct === 0 ? ['bad', 'wrong'] : ['', final ? 'no feedback in the Final' : 'result pending']
  const weak = a.gate && (a.gate.verdict !== 'suggested' || a.gate.trial === 'review')
  return (
    <div className={`acc ${a.withdrawn ? 'withdrawn' : ''} ${weak && !a.withdrawn ? 'weak' : ''}`}>
      <div className="acc-top">
        <div><b>{a.name}</b> <span className={`tag ${status[0]}`}>{status[1]}</span>
          <div className="muted tl-small">sent {String(a.sent_at).slice(0, 16)}{a.sent_by ? ` by ${a.sent_by}` : ''}{a.signed_off_by ? ` · signed off by ${a.signed_off_by}` : ''} · run {a.run_id}{a.branches.length ? ` · ${a.branches.join(', ')}` : ''}</div></div>
        <GateLine g={a.gate} />
      </div>
      {a.conflicts.map((c, i) => <p key={i} className="tl-small flagtext">⚠ {c}</p>)}
      {weak && !a.withdrawn && <p className="tl-small medtext">The latest case for this person no longer passes the gate: {a.gate!.trial === 'review' && a.gate!.trial_reason ? a.gate!.trial_reason : a.gate!.reason}</p>}
      <div className="acc-actions">
        <button className="linkish tl-small" onClick={() => setOpen(o => !o)}>{open ? '▾' : '▸'} Alternatives ({a.alternatives.length}) and details</button>
        {a.gate && <button className="linkish tl-small" onClick={() => onOpenCase(a.gate!.case_id, a.gate!.run_id)}>Open the case →</button>}
        <span className="spacer" />
        {final && !a.withdrawn && <button className="btn" onClick={onWithdraw}>Withdraw…</button>}
      </div>
      {open && <div className="acc-body">
        <p className="tl-small"><b>Others who acted on the same entries:</b></p>
        {a.alternatives.length ? <ul className="why">{a.alternatives.map(o => <li key={o.person_id}><b>{o.name}</b> <span className="muted">· {o.did.join(', ')} on {o.entries.join(', ')}</span> <GateLine g={o.gate} /></li>)}</ul>
          : <p className="tl-small muted">Nobody else keyed, approved or is named in the hard links of these entries.</p>}
        <p className="tl-small"><b>Entries:</b> {a.transaction_ids.join(', ')} · <b>documents:</b> {a.document_ids.length}</p>
        <details className="fullreason"><summary>Reasoning as sent</summary><p>{a.reasoning}</p></details>
        {a.events.length > 0 && <p className="tl-small muted">History: {a.events.map(e => `${e.event} by ${e.by} ${String(e.at).slice(0, 16)}${e.reason ? ` (${e.reason})` : ''}`).join(' · ')}</p>}
      </div>}
    </div>
  )
}

function WithdrawDialog({ a, onClose, onDone }: { a: Acc; onClose: () => void; onDone: () => void }) {
  const [by, setBy] = useState('')
  const [reason, setReason] = useState('')
  const [ok, setOk] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  async function go() {
    setBusy(true); setErr('')
    try { await post(`/api/accusations/${encodeURIComponent(a.accusation_id)}/withdraw`, { by, reason, confirm: true }); onDone() } catch (e) { setErr(String(e)) } finally { setBusy(false) }
  }
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <div className="dialog" role="dialog" aria-label="Withdraw accusation">
        <div className="drawer-head"><h3 style={{ fontFamily: 'inherit' }}>Withdraw the accusation of {a.name}</h3><button className="x" onClick={onClose} aria-label="Close">×</button></div>
        <div className="drawer-body">
          <div className="notice danger"><div><b>This goes to the organisers.</b> The accusation is withdrawn at once; sending it again later counts as a new accusation.</div></div>
          <label className="field">Your name<input className="search" value={by} onChange={e => setBy(e.target.value)} /></label>
          <label className="field">Why (at least 20 characters, kept in the register)<textarea rows={3} value={reason} onChange={e => setReason(e.target.value)} /></label>
          {err && <div className="notice">{err}</div>}
          <label className="confirm"><input type="checkbox" checked={ok} onChange={e => setOk(e.target.checked)} /> I want to withdraw this accusation.</label>
          <div className="tl-buttons"><button className="btn" onClick={onClose}>Cancel</button>
            <button className="btn primary" disabled={!ok || busy || by.trim().length < 2 || reason.trim().length < 20} onClick={go}>{busy ? 'Withdrawing…' : 'Withdraw'}</button></div>
        </div>
      </div>
    </>
  )
}
