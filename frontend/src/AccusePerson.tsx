import { useEffect, useState } from 'react'
import AccuseDialog, { type Assessment } from './AccuseDialog'
import { get } from './api'
import EntryDrawer from './EntryPanel'
import { money } from './format'

export type PersonRef = { person_id: string; name: string; title?: string }
type Draft = {
  person: { person_id: string; name: string; title: string; department: string }
  held: { transaction_id: string; how: string; documents: { document_id: string; kind: string; filename: string }[] }[]
  transaction_ids: string[]; document_ids: string[]
  not_held: { transaction_id: string; how: string; amount: number; date: string }[]; not_held_total: number
}

const empty = (p: PersonRef): Assessment => ({
  responsible_name: p.name, responsible_person_id: p.person_id, title: p.title, confidence: 0,
  knowledge: { met: false, evidence: '', document_ids: [] }, benefit: { met: false, evidence: '', document_ids: [] },
  concealment: { met: false, evidence: '', document_ids: [] }, bystanders: [], transaction_ids: [], document_ids: [], reasoning: '',
  recommendation: 'accuse', next_entries: [], summary: '',
})

/** Accuse any person: the draft starts from `base` (a case's draft) or from this person's entries and documents held in the run.
 *  The organisers accept only documents received in this run, so with none held it says so and offers to request one. */
export default function AccusePerson({ runId, person, base, verdict = '', reason = '', onClose, onSent, onSpent }: {
  runId: string; person: PersonRef; base?: Partial<Assessment>; verdict?: string; reason?: string
  onClose: () => void; onSent: () => void; onSpent: () => void
}) {
  const [d, setD] = useState<Draft | null | undefined>(null)
  const [entry, setEntry] = useState<string | null>(null)
  const load = () => get<Draft>(`/api/runs/${runId}/people/${encodeURIComponent(person.person_id)}/draft`).then(setD).catch(() => setD(undefined))
  useEffect(() => { setD(null); load() }, [runId, person.person_id])  // eslint-disable-line react-hooks/exhaustive-deps

  const baseDocs = (base?.document_ids ?? []).filter(x => !x.startsWith('rec:'))
  const txs = base?.transaction_ids?.length ? base.transaction_ids : d?.transaction_ids ?? []
  const docs = baseDocs.length ? base!.document_ids! : d?.document_ids ?? []
  const noDocs = d !== null && !docs.filter(x => !x.startsWith('rec:')).length

  if (d === null) return <Shell title={`Accuse ${person.name}`} onClose={onClose}><p className="muted">Collecting {person.name}’s entries and documents in this run…</p></Shell>
  if (noDocs) return (
    <>
      <Shell title={`Accuse ${person.name}`} onClose={onClose}>
        <div className="notice"><span><b>No documents to cite yet.</b> The organisers only accept an accusation that cites at least one document received in this run, and this run holds none for {person.name}.</span></div>
        {d === undefined ? <p className="muted">Could not load {person.name}’s entries.</p> : d.not_held.length > 0 ? <>
          <p className="tl-small">Open one of their entries and request its documents (1 unit each), then come back here.{d.not_held_total > d.not_held.length && ` Showing the ${d.not_held.length} largest of ${d.not_held_total}.`}</p>
          <div className="rowlist">{d.not_held.map(e => (
            <button key={e.transaction_id} className="pick-row" onClick={() => setEntry(e.transaction_id)}>
              <b>{e.transaction_id}</b> <span className="muted">· {e.how} · {e.date.slice(0, 10)} · {money(e.amount)}</span> <span className="linkish">Open entry →</span>
            </button>))}</div>
        </> : <p className="tl-small muted">{person.name} did not key or approve any ledger entry. Find an entry that names them (e.g. as the payee) in the Ledger or a case, and request its documents.</p>}
      </Shell>
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={() => { onSpent(); load() }} />}
    </>
  )
  return <AccuseDialog a={{ ...empty(person), ...base, transaction_ids: txs, document_ids: docs, responsible_person_id: person.person_id, responsible_name: person.name }}
    verdict={verdict} reason={reason || (verdict ? '' : 'There is no case for this person in this run: the investigation has not tested them.')}
    runId={runId} onClose={onClose} onSent={onSent} />
}

function Shell({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <div className="dialog" role="dialog" aria-label={title}>
        <div className="drawer-head"><h3 style={{ fontFamily: 'inherit' }}>{title}</h3><button className="x" onClick={onClose} aria-label="Close">×</button></div>
        <div className="drawer-body">{children}</div>
      </div>
    </>
  )
}

/** Choose who to accuse: first the people in this case, then anyone in the staff directory. */
export function PersonPicker({ runId, involved, onPick, onClose }: {
  runId: string; involved: PersonRef[]; onPick: (p: PersonRef) => void; onClose: () => void
}) {
  const [q, setQ] = useState('')
  const [staff, setStaff] = useState<PersonRef[] | null>(null)
  useEffect(() => { if (q.trim().length >= 2 && !staff) get<{ people: PersonRef[] }>(`/api/runs/${runId}/org`).then(r => setStaff(r.people)).catch(() => setStaff([])) }, [q, staff, runId])
  const hits = q.trim().length >= 2 && staff ? staff.filter(p => `${p.name} ${p.title ?? ''} ${p.person_id}`.toLowerCase().includes(q.trim().toLowerCase())).slice(0, 12) : []
  const pick = (p: PersonRef) => <button key={p.person_id} className="pick-row" onClick={() => onPick(p)}><b>{p.name}</b> <span className="muted">· {p.title || p.person_id}</span></button>
  return (
    <Shell title="Who do you want to accuse?" onClose={onClose}>
      <p className="tl-small muted">This case names no responsible person. Pick one; the entries and documents of the case are filled in for you.</p>
      {involved.length > 0 && <><p className="tl-small"><b>People in this case</b></p><div className="rowlist">{involved.map(pick)}</div></>}
      <label className="field">Or search the whole staff directory<input className="search" value={q} onChange={e => setQ(e.target.value)} placeholder="Name, job title or id" /></label>
      {q.trim().length >= 2 && (staff === null ? <p className="muted tl-small">Loading the staff directory…</p>
        : hits.length ? <div className="rowlist">{hits.map(pick)}</div> : <p className="muted tl-small">Nobody in the staff directory matches “{q}”. Only employees can be accused.</p>)}
    </Shell>
  )
}
