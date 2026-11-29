import { useEffect, useState } from 'react'
import AccuseDialog, { type Assessment } from './AccuseDialog'
import ChatPanel from './ChatPanel'
import AccusePerson, { PersonPicker, type PersonRef } from './AccusePerson'
import { get } from './api'
import EntryDrawer from './EntryPanel'
import { openDocuments, openRecordFile } from './DocumentViewer'
import DocRequests, { type DocRequest, useDocRequests } from './DocRequests'
import { money, sourceLabel } from './format'
import { type Check, type Doc, type Step, type LeadOrigin, approvalSetByOther, isBooks, isRecord, docsFor, originText, docIndex, gate, moneyFlow, mockTrial, nextStep, normalizeTrial, roles, story, strength } from './caseInsights'
import { Claim, ForAndAgainst, GatePills, NextCheck, Roles, StoryAndMoney, StrengthBar, kindIcon, pretty } from './CaseSections'
import CasePeople, { usePeople } from './CasePeople'
import CaseMap from './CaseMap'
import { caseSteps } from './caseInsights'
import { FlagIcon, TickIcon } from './Icons'

export type CaseFile = {
  case_id: string; verdict: 'suggested' | 'review' | 'unfinished' | 'dismissed'; reason: string; confidence: number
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

const verdictLabel = { suggested: 'Suggested accusation', review: 'Needs your judgement', unfinished: 'Needs more documents', dismissed: 'Dismissed' }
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
export default function CaseView({ runId, caseId, onBack, onSpent, siblings = [], onGo }: { runId: string; caseId: string; onBack: () => void; onSpent: () => void; siblings?: string[]; onGo?: (id: string) => void }) {
  const [c, setC] = useState<CaseFile | null>(null)
  const [err, setErr] = useState('')
  const [entry, setEntry] = useState<string | null>(null)
  const [accuse, setAccuse] = useState(false)
  const [picking, setPicking] = useState(false)
  const [chat, setChat] = useState(false)
  const [picked, setPicked] = useState<PersonRef | null>(null)
  const [openStep, setOpenStep] = useState<Record<string, boolean>>({})
  const peopleData = usePeople(runId, caseId)

  const req = useDocRequests(runId)
  const [lo, setLo] = useState<LeadOrigin | undefined>()
  const load = () => get<CaseFile>(`/api/runs/${runId}/cases/${encodeURIComponent(caseId)}`).then(setC).catch(e => setErr(String(e)))
  useEffect(() => {
    setC(null)
    get<CaseFile>(`/api/runs/${runId}/cases/${encodeURIComponent(caseId)}`).then(x => {
      setC(x); setOpenStep(Object.fromEntries(x.trail.filter(s => s.held).slice(0, 2).map(s => [s.transaction_id, true])))
    }).catch(e => setErr(String(e)))
    get<Record<string, LeadOrigin>>(`/api/runs/${runId}/lead-origins`).then(o => setLo(o[caseId])).catch(() => {})
  }, [runId, caseId])
  // A request of this case was re-checked: show the new verdict.
  const doneHere = (req.data?.requests ?? []).filter(r => r.status === 'done' && `${r.lead_type}:${r.lead_id}` === caseId).length
  useEffect(() => { if (doneHere) load() }, [doneHere])  // eslint-disable-line react-hooks/exhaustive-deps

  if (err) return <div className="ledger"><button className="linkish" onClick={onBack}>← Back to cases</button><div className="notice">{err}</div></div>
  if (!c) return <div className="ledger"><button className="linkish" onClick={onBack}>← Back to cases</button><p className="muted">Opening the case… (writing a short summary the first time)</p></div>

  const origin = originText(lo, c.assessment as unknown as Record<string, unknown>)
  const checks: [string, string, Check][] = [
    ['Own act on record', 'requested, approved, changed or created something themselves', c.checks.knowledge],
    isBooks(c)
      ? ['Motive', 'a target, bonus or covenant the numbers had to meet', { met: !!c.motive?.met, evidence: c.motive?.evidence ?? '', documents: docsFor(c.motive?.document_ids, docIndex(c)) }]
      : ['Money traced to the person', 'an account, address or company of theirs, or a record they made', c.checks.money_link],
    ['Concealment', 'controls bypassed, interest not declared, records altered', c.checks.concealment],
  ]

  const idx = docIndex(c)
  const rawTrial = c.trial ?? c.assessment?.trial ?? (new URLSearchParams(location.search).has('mocktrial') ? mockTrial(c) : null)
  const trial = normalizeTrial(rawTrial)
  const g = gate({ ...c.assessment, scheme_kind: c.scheme_kind, motive: c.motive, money_link_from_document: c.money_link_from_document, trial: rawTrial }, c.verdict)
  const ruleParsed = new Set(c.trail.flatMap(s => s.hard_links.flatMap(l => l.document_ids)))
  const people = roles(c)
  const st = strength(c)
  const at = siblings.indexOf(caseId)
  const openEntry = (tx: string) => setEntry(tx)
  const openRecord = (path: string) => openRecordFile(path)
  // Read the case's documents one after another: the viewer gets them all, in trail order, opened at the one clicked.
  const setDoc = (d: Doc, hl?: string) => {
    if (isRecord(d.document_id)) return openDocuments([{ ...d, kind: 'company_record' }], 0, hl)
    const all = Object.values(idx).filter(x => !isRecord(x.document_id))
    const k = all.findIndex(x => x.document_id === d.document_id)
    openDocuments(k >= 0 ? all : [d, ...all], Math.max(k, 0), hl)
  }

  return (
    <div className="ledger casepage">
      <div className="pnav">
        <button className="linkish back" onClick={onBack}>← Back to cases</button>
        {onGo && at >= 0 && siblings.length > 1 && <div className="pager">
          <button disabled={at === 0} onClick={() => onGo(siblings[at - 1])}>Previous</button>
          <span className="num">{at + 1} of {siblings.length}</span>
          <button disabled={at === siblings.length - 1} onClick={() => onGo(siblings[at + 1])}>Next</button>
        </div>}
      </div>

      <header className="cp-head">
        <div className="phead">
          <div>
            <h1>{c.person.name || c.lead.name}</h1>
            <p className="role">{c.person.title && <>Position: <b>{c.person.title}</b><br /></>}{c.person.department && <>Department: <b>{c.person.department}</b></>}
              {!c.person.title && !c.person.department && <>{c.lead.type === 'person' ? 'Person' : 'Supplier / payee'} lead</>}</p>
          </div>
          {c.verdict !== 'dismissed' && <div className="bigscore" aria-label={`${st.checksMet} of 3 criteria met`}>
            <span className="n num">{st.checksMet}/3</span><span>Criteria met</span>
            <span className="seg">{[1, 2, 3].map(i => <i key={i} className={i <= st.checksMet ? 'on' : ''} />)}</span>
          </div>}
        </div>
        <div className="sum1">
          <span className={`st ${c.accused ? 'accused' : c.verdict === 'suggested' ? 'accuse' : c.verdict === 'unfinished' ? 'open' : 'weak'}`}>
            {c.accused ? (c.accused.correct === 1 ? 'Accused · confirmed correct' : c.accused.correct === 0 ? 'Accused · wrong' : 'Accused · result pending') : verdictLabel[c.verdict]}</span>
          {st.total > 0 && <span>Amount at stake <b className="num">{money(st.total)}</b></span>}
          {c.verdict !== 'dismissed' && <GatePills g={g} />}
        </div>
        <div className={`finding ${c.verdict}`}>
          <div>
            <span className="flabel">Key finding</span>
            <p className="fhead">{c.headline}</p>
            {(c.verdict === 'suggested' ? c.draft.reasoning : c.reason) && <div className="fstory">{c.verdict === 'suggested' ? c.draft.reasoning : c.reason}</div>}
          </div>
          <div className="factions">
            <button className={`btn ${c.verdict === 'suggested' && !c.accused && c.person.person_id ? 'primary' : ''} big`}
              title={c.person.person_id ? `The draft cites ${c.draft.transaction_ids.length} entries and ${c.draft.document_ids.length} documents. You can edit everything before sending; nothing is sent automatically.` : 'This case names no responsible person. Pick who you think is responsible; nothing is sent automatically.'}
              onClick={() => c.person.person_id ? setAccuse(true) : setPicking(true)}>
              {!c.person.person_id ? 'Choose a person to accuse…' : c.accused ? 'Already accused · open draft…' : c.verdict === 'suggested' ? `Accuse ${c.person.name}…` : c.verdict === 'dismissed' ? 'Disagree? Accuse anyway…' : 'Accuse against the gate…'}</button>
            <button className="asklink" onClick={() => setChat(true)}>Ask about this case</button>
          </div>
        </div>
        {(c.scheme_kind === 'books_misstated' || c.scheme_kind === 'money_taken' || !!c.co_responsible?.length) && <p className="scheme tl-small">
          {c.scheme_kind === 'books_misstated' && <span className="tag scheme-books" title="cut-off, unshipped sales, capitalised costs, stock or write-offs: nobody pockets money, so the motive replaces the money link">Books made to look better</span>}
          {c.scheme_kind === 'money_taken' && <span className="tag scheme-money">Money taken</span>}
          {!!c.co_responsible?.length && <> Also responsible in this scheme (each has their own case): <b>{c.co_responsible.join(', ')}</b></>}
        </p>}
        {c.verdict !== 'dismissed' && <StrengthBar s={st} />}
      </header>

      {(c.verdict === 'review' || c.verdict === 'unfinished') && <NextCheck n={nextStep(c.reason, c.assessment, trial)} onEntry={openEntry} />}
      {(() => {  // documents this case asked for that a person must approve, right where "what would settle it" is
        const mine = (r: DocRequest) => `${r.lead_type}:${r.lead_id}` === c.case_id || (!!c.person.person_id && r.person_id === c.person.person_id)
        const n = (req.data?.requests ?? []).filter(r => mine(r) && (r.status === 'waiting' || r.status === 'approved')).length
        return n > 0 && <div className="card dr-case"><b className="nc-label">Documents that would settle it · waiting for your approval</b>
          <DocRequests runId={runId} req={req} only={mine} compact onSpent={() => { onSpent(); load() }} /></div>
      })()}
      {origin && <p className="cc-origin tl-small"><span className="tag">{lo?.branches.find(b => b.endsWith('actor')) ?? 'Pattern actor'}</span> {origin}</p>}

      <section className="cp-section">
        <h2>Evidence</h2>
        <div className="ev">
          {checks.map(([q, hint, k]) => (
            <div key={q} className={`cr ${k.met ? 'y' : 'n'}`}>
              <h3><TickIcon k={k.met ? 'y' : 'n'} />{q} <small>· {k.met ? 'documented' : 'not found'} · {hint}</small></h3>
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

      {c.lead.why_flagged.length > 0 && <section className="cp-section">
        <h2 className="rf" style={{ fontSize: 17 }}><FlagIcon />Red flags</h2>
        <div className="sheet flags"><table>
          <thead><tr><th>Red flag</th><th>Innocent if</th><th style={{ textAlign: 'right' }}>Times</th></tr></thead>
          <tbody>{c.lead.why_flagged.map(w => <tr key={w.rule}><td>{w.title}</td><td>{w.innocent}</td><td className="num">{w.hits}</td></tr>)}</tbody>
        </table></div>
      </section>}

      <section className="cp-section">
        <h2>How we got here <span className="h2-hint">· every step back to the source records</span></h2>
        <ol className="trail">
          <li className="tr-step">
            <div className="tr-dot">1</div>
            <div className="card tr-card">
              <div className="tr-title"><b>Flagged in the ledger</b> <span className="muted">· {c.lead.type === 'person' ? 'person' : 'supplier / payee'} lead {c.lead.name}{c.lead.also_via.length ? `, also via ${c.lead.also_via.join(', ')}` : ''}</span></div>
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
              {c.verdict !== 'suggested' && c.draft.reasoning && <details className="fullreason"><summary>Full reasoning (what the judges would read)</summary><p>{c.draft.reasoning}</p></details>}
            </div>
          </li>
        </ol>
      </section>

      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={onSpent} />}
      {chat && <ChatPanel runId={runId} caseId={caseId} subject="this case" onClose={() => setChat(false)} onSpent={onSpent}
        onEntry={id => setEntry(id)} onDoc={id => setDoc(idx[id] ?? { document_id: id, filename: id })}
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
