import { useEffect, useState } from 'react'
import AccuseDialog, { type Assessment } from './AccuseDialog'
import { get } from './api'
import EntryDrawer from './EntryPanel'
import { money, sourceLabel } from './format'

type Doc = { document_id: string; filename: string; kind?: string; shows?: { statement: string; red_flag: boolean }[]; cited?: boolean; transaction_id?: string }
type Check = { met: boolean; evidence: string; documents: Doc[] }
type Link = { link_type: string; strength: string; person_hint: string; detail: string; document_ids: string[] }
type Step = {
  transaction_id: string; held: boolean; summary: string; hard_links: Link[]; documents: Doc[]
  ledger: { date: string; source: string; memo: string; amount: number; preparer: string; approver: string } | null
}
export type CaseFile = {
  case_id: string; verdict: 'suggested' | 'review' | 'dismissed'; reason: string; confidence: number
  person: { person_id: string; name: string; title?: string; department?: string }
  headline: string
  lead: { type: string; id: string; name: string; also_via: string[]; why_flagged: { rule: string; title: string; weight: number; innocent: string; hits: number }[] }
  checks: { knowledge: Check; money_link: Check; concealment: Check }
  money_link_from_document: string
  bystanders: { name: string; why_not: string }[]
  trail: Step[]
  draft: { person_id: string; reasoning: string; transaction_ids: string[]; document_ids: string[] }
  accused: { run_id: string; correct: number | null } | null
  assessment: Assessment
}

const verdictLabel = { suggested: 'Suggested accusation', review: 'Needs your judgement', dismissed: 'Dismissed' }
const linkLabel: Record<string, string> = {
  BANK_DETAILS_CHANGED_BY: 'changed the bank details', SUPPLIER_BANK_CHANGED: 'changed the supplier’s bank details',
  RECORD_CREATED_BY: 'created the record', ACCOUNT_FIRST_PAID_FOR_OTHER: 'the account was first used for their own pay',
  HOLDER_IS_OTHER_STAFF: 'the account belongs to a staff member', HOLDER_IS_HOUSEHOLD: 'the account belongs to their household',
  HOLDER_AT_STAFF_ADDRESS: 'the account is at a staff address', OWNER_IS_STAFF: 'a staff member owns the company',
  OWNER_IS_HOUSEHOLD: 'their household owns the company', CLAIM_EXCEEDS_RECEIPT: 'claimed more than the receipt',
  SUPPLIER_ONBOARDED_BY: 'brought in the supplier', REQUESTED_AND_ACCEPTED: 'requested and accepted the goods themselves',
  LEAVER_REACTIVATED_BY: 'reactivated a leaver',
}
const pretty = (k = '') => (k ? k.replace(/_/g, ' ').replace(/^./, m => m.toUpperCase()) : '')
const kindIcon = (k = '') => (k.includes('bank') || k.includes('payment') || k.includes('wire') ? '€' : k.includes('history') || k.includes('change') ? '↺'
  : k.includes('registry') || k.includes('holder') || k.includes('personnel') || k.includes('payee') ? '👤' : '📄')

export default function CaseView({ runId, caseId, onBack, onSpent }: { runId: string; caseId: string; onBack: () => void; onSpent: () => void }) {
  const [c, setC] = useState<CaseFile | null>(null)
  const [err, setErr] = useState('')
  const [doc, setDoc] = useState<Doc | null>(null)
  const [entry, setEntry] = useState<string | null>(null)
  const [accuse, setAccuse] = useState(false)
  const [openStep, setOpenStep] = useState<Record<string, boolean>>({})

  useEffect(() => {
    setC(null)
    get<CaseFile>(`/api/runs/${runId}/cases/${encodeURIComponent(caseId)}`).then(x => {
      setC(x); setOpenStep(Object.fromEntries(x.trail.filter(s => s.held).slice(0, 2).map(s => [s.transaction_id, true])))
    }).catch(e => setErr(String(e)))
  }, [runId, caseId])

  if (err) return <div className="ledger"><button className="linkish" onClick={onBack}>← Back to the report</button><div className="notice">{err}</div></div>
  if (!c) return <div className="ledger"><button className="linkish" onClick={onBack}>← Back to the report</button><p className="muted">Opening the case… (writing a short summary the first time)</p></div>

  const checks: [string, string, Check][] = [
    ['Did they act?', 'requested, approved, changed or created something themselves', c.checks.knowledge],
    ['Is the money tied to them?', 'an account, address or company of theirs, or a record they made', c.checks.money_link],
    ['Did they hide it?', 'controls bypassed, interest not declared, records altered', c.checks.concealment],
  ]

  return (
    <div className="ledger casepage">
      <button className="linkish back" onClick={onBack}>← Back to the report</button>

      <header className="cp-head">
        <div className="cp-badges">
          <span className={`sev ${c.verdict === 'suggested' ? 'high' : c.verdict === 'review' ? 'med' : 'low'}`}>{verdictLabel[c.verdict]}</span>
          {c.accused && <span className={`tag ${c.accused.correct === 1 ? 'ok' : ''}`}>
            {c.accused.correct === 1 ? 'Accused · confirmed correct' : c.accused.correct === 0 ? 'Accused · wrong' : 'Accused · result pending'}</span>}
        </div>
        <div className="cp-title">
          <div>
            <h1>{c.person.name || c.lead.name}</h1>
            <div className="muted">{[c.person.title, c.person.department].filter(Boolean).join(' · ')}</div>
          </div>
          <div className="conf big"><div className="conf-bar"><i style={{ width: `${Math.round(c.confidence * 100)}%` }} /></div><span>{Math.round(c.confidence * 100)}% confident</span></div>
        </div>
        <p className="cp-headline">{c.headline}</p>
        {c.verdict === 'review' && <div className="notice"><b>Why not an accusation yet:</b> {c.reason}</div>}
      </header>

      <section className="cp-section">
        <h2>The case in three questions</h2>
        <div className="cp-checks">
          {checks.map(([q, hint, k]) => (
            <div key={q} className={`card cp-check ${k.met ? 'yes' : 'no'}`}>
              <div className="cp-q"><span className="mark">{k.met ? '✓' : '✕'}</span><b>{q}</b></div>
              <p className="muted tl-small">{hint}</p>
              <p className="cp-ev">{k.evidence || 'Nothing in the documents.'}</p>
              <div className="docchips">{k.documents.map(d => <button key={d.document_id} className="docchip" onClick={() => setDoc(d)} title={d.document_id}>
                <span>{kindIcon(d.kind)}</span>{pretty(d.kind) || d.filename}</button>)}</div>
            </div>
          ))}
        </div>
        {c.money_link_from_document && <p className="tl-small muted">Money link taken from a document: {c.money_link_from_document}</p>}
      </section>

      <section className="cp-section">
        <h2>How we got here</h2>
        <ol className="trail">
          <li className="tr-step">
            <div className="tr-dot">1</div>
            <div className="card tr-card">
              <div className="tr-title"><b>Flagged in the ledger</b> <span className="muted">· {c.lead.type === 'person' ? 'person' : 'supplier / payee'} lead {c.lead.name}{c.lead.also_via.length ? `, also via ${c.lead.also_via.join(', ')}` : ''}</span></div>
              <ul className="why">{c.lead.why_flagged.map(w => <li key={w.rule}><b>{w.title}</b> <span className="muted">· {w.hits} entr{w.hits === 1 ? 'y' : 'ies'} · innocent if: {w.innocent.toLowerCase()}</span></li>)}</ul>
            </div>
          </li>
          {c.trail.map((s, i) => {
            const open = openStep[s.transaction_id]
            return (
              <li key={s.transaction_id} className="tr-step">
                <div className="tr-dot">{i + 2}</div>
                <div className={`card tr-card ${s.held ? '' : 'dim'}`}>
                  <button className="tr-title linkish" onClick={() => setOpenStep(o => ({ ...o, [s.transaction_id]: !open }))}>
                    <b>{s.held ? 'Requested the paperwork for' : 'Not requested:'} {s.ledger ? sourceLabel(s.ledger.source).toLowerCase() : 'entry'}</b>
                    <span className="muted"> · {s.transaction_id}{s.ledger ? ` · ${s.ledger.date} · ${money(s.ledger.amount)}` : ''}</span>
                    <span className="chev" style={{ marginLeft: 'auto' }}>{open ? '▾' : '▸'}</span>
                  </button>
                  {s.ledger && <p className="tl-small muted">{s.ledger.memo} · keyed by {s.ledger.preparer || '—'}{s.ledger.approver ? `, approved by ${s.ledger.approver}` : ''}</p>}
                  {s.summary && <p className="tr-summary">{s.summary}</p>}
                  {s.hard_links.map((l, j) => (
                    <div key={j} className={`hardlink ${l.strength}`}>
                      <b>{l.strength === 'hard' ? 'Hard link' : 'Soft link'}:</b> {l.person_hint || 'someone'} {linkLabel[l.link_type] ?? l.link_type.toLowerCase().replace(/_/g, ' ')}
                      <span className="muted"> · {l.detail}</span>
                    </div>
                  ))}
                  {open && (
                    <div className="docs-list">
                      {s.documents.map(d => (
                        <button key={d.document_id} className={`docrow ${d.cited ? 'cited' : ''}`} onClick={() => setDoc({ ...d, transaction_id: s.transaction_id })}>
                          <span className="ic">{kindIcon(d.kind)}</span>
                          <span className="dr-main"><span className="dr-title"><b>{pretty(d.kind) || d.filename}</b>{d.cited && <span className="tag ok">cited in the accusation</span>}</span>
                            {(d.shows ?? []).slice(0, 2).map((x, k) => <span key={k} className={`dr-shows ${x.red_flag ? 'flag' : ''}`}>{x.statement}</span>)}</span>
                        </button>
                      ))}
                      <button className="linkish muted tl-small" onClick={() => setEntry(s.transaction_id)}>See the ledger lines of {s.transaction_id}</button>
                    </div>
                  )}
                </div>
              </li>
            )
          })}
          <li className="tr-step">
            <div className="tr-dot">✓</div>
            <div className="card tr-card">
              <div className="tr-title"><b>Conclusion</b> <span className="muted">· {verdictLabel[c.verdict]}</span></div>
              {c.bystanders.length > 0 && <>
                <p className="tl-small"><b>Not to blame:</b></p>
                <ul className="why">{c.bystanders.map(b => <li key={b.name}><b>{b.name}</b> <span className="muted">· {b.why_not}</span></li>)}</ul>
              </>}
              <details className="fullreason"><summary>Full reasoning (what the judges would read)</summary><p>{c.draft.reasoning}</p></details>
            </div>
          </li>
        </ol>
      </section>

      {c.person.person_id && c.verdict !== 'dismissed' && (
        <div className="card cp-accuse">
          <div><b>{c.accused ? 'Already accused' : 'Ready to decide?'}</b>
            <p className="muted tl-small">The draft cites {c.draft.transaction_ids.length} entries and {c.draft.document_ids.length} documents. You can edit everything before sending; nothing is sent automatically.</p></div>
          <button className={`btn ${c.verdict === 'suggested' && !c.accused ? 'primary' : ''} big`} onClick={() => setAccuse(true)}>Review the accusation…</button>
        </div>
      )}

      {doc && <DocViewer d={doc} onClose={() => setDoc(null)} />}
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={onSpent} />}
      {accuse && <AccuseDialog a={{ ...c.assessment, ...c.draft, responsible_person_id: c.person.person_id, responsible_name: c.person.name }}
        runId={runId} onClose={() => setAccuse(false)} onSent={() => { setAccuse(false); onSpent() }} />}
    </div>
  )
}

function DocViewer({ d, onClose }: { d: Doc; onClose: () => void }) {
  const [text, setText] = useState<{ text: string | null; filename: string; kind: string } | null>(null)
  useEffect(() => { get<{ text: string | null; filename: string; kind: string }>(`/api/documents/${d.document_id}/text`).then(setText).catch(() => setText({ text: null, filename: d.filename, kind: '' })) }, [d.document_id, d.filename])
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label={d.filename}>
        <div className="drawer-head"><h3 style={{ fontFamily: 'inherit' }}>{kindIcon(d.kind)} {pretty(d.kind) || d.filename}</h3><button className="x" onClick={onClose} aria-label="Close">×</button></div>
        <div className="drawer-body">
          <p className="muted tl-small">{d.filename} · {d.document_id}{d.transaction_id ? ` · behind ${d.transaction_id}` : ''}</p>
          {!!d.shows?.length && <div className="summary"><b>What this document shows</b><ul className="why">{d.shows.map((x, i) => <li key={i} className={x.red_flag ? 'flagtext' : ''}>{x.statement}</li>)}</ul></div>}
          {text === null ? <p className="muted">Loading…</p> : text.text
            ? <pre className="doctext">{text.text}</pre>
            : <p className="muted">This document is a PDF or image. Open the original to read it.</p>}
          <a className="btn" href={`/api/documents/${d.document_id}`} target="_blank" rel="noreferrer">Download the original</a>
        </div>
      </aside>
    </>
  )
}
