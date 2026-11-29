import { openRecordFile } from './DocumentViewer'
import { isRecord, type Doc, type Flow, type Gate, type NextStep, type PersonRole, type StoryEvent, type Strength, type Trial, docsFor, roleInfo } from './caseInsights'
import { money } from './format'

type OpenDoc = (d: Doc) => void
type OpenEntry = (tx: string) => void

export const pretty = (k = '') => (k ? k.replace(/_/g, ' ').replace(/^./, m => m.toUpperCase()) : '')
export const kindIcon = (k = '') => (k === 'company_record' ? '🏢' : k.includes('bank') || k.includes('payment') || k.includes('wire') ? '€' : k.includes('history') || k.includes('change') ? '↺'
  : k.includes('registry') || k.includes('holder') || k.includes('personnel') || k.includes('payee') ? '👤' : '📄')

export function DocChips({ docs, onDoc }: { docs: Doc[]; onDoc: OpenDoc }) {
  if (!docs.length) return null
  return <div className="docchips">{docs.map(d => isRecord(d.document_id) ? <RecordChip key={d.document_id} id={d.document_id} />
    : <button key={d.document_id} className="docchip" onClick={() => onDoc(d)} title={d.document_id}>
    <span>{kindIcon(d.kind)}</span>{pretty(d.kind) || d.filename}</button>)}</div>
}

/** A company record (policy, disclosures, covenant certificate...) cited as evidence: opens the original file. */
export function RecordChip({ id }: { id: string }) {
  return <button className="docchip rec" onClick={() => openRecordFile(id)} title="company record">🏢 {id.slice(4)}</button>
}

const levelLabel = { strong: 'Strong evidence', moderate: 'Partial evidence', thin: 'Thin evidence' }
export function StrengthBar({ s }: { s: Strength }) {
  return (
    <div className={`strength ${s.level}`}>
      <b>{levelLabel[s.level]}</b>
      <span>{s.checksMet} of 3 questions answered yes</span>
      <span>{s.hardLinks ? `${s.hardLinks} hard link${s.hardLinks > 1 ? 's' : ''} name them` : 'no hard link names them'}</span>
      <span>{s.redFlags} red flag{s.redFlags === 1 ? '' : 's'} in the documents</span>
      <span>{s.entries} entr{s.entries === 1 ? 'y' : 'ies'} · {money(s.total)} · {s.documents} documents cited</span>
    </div>
  )
}

export function NextCheck({ n, onEntry, title = 'What to check next' }: { n: NextStep; onEntry: OpenEntry; title?: string }) {
  return (
    <div className="card nextcheck">
      <div><b className="nc-label">Why not an accusation yet</b><p>{n.why}</p></div>
      <div><b className="nc-label">{title}</b><p>{n.check}</p>
        {n.entries.length > 0 && <div className="docchips">{n.entries.map(e => <button key={e} className="docchip" onClick={() => onEntry(e)}>Open {e} →</button>)}</div>}</div>
    </div>
  )
}

export function StoryAndMoney({ events, flows, company, onEntry }: { events: StoryEvent[]; flows: Flow[]; company: string; onEntry: OpenEntry }) {
  if (!events.length && !flows.length) return null
  return (
    <section className="cp-section">
      <h2>What happened</h2>
      <div className="cp-two">
        {events.length > 0 && <div className="card story">
          <h3>The story, in order</h3>
          <ol>{events.map((e, i) => (
            <li key={i} className={`st-${e.kind}`}>
              <span className="st-date">{e.date}</span>
              <span className="st-text"><b>{e.who}</b> {e.text}
                {e.tx && <button className="linkish st-tx" onClick={() => onEntry(e.tx!)}>{e.tx}</button>}</span>
            </li>))}</ol>
        </div>}
        {flows.length > 0 && <div className="card flows">
          <h3>Where the money went</h3>
          {flows.map(f => (
            <div key={f.account} className="flow">
              <div className="fl-node"><small>From</small><b>{company}</b><span className="muted">company account</span></div>
              <div className="fl-arrow" aria-hidden>↓</div>
              <div className="fl-node"><small>Booked as paid to</small><b>{f.payees.join(', ')}</b><span className="muted">{f.entries.length} payment{f.entries.length > 1 ? 's' : ''} · {money(f.total)}</span></div>
              <div className="fl-arrow" aria-hidden>↓</div>
              <div className="fl-node"><small>Actually went to</small><b className="mono">{f.account}</b>{f.keyedBy.length > 0 && <span className="muted">set up by {f.keyedBy.join(', ')}</span>}</div>
              <div className="fl-arrow" aria-hidden>↓</div>
              <div className={`fl-node ${f.holderKnown ? 'held' : 'unknown'}`}><small>Held by</small><b>{f.holder || 'not shown by any document'}</b></div>
            </div>
          ))}
        </div>}
      </div>
    </section>
  )
}

export function Roles({ people }: { people: PersonRole[] }) {
  if (!people.length) return null
  return (
    <section className="cp-section">
      <h2>Who did what</h2>
      <div className="card roles">
        {people.map(p => (
          <div key={p.person_id || p.name} className={`role-row ${p.suspect ? 'suspect' : ''}`}>
            <span className={`role-tag r-${p.role}`} title={roleInfo[p.role].hint}>{roleInfo[p.role].label}</span>
            <div className="role-main">
              <b>{p.name}</b>{p.suspect && <span className="tag">the person in this case</span>}
              {p.what[0] && <p>{p.what[0]}</p>}
              {p.cleared && <p className="cleared"><b>Why not to blame:</b> {p.cleared}</p>}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}

const aspectLabel: Record<string, string> = { act: 'The act', money: 'The money', motive: 'The motive', intent: 'The intent', other: 'Other' }
const statusLabel: Record<string, string> = { contradicted: 'contradicted by documents', unsupported: 'nothing supports it' }

export function ForAndAgainst({ t, idx, onDoc, onEntry }: { t: Trial; idx: Record<string, Doc>; onDoc: OpenDoc; onEntry: OpenEntry }) {
  const ruledOut = t.contra.filter(p => p.ruledOut).length
  return (
    <section className="cp-section">
      <h2>For and against</h2>
      {t.failed && <div className="notice"><b>The judge could not run on this case</b> (the AI call failed), so it stays with you to decide. Arguments below may be incomplete.</div>}
      <div className="cp-two">
        <div className="card fa fa-pro">
          <h3>Why it must be right</h3>
          <ul>{t.pro.map((p, i) => {
            const unproven = !!p.aspect && !p.documents.length
            return <li key={i} className={unproven ? 'unproven' : ''}>
              {p.aspect && <span className={`fa-status ${unproven ? 'open' : 'pro'}`}>{aspectLabel[p.aspect] ?? pretty(p.aspect)}{unproven ? ' · not proven by any document' : ''}</span>}
              <p>{p.point}</p><DocChips docs={docsFor(p.documents, idx)} onDoc={onDoc} /></li>
          })}</ul>
          {!t.pro.length && <p className="muted">No argument made.</p>}
        </div>
        <div className="card fa fa-contra">
          <h3>Why it could be wrong <span className="muted">· {ruledOut} of {t.contra.length} ruled out</span></h3>
          <ul>{t.contra.map((p, i) => (
            <li key={i} className={p.ruledOut ? 'ruled' : p.ruledOut === false ? 'open' : ''}>
              <span className={`fa-status ${p.ruledOut ? 'ok' : 'open'}`}>{p.ruledOut ? `✓ Ruled out${p.status ? ` · ${statusLabel[p.status] ?? p.status}` : ''}` : p.ruledOut === false ? '? Still open · the documents support it' : '·'}</span>
              <p>{p.point}</p>
              {(p.kind || p.plausibility) && <span className="tl-small muted">{[p.kind && pretty(p.kind), p.plausibility && `${p.plausibility} plausibility`].filter(Boolean).join(' · ')}</span>}
              {p.answer && <p className="muted tl-small">{p.ruledOut ? 'Ruled out because: ' : 'Judge: '}{p.answer}</p>}
              {!p.ruledOut && p.wouldRuleOut && <p className="tl-small"><b>Would be ruled out by:</b> {p.wouldRuleOut}</p>}
              {p.ruledOutBy.length > 0 && <><span className="tl-small muted">Ruled out by</span><DocChips docs={docsFor(p.ruledOutBy, idx)} onDoc={onDoc} /></>}
              <DocChips docs={docsFor(p.documents, idx)} onDoc={onDoc} />
            </li>))}</ul>
          {!t.contra.length && <p className="muted">No innocent explanation raised.</p>}
        </div>
      </div>
      {(t.conclusion || t.settle) && <div className="card judge">
        <div><b className="nc-label">The judge’s conclusion{t.ruling ? ` · ${t.ruling === 'review' ? 'needs your judgement' : t.ruling === 'suggested' ? 'accuse' : pretty(t.ruling)}` : ''}{t.rounds === 2 ? ' · after a second round' : ''}</b><p>{t.conclusion}</p></div>
        {t.settle && <div><b className="nc-label">What would settle it{t.settle.requested ? ' · already requested' : ''}</b><p>{t.settle.what}</p>
          {t.settle.entry && <button className="docchip" onClick={() => onEntry(t.settle!.entry!)}>Open {t.settle.entry} →</button>}</div>}
      </div>}
    </section>
  )
}

/** Gate status instead of the AI's confidence: the checks that decide whether to accuse. */
export function GatePills({ g }: { g: Gate }) {
  return (
    <div className="pills gate">
      <span className={`pill ${g.acted ? 'yes' : 'no'}`}>{g.acted ? '✓' : '✕'} Acted</span>
      <span className={`pill ${g.money ? 'yes' : 'no'}`}>{g.money ? '✓' : '✕'} {g.books ? 'Motive' : 'Money tied to them'}</span>
      {g.tested != null && <span className={`pill ${g.refuted === g.tested ? 'yes' : 'no'}`}>{g.refuted === g.tested ? '✓' : '✕'} Innocent explanations refuted {g.refuted}/{g.tested}</span>}
    </div>
  )
}

/** One claim of a check: the sentence, where it comes from, and the documents (opening at the matching line). */
export function Claim({ text, docs, ruleParsed, onDoc }: { text: string; docs: Doc[]; ruleParsed: Set<string>; onDoc: (d: Doc, highlight?: string) => void }) {
  const parsed = docs.some(d => ruleParsed.has(d.document_id))
  const words = new Set(text.toLowerCase().match(/[a-z0-9-]{4,}/g) ?? [])
  const quotes = docs.flatMap(d => (d.shows ?? []).map(x => ({ d, line: x.statement, score: (x.statement.toLowerCase().match(/[a-z0-9-]{4,}/g) ?? []).filter(w => words.has(w)).length })))
    .filter(q => q.score > 1).sort((a, b) => b.score - a.score).slice(0, 2)
  return (
    <div className="claim">
      <p className="cp-ev">“{text || 'Nothing in the documents.'}”</p>
      {quotes.map((q, i) => <button key={i} className="quote linkish" onClick={() => onDoc(q.d, q.line)}>
        <span className="muted">{pretty(q.d.kind) || q.d.filename}:</span> {q.line}</button>)}
      {text && <span className={`src-tag ${parsed ? 'rule' : 'ai'}`} title={parsed ? 'a rule parsed this from the records (hard link)' : 'read by the AI from the documents: check the line'}>{parsed ? 'rule-parsed' : 'AI-read'}</span>}
      <div className="docchips">{docs.map(d => {
        if (isRecord(d.document_id)) return <RecordChip key={d.document_id} id={d.document_id} />
        const line = (d.shows ?? [])[0]?.statement
        return <button key={d.document_id} className={`docchip ${ruleParsed.has(d.document_id) ? 'rule' : ''}`} onClick={() => onDoc(d, text)} title={line || d.document_id}>
          <span>{kindIcon(d.kind)}</span>{pretty(d.kind) || d.filename}</button>
      })}</div>
    </div>
  )
}
