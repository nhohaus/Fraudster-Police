import { useEffect, useRef, useState } from 'react'
import AccuseDialog, { type Assessment } from './AccuseDialog'
import ChatPanel from './ChatPanel'
import AccusePerson, { PersonPicker, type PersonRef } from './AccusePerson'
import { get } from './api'
import EntryDrawer from './EntryPanel'
import { money, sourceLabel } from './format'
import { type Check, type Doc, type Step, approvalSetByOther, isBooks, isRecord, recordUrl, docsFor, docIndex, gate, moneyFlow, mockTrial, nextStep, normalizeTrial, roles, story, strength } from './caseInsights'
import { Claim, ForAndAgainst, GatePills, NextCheck, Roles, StoryAndMoney, StrengthBar, kindIcon, pretty } from './CaseSections'
import CasePeople, { usePeople } from './CasePeople'
import CaseMap from './CaseMap'
import { caseSteps } from './caseInsights'

export type CaseFile = {
  case_id: string; verdict: 'suggested' | 'review' | 'dismissed'; reason: string; confidence: number
  person: { person_id: string; name: string; title?: string; department?: string }
  headline: string
  lead: { type: string; id: string; name: string; also_via: string[]; why_flagged: { rule: string; title: string; weight: number; innocent: string; hits: number }[] }
  checks: { knowledge: Check; money_link: Check; concealment: Check }
  money_link_from_document: string
  scheme_kind?: 'money_taken' | 'books_misstated' | 'none'
  motive?: { met: boolean; evidence: string; document_ids?: string[] }
  co_responsible?: string[]
  bystanders: { name: string; why_not: string }[]
  trail: Step[]
  draft: { person_id: string; reasoning: string; transaction_ids: string[]; document_ids: string[] }
  accused: { run_id: string; correct: number | null } | null
  assessment: Assessment & Record<string, unknown>
  trial?: unknown
}

const verdictLabel = { suggested: 'Suggested accusation', review: 'Needs your judgement', dismissed: 'Dismissed' }
const linkLabel: Record<string, string> = {
  BANK_DETAILS_CHANGED_BY: 'changed the bank details', SUPPLIER_BANK_CHANGED: 'changed the supplier’s bank details',
  RECORD_CREATED_BY: 'created the record', ACCOUNT_FIRST_PAID_FOR_OTHER: 'the account was first used for their own pay',
  HOLDER_IS_OTHER_STAFF: 'the account belongs to a staff member', HOLDER_IS_HOUSEHOLD: 'the account belongs to their household',
  HOLDER_AT_STAFF_ADDRESS: 'the account is at a staff address', OWNER_IS_STAFF: 'a staff member owns the company',
  OWNER_IS_HOUSEHOLD: 'their household owns the company', CLAIM_EXCEEDS_RECEIPT: 'claimed more than the receipt',
  SUPPLIER_ONBOARDED_BY: 'brought in the supplier', REQUESTED_AND_ACCEPTED: 'requested and accepted the goods themselves',
  LEAVER_REACTIVATED_BY: 'reactivated a leaver', APPROVAL_SET_BY_OTHER: 'set the approval under someone else’s id',
  ACCOUNT_KEYED_BY: 'keyed the payee bank account', CONTROL_OVERRIDDEN_BY: 'overrode a control',
  INSTRUCTION_BY: 'wrote the instruction in the correspondence', TARGET_MET_BY_LATER_CREDITED: 'the target was met only by entries reversed later',
  TARGET_MISSED_ANYWAY: 'the target was missed anyway', PAYEE_IDENTITY_MISMATCH: 'the payee’s identity does not match the account', DIVERTED_TO_OTHER_HOLDER: 'the money went to another account holder',
  SELF_APPROVAL_RECORDED: 'approved their own entry', CLAIM_SUBMITTED_BY: 'submitted the claim',
}
export default function CaseView({ runId, caseId, onBack, onSpent }: { runId: string; caseId: string; onBack: () => void; onSpent: () => void }) {
  const [c, setC] = useState<CaseFile | null>(null)
  const [err, setErr] = useState('')
  const [doc, setDocState] = useState<{ d: Doc; hl?: string } | null>(null)
  const setDoc = (d: Doc, hl?: string) => isRecord(d.document_id) ? void window.open(recordUrl(d.document_id), '_blank', 'noopener') : setDocState({ d, hl })
  const [entry, setEntry] = useState<string | null>(null)
  const [accuse, setAccuse] = useState(false)
  const [picking, setPicking] = useState(false)
  const [chat, setChat] = useState(false)
  const [picked, setPicked] = useState<PersonRef | null>(null)
  const [openStep, setOpenStep] = useState<Record<string, boolean>>({})
  const peopleData = usePeople(runId, caseId)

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
    isBooks(c)
      ? ['Did they have a motive?', 'a target, bonus or covenant the numbers had to meet', { met: !!c.motive?.met, evidence: c.motive?.evidence ?? '', documents: docsFor(c.motive?.document_ids, docIndex(c)) }]
      : ['Is the money tied to them?', 'an account, address or company of theirs, or a record they made', c.checks.money_link],
    ['Did they hide it?', 'controls bypassed, interest not declared, records altered', c.checks.concealment],
  ]

  const idx = docIndex(c)
  const rawTrial = c.trial ?? c.assessment?.trial ?? (new URLSearchParams(location.search).has('mocktrial') ? mockTrial(c) : null)
  const trial = normalizeTrial(rawTrial)
  const g = gate({ ...c.assessment, scheme_kind: c.scheme_kind, motive: c.motive, money_link_from_document: c.money_link_from_document, trial: rawTrial }, c.verdict)
  const ruleParsed = new Set(c.trail.flatMap(s => s.hard_links.flatMap(l => l.document_ids)))
  const people = roles(c)
  const openEntry = (tx: string) => setEntry(tx)
  const openRecord = (path: string) => window.open(`/api/records/file/${path}`, '_blank', 'noopener')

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
          {c.verdict !== 'dismissed' && <GatePills g={g} />}
        </div>
        <p className="cp-headline">{c.headline}</p>
        {(c.scheme_kind === 'books_misstated' || c.scheme_kind === 'money_taken' || !!c.co_responsible?.length) && <p className="scheme tl-small">
          {c.scheme_kind === 'books_misstated' && <span className="tag scheme-books" title="cut-off, unshipped sales, capitalised costs, stock or write-offs: nobody pockets money, so the motive replaces the money link">Books made to look better</span>}
          {c.scheme_kind === 'money_taken' && <span className="tag scheme-money">Money taken</span>}
          {!!c.co_responsible?.length && <> Also responsible in this scheme (each has their own case): <b>{c.co_responsible.join(', ')}</b></>}
        </p>}
        {c.verdict !== 'dismissed' && <StrengthBar s={strength(c)} />}
      </header>

      {c.verdict === 'review' && <NextCheck n={nextStep(c.reason, c.assessment, trial)} onEntry={openEntry} />}

      <section className="cp-section">
        <h2>The case in three questions</h2>
        <div className="cp-checks">
          {checks.map(([q, hint, k]) => (
            <div key={q} className={`card cp-check ${k.met ? 'yes' : 'no'}`}>
              <div className="cp-q"><span className="mark">{k.met ? '✓' : '✕'}</span><b>{q}</b></div>
              <p className="muted tl-small">{hint}</p>
              <Claim text={k.evidence} docs={k.documents} ruleParsed={ruleParsed} onDoc={setDoc} />
            </div>
          ))}
        </div>
        {c.money_link_from_document && <p className="tl-small muted">Money link taken from a document: {c.money_link_from_document}</p>}
      </section>

      {trial && <ForAndAgainst t={trial} idx={idx} onDoc={setDoc} onEntry={openEntry} />}

      {c.verdict !== 'dismissed' && <StoryAndMoney events={story(c)} flows={moneyFlow(c)} company="The company" onEntry={openEntry} />}

      {c.verdict !== 'dismissed' && peopleData && <CaseMap steps={caseSteps(c)} profiles={peopleData.people} roles={people} flows={moneyFlow(c)}
        onDoc={id => setDoc(idx[id] ?? { document_id: id, filename: id })} onEntry={openEntry} onRecord={openRecord} />}

      {c.verdict !== 'dismissed' && <Roles people={people} />}

      {c.verdict !== 'dismissed' && <CasePeople data={peopleData} roles={people} onRecord={openRecord} />}

      <section className="cp-section">
        <h2>How we got here <span className="h2-hint">· every step back to the source records</span></h2>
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
                  {s.ledger && (() => {
                    const realApprover = approvalSetByOther(s)
                    return <p className="tl-small muted">{s.ledger.memo} · keyed by {s.ledger.preparer || '—'}
                      {s.ledger.approver && (realApprover
                        ? <> · <span className="flagtext">Ledger: approved by {s.ledger.approver} · Change history: set by {realApprover} (using {s.ledger.approver}’s id)</span></>
                        : `, approved by ${s.ledger.approver}`)}</p>
                  })()}
                  {s.summary && <p className="tr-summary">{s.summary}</p>}
                  {(() => {
                    const others = (s.people ?? []).filter(p => p.knowing_involvement && p.name !== c.person.name)
                    return others.length > 0 && <p className="tl-small"><b>Who else acted:</b> {others.map(p => `${p.name} (${p.involvement.replace(/\.$/, '').toLowerCase()})`).join('; ')}</p>
                  })()}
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
              {c.verdict === 'dismissed' && c.bystanders.length > 0 && <>
                <p className="tl-small"><b>Not to blame:</b></p>
                <ul className="why">{c.bystanders.map(b => <li key={b.name}><b>{b.name}</b> <span className="muted">· {b.why_not}</span></li>)}</ul>
              </>}
              {trial && trial.contra.length > 0 && <>
                <p className="tl-small"><b>Innocent explanations tested:</b> {trial.contra.filter(p => p.ruledOut).length} of {trial.contra.length} refuted</p>
                <ul className="why">{trial.contra.map((p, i) => <li key={i}><span className={p.ruledOut ? 'oktext' : 'flagtext'}>{p.ruledOut ? '✓ refuted' : '? open'}</span> {p.point}
                  {p.ruledOutBy.length > 0 && <span className="muted"> · by {p.ruledOutBy.map(id => pretty(idx[id]?.kind) || id).join(', ')}</span>}</li>)}</ul>
              </>}
              <details className="fullreason"><summary>Full reasoning (what the judges would read)</summary><p>{c.draft.reasoning}</p></details>
            </div>
          </li>
        </ol>
      </section>

      <div className="card cp-accuse">
        <div><b>{c.accused ? 'Already accused' : c.verdict === 'dismissed' ? 'Disagree with the investigation?' : 'Ready to decide?'}</b>
          <p className="muted tl-small">{c.person.person_id
            ? <>The draft cites {c.draft.transaction_ids.length} entries and {c.draft.document_ids.length} documents. You can edit everything before sending; nothing is sent automatically.</>
            : <>This case names no responsible person. Pick who you think is responsible; the case’s entries and documents are filled in. Nothing is sent automatically.</>}</p></div>
        <button className={`btn ${c.verdict === 'suggested' && !c.accused && c.person.person_id ? 'primary' : ''} big`}
          onClick={() => c.person.person_id ? setAccuse(true) : setPicking(true)}>
          {!c.person.person_id ? 'Choose a person to accuse…' : c.verdict === 'suggested' ? 'Review the accusation…' : 'Accuse against the gate…'}</button>
      </div>

      {doc && <DocViewer d={doc.d} highlight={doc.hl} onClose={() => setDocState(null)} />}
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={onSpent} />}
      <button className="btn primary chat-fab" onClick={() => setChat(true)}>Ask about this case</button>
      {chat && <ChatPanel runId={runId} caseId={caseId} subject="this case" onClose={() => setChat(false)} onSpent={onSpent}
        onEntry={id => setEntry(id)} onDoc={id => setDocState({ d: idx[id] ?? { document_id: id, filename: id } })}
        onDraft={() => { setChat(false); if (c.person.person_id) setAccuse(true); else setPicking(true) }}
        suggestions={[c.person.name ? `Is what ${c.person.name.split(' ')[0]} did normal for a ${c.person.title || 'person in this job'}?` : 'Who is most likely responsible, and why?',
          'Who else acted in these entries?', c.person.name ? `What would clear ${c.person.name.split(' ')[0]}?` : 'What would settle this case?']} />}
      {picking && <PersonPicker runId={runId} onClose={() => setPicking(false)} onPick={p => { setPicking(false); setPicked(p) }}
        involved={(peopleData?.people ?? []).map(p => ({ person_id: p.person_id, name: p.name, title: p.title }))} />}
      {picked && <AccusePerson runId={runId} person={picked} verdict={c.verdict} reason={c.reason}
        base={{ ...c.assessment, ...c.draft, reasoning: '',
          transaction_ids: c.draft.transaction_ids.length ? c.draft.transaction_ids : [...new Set(c.trail.map(s => s.transaction_id).filter(Boolean) as string[])] }} onClose={() => setPicked(null)} onSent={() => { setPicked(null); onSpent() }} onSpent={onSpent} />}
      {accuse && <AccuseDialog a={{ ...c.assessment, ...c.draft, ...(c.verdict === 'dismissed' ? { reasoning: '' } : {}), responsible_person_id: c.person.person_id, responsible_name: c.person.name }}
        verdict={c.verdict} reason={c.reason} gate={g}
        runId={runId} onClose={() => setAccuse(false)} onSent={() => { setAccuse(false); onSpent() }} />}
    </div>
  )
}

/** Terms worth finding in a document: account and person ids, amounts, dates and names from the claim. */
function terms(claim = ''): string[] {
  const t = [...claim.matchAll(/ACCT-\d+|p-\d{5}|\d{1,3}(?:,\d{3})*\.\d{2}|\d{4}-\d{2}-\d{2}|[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+|[A-Z]{2,}-[\w-]+/g)].map(m => m[0])
  return [...new Set(t.flatMap(x => /^\d/.test(x) && x.includes(',') ? [x, x.replace(/,/g, '')] : [x]))]
}

function Highlighted({ text, words }: { text: string; words: string[] }) {
  const ref = useRef<HTMLPreElement>(null)
  useEffect(() => { ref.current?.querySelector('mark')?.scrollIntoView({ block: 'center' }) }, [text])
  if (!words.length) return <pre className="doctext">{text}</pre>
  const re = new RegExp(`(${words.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'g')
  return <pre ref={ref} className="doctext">{text.split(re).map((part, i) => i % 2 ? <mark key={i}>{part}</mark> : part)}</pre>
}

function DocViewer({ d, highlight, onClose }: { d: Doc; highlight?: string; onClose: () => void }) {
  const words = terms(highlight)
  const [text, setText] = useState<{ text: string | null; filename: string; kind: string } | null>(null)
  useEffect(() => { get<{ text: string | null; filename: string; kind: string }>(`/api/documents/${d.document_id}/text`).then(setText).catch(() => setText({ text: null, filename: d.filename, kind: '' })) }, [d.document_id, d.filename])
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer" role="dialog" aria-label={d.filename}>
        <div className="drawer-head"><h3 style={{ fontFamily: 'inherit' }}>{kindIcon(d.kind)} {pretty(d.kind) || d.filename}</h3><button className="x" onClick={onClose} aria-label="Close">×</button></div>
        <div className="drawer-body">
          <p className="muted tl-small">{d.filename} · {d.document_id}{d.transaction_id ? ` · behind ${d.transaction_id}` : ''}</p>
          {highlight && <p className="tl-small">Looking for: {words.length ? words.map(w => <mark key={w}>{w}</mark>).reduce<React.ReactNode[]>((a, x) => [...a, a.length ? ' ' : '', x], []) : <span className="muted">no ids, amounts or names in this claim: read the summary below</span>}</p>}
          {!!d.shows?.length && <div className="summary"><b>What this document shows</b><ul className="why">{d.shows.map((x, i) => <li key={i} className={x.red_flag ? 'flagtext' : ''}>{x.statement}</li>)}</ul></div>}
          {text === null ? <p className="muted">Loading…</p> : text.text
            ? <Highlighted text={text.text} words={words} />
            : <p className="muted">This document is a PDF or image. Open the original to read it.</p>}
          <a className="btn" href={`/api/documents/${d.document_id}`} target="_blank" rel="noreferrer">Download the original</a>
        </div>
      </aside>
    </>
  )
}
