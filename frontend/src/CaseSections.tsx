import { type Doc, type Flow, type NextStep, type PersonRole, type StoryEvent, type Strength, type Trial, docsFor, roleInfo } from './caseInsights'
import { money } from './format'

type OpenDoc = (d: Doc) => void
type OpenEntry = (tx: string) => void

export const pretty = (k = '') => (k ? k.replace(/_/g, ' ').replace(/^./, m => m.toUpperCase()) : '')
export const kindIcon = (k = '') => (k.includes('bank') || k.includes('payment') || k.includes('wire') ? '€' : k.includes('history') || k.includes('change') ? '↺'
  : k.includes('registry') || k.includes('holder') || k.includes('personnel') || k.includes('payee') ? '👤' : '📄')

export function DocChips({ docs, onDoc }: { docs: Doc[]; onDoc: OpenDoc }) {
  if (!docs.length) return null
  return <div className="docchips">{docs.map(d => <button key={d.document_id} className="docchip" onClick={() => onDoc(d)} title={d.document_id}>
    <span>{kindIcon(d.kind)}</span>{pretty(d.kind) || d.filename}</button>)}</div>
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

export function ForAndAgainst({ t, idx, onDoc, onEntry }: { t: Trial; idx: Record<string, Doc>; onDoc: OpenDoc; onEntry: OpenEntry }) {
  const ruledOut = t.contra.filter(p => p.ruledOut).length
  return (
    <section className="cp-section">
      <h2>For and against</h2>
      <div className="cp-two">
        <div className="card fa fa-pro">
          <h3>Why it must be right</h3>
          <ul>{t.pro.map((p, i) => <li key={i}><p>{p.point}</p><DocChips docs={docsFor(p.documents, idx)} onDoc={onDoc} /></li>)}</ul>
          {!t.pro.length && <p className="muted">No argument made.</p>}
        </div>
        <div className="card fa fa-contra">
          <h3>Why it could be wrong <span className="muted">· {ruledOut} of {t.contra.length} ruled out</span></h3>
          <ul>{t.contra.map((p, i) => (
            <li key={i} className={p.ruledOut ? 'ruled' : p.ruledOut === false ? 'open' : ''}>
              <span className={`fa-status ${p.ruledOut ? 'ok' : 'open'}`}>{p.ruledOut ? '✓ Ruled out' : p.ruledOut === false ? '? Still open' : '·'}</span>
              <p>{p.point}</p>
              {p.answer && <p className="muted tl-small">{p.ruledOut ? 'Ruled out because: ' : ''}{p.answer}</p>}
              {p.ruledOutBy.length > 0 && <><span className="tl-small muted">Ruled out by</span><DocChips docs={docsFor(p.ruledOutBy, idx)} onDoc={onDoc} /></>}
              <DocChips docs={docsFor(p.documents, idx)} onDoc={onDoc} />
            </li>))}</ul>
          {!t.contra.length && <p className="muted">No innocent explanation raised.</p>}
        </div>
      </div>
      {(t.conclusion || t.settle) && <div className="card judge">
        <div><b className="nc-label">The judge’s conclusion{t.ruling ? ` · ${pretty(t.ruling)}` : ''}</b><p>{t.conclusion}</p></div>
        {t.settle && <div><b className="nc-label">What would settle it</b><p>{t.settle.what}</p>
          {t.settle.entry && <button className="docchip" onClick={() => onEntry(t.settle!.entry!)}>Open {t.settle.entry} →</button>}</div>}
      </div>}
    </section>
  )
}
