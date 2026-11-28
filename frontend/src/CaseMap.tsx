import { useEffect, useMemo, useState } from 'react'
import { type Flow, type PersonRole, type Role, type Step, roleInfo } from './caseInsights'
import { PersonBody, type Profile } from './CasePeople'
import { money } from './format'

// ---------- model ----------
type NodeKind = 'person' | 'manager' | 'entry' | 'account' | 'holder'
export type MapNode = { id: string; kind: NodeKind; label: string; sub: string; role?: Role; suspect?: boolean; profile?: Profile; x: number; y: number }
export type MapEdge = { from: string; to: string; label: string; style: 'acted' | 'named' | 'approved' | 'routine' | 'money' | 'org'; docs: string[]; tx?: string }

const NODE_W = 176, NODE_H = 78, GAP = 18, ROW = 128, THING_W = 150, THING_H = 52
const strip = (s = '') => s.replace(/\s*\(p-\d+\)/g, '').trim()
const pidOf = (s = '') => /p-\d{5}/.exec(s)?.[0] ?? ''

const LINK: Record<string, [string, 'account' | 'entry']> = {
  BANK_DETAILS_CHANGED_BY: ['changed bank details', 'account'], ACCOUNT_KEYED_BY: ['keyed the account', 'account'],
  HOLDER_IS_HOUSEHOLD: ['household holds it', 'account'], HOLDER_AT_STAFF_ADDRESS: ['holder at their address', 'account'],
  HOLDER_IS_OTHER_STAFF: ['holds the account', 'account'], ACCOUNT_FIRST_PAID_FOR_OTHER: ['their own pay account', 'account'],
  OWNER_IS_STAFF: ['owns the payee', 'entry'], OWNER_IS_HOUSEHOLD: ['household owns the payee', 'entry'],
  RECORD_CREATED_BY: ['created the record', 'entry'], SUPPLIER_ONBOARDED_BY: ['set up the supplier', 'entry'],
  CONTROL_OVERRIDDEN_BY: ['overrode a control', 'entry'], REQUESTED_AND_ACCEPTED: ['requested and accepted', 'entry'],
  LEAVER_REACTIVATED_BY: ['reactivated a leaver', 'entry'], CLAIM_SUBMITTED_BY: ['submitted the claim', 'entry'],
  SELF_APPROVAL_RECORDED: ['approved own entry', 'entry'], INSTRUCTION_BY: ['instructed it', 'entry'], CLAIM_EXCEEDS_RECEIPT: ['claimed more than the receipt', 'entry'],
}

export function buildMap(steps: Step[], profiles: Profile[], roles: PersonRole[], flows: Flow[]): { nodes: MapNode[]; edges: MapEdge[]; width: number; height: number } {
  const byName = new Map(profiles.map(p => [p.name.toLowerCase(), p.person_id]))
  const idOf = (name = '') => pidOf(name) || byName.get(strip(name).toLowerCase()) || ''
  const roleOf = (p: Profile) => roles.find(r => (r.person_id && r.person_id === p.person_id) || r.name.toLowerCase() === p.name.toLowerCase())

  // 1. org tree: each involved person's manager chain, cut at the lowest manager they all share
  const paths = profiles.map(p => [p.person_id, ...p.chain.map(m => m.person_id)])
  const common = paths[0]?.find(id => paths.every(path => path.includes(id)))
  const cut = paths.map(path => common ? path.slice(0, path.indexOf(common) + 1) : path.slice(0, 3))
  const parent = new Map<string, string>()
  const info = new Map<string, { label: string; sub: string }>()
  for (const p of profiles) for (const m of p.chain) info.set(m.person_id, { label: m.name, sub: m.title })
  for (const path of cut) for (let i = 0; i < path.length - 1; i++) parent.set(path[i], path[i + 1])
  const ids = [...new Set(cut.flat())]
  const kids = new Map<string, string[]>()
  for (const id of ids) { const par = parent.get(id); if (par) kids.set(par, [...(kids.get(par) ?? []), id]) }
  const roots = ids.filter(id => !parent.get(id))
  const pos = new Map<string, { x: number; depth: number }>()
  let slot = 0
  const place = (id: string, depth: number): number => {
    const ch = kids.get(id) ?? []
    const x = ch.length ? ch.map(c => place(c, depth + 1)).reduce((a, b) => a + b, 0) / ch.length : slot++
    pos.set(id, { x, depth })
    return x
  }
  roots.forEach(r => place(r, 0))
  const maxDepth = Math.max(0, ...[...pos.values()].map(p => p.depth))
  const nodes: MapNode[] = ids.map(id => {
    const prof = profiles.find(p => p.person_id === id)
    const r = prof ? roleOf(prof) : undefined
    const pp = pos.get(id)!
    return prof
      ? { id, kind: 'person', label: prof.name, sub: prof.title, role: r?.role ?? 'bystander', suspect: prof.suspect, profile: prof, x: pp.x * (NODE_W + GAP), y: pp.depth * ROW }
      : { id, kind: 'manager', label: info.get(id)?.label ?? id, sub: info.get(id)?.sub ?? '', x: pp.x * (NODE_W + GAP), y: pp.depth * ROW }
  })
  const edges: MapEdge[] = ids.filter(id => parent.get(id)).map(id => ({ from: parent.get(id)!, to: id, label: '', style: 'org', docs: [] }))

  // 2. what happened: entries, accounts and outside holders on the bottom row
  const things: MapNode[] = []
  const thing = (id: string, kind: NodeKind, label: string, sub: string) => {
    if (!things.some(t => t.id === id) && !nodes.some(n => n.id === id)) things.push({ id, kind, label, sub, x: 0, y: 0 })
    return id
  }
  const styleFor = (pid: string): MapEdge['style'] => {
    const n = nodes.find(x => x.id === pid)
    return n?.role === 'acted' || n?.role === 'received' ? 'acted' : n?.role === 'named' ? 'named' : n?.role === 'approved' ? 'approved' : 'routine'
  }
  const accountOfTx = new Map(flows.flatMap(f => f.entries.map(e => [e.tx, f.account] as const)))
  for (const s of steps.slice(0, 8)) {
    if (!s.ledger) continue
    const e = thing(s.transaction_id, 'entry', s.transaction_id, `${s.ledger.date} · ${money(s.ledger.amount)}`)
    const setBy = s.hard_links.find(l => l.link_type === 'APPROVAL_SET_BY_OTHER')
    const prep = idOf(s.ledger.preparer)
    if (prep) edges.push({ from: prep, to: e, label: 'keyed', style: styleFor(prep), docs: [], tx: s.transaction_id })
    const appr = idOf(s.ledger.approver)
    if (setBy) {
      const setter = idOf(setBy.person_hint)
      if (setter) edges.push({ from: setter, to: e, label: `approved as ${strip(s.ledger.approver).split(' ')[0]}`, style: 'acted', docs: setBy.document_ids, tx: s.transaction_id })
      if (appr) edges.push({ from: appr, to: e, label: 'named only', style: 'named', docs: setBy.document_ids, tx: s.transaction_id })
      if (setter && appr) edges.push({ from: setter, to: appr, label: 'used their id', style: 'acted', docs: setBy.document_ids })
    } else if (appr) edges.push({ from: appr, to: e, label: 'approved', style: styleFor(appr), docs: [], tx: s.transaction_id })
    for (const l of s.hard_links) {
      const m = LINK[l.link_type]
      const who = idOf(l.person_hint)
      if (!m || !who) continue
      const acct = /ACCT-\d+/.exec(l.detail)?.[0] ?? accountOfTx.get(s.transaction_id)
      const target = m[1] === 'account' && acct ? thing(acct, 'account', acct, 'bank account') : e
      edges.push({ from: who, to: target, label: m[0], style: l.strength === 'hard' || styleFor(who) === 'acted' ? 'acted' : 'routine', docs: l.document_ids, tx: s.transaction_id })
    }
    const acct = accountOfTx.get(s.transaction_id)
    if (acct) edges.push({ from: e, to: thing(acct, 'account', acct, 'bank account'), label: 'paid into', style: 'money', docs: [], tx: s.transaction_id })
  }
  for (const f of flows) if (f.holderKnown && things.some(t => t.id === f.account)) {
    const pid = idOf(f.holder)
    const h = pid && nodes.some(n => n.id === pid) ? pid : thing(`holder:${f.holder}`, 'holder', f.holder, 'account holder')
    edges.push({ from: f.account, to: h, label: 'held by', style: 'money', docs: [] })
  }
  // bottom rows: entries, then accounts, then holders, wrapped to the tree's width
  const perRow = Math.max(3, Math.floor(Math.max(slot, 3) * (NODE_W + GAP) / (THING_W + GAP)))
  const order: NodeKind[] = ['entry', 'account', 'holder']
  things.sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind))
  things.forEach((t, i) => { t.x = (i % perRow) * (THING_W + GAP); t.y = (maxDepth + 1) * ROW + 20 + Math.floor(i / perRow) * (THING_H + 90) })
  // merge parallel edges (keyed + approved by one person)
  const merged: MapEdge[] = []
  for (const e of edges) {
    const same = merged.find(m => m.from === e.from && m.to === e.to && m.style !== 'org')
    if (same && e.style !== 'org') { if (!same.label.includes(e.label)) same.label += ` · ${e.label}`; same.docs = [...new Set([...same.docs, ...e.docs])] } else merged.push({ ...e })
  }
  const all = [...nodes, ...things]
  const width = Math.max(...all.map(n => n.x + (n.kind === 'person' || n.kind === 'manager' ? NODE_W : THING_W)), 320)
  const height = Math.max(...all.map(n => n.y + (n.kind === 'person' || n.kind === 'manager' ? NODE_H : THING_H))) + 44
  return { nodes: all, edges: merged.filter(e => all.some(n => n.id === e.from) && all.some(n => n.id === e.to)), width, height }
}

// ---------- view ----------
const size = (n: MapNode) => n.kind === 'person' || n.kind === 'manager' ? [NODE_W, NODE_H] : [THING_W, THING_H]
const limitShort = (p?: Profile) => !p ? '' : p.unlimited ? 'unlimited' : p.approval_limit == null ? 'no limit set' : p.approval_limit === 0 ? 'no approval authority' : `limit ${money(p.approval_limit)}`

function useNarrow(px = 700) {
  const q = `(max-width: ${px}px)`
  const [narrow, setNarrow] = useState(() => typeof matchMedia !== 'undefined' && matchMedia(q).matches)
  useEffect(() => { const m = matchMedia(q); const f = () => setNarrow(m.matches); m.addEventListener('change', f); return () => m.removeEventListener('change', f) }, [q])
  return narrow
}

export default function CaseMap({ steps, profiles, roles, flows, onDoc, onEntry, onRecord }: {
  steps: Step[]; profiles: Profile[]; roles: PersonRole[]; flows: Flow[]
  onDoc: (id: string) => void; onEntry: (tx: string) => void; onRecord: (path: string) => void
}) {
  const map = useMemo(() => buildMap(steps, profiles, roles, flows), [steps, profiles, roles, flows])
  const [sel, setSel] = useState<string | null>(null)
  const [hover, setHover] = useState<string | null>(null)
  const narrow = useNarrow()
  const node = (id: string) => map.nodes.find(n => n.id === id)!
  const openEdge = (e: MapEdge) => e.docs.length ? onDoc(e.docs.find(d => !d.startsWith('rec:')) ?? e.docs[0]) : e.tx ? onEntry(e.tx) : undefined
  const selected = sel ? map.nodes.find(n => n.id === sel) : null
  const ids = new Set(profiles.map(p => p.person_id))
  if (!profiles.length) return null

  return (
    <section className="cp-section">
      <h2>Relationship map <span className="h2-hint">· where each person sits, what they may do, and what they did here</span></h2>
      <div className="card cmap">
        <div className="cmap-legend tl-small">
          <span><i className="ln acted" /> acted</span><span><i className="ln approved" /> approved</span><span><i className="ln named" /> named, did not act</span>
          <span><i className="ln routine" /> routine</span><span><i className="ln money" /> money</span><span><i className="ln org" /> reports to</span>
          <span className="muted">Click a person for their role and rights, a line for the document behind it.</span>
        </div>
        {narrow ? <MapList map={map} onPerson={setSel} onEdge={openEdge} /> : (
          <div className="cmap-scroll">
            <svg width={map.width + 20} height={map.height + 20} viewBox={`-10 -10 ${map.width + 20} ${map.height + 20}`} role="img" aria-label="Relationship map of the people in this case">
              {map.edges.map((e, i) => {
                const k = map.edges.slice(0, i).filter(o => o.from === e.from && o.style !== 'org').length
                const a = node(e.from), b = node(e.to)
                const [aw, ah] = size(a), [bw] = size(b)
                const x1 = a.x + aw / 2, y1 = a.y + ah, x2 = b.x + bw / 2, y2 = b.y
                const sameRow = Math.abs(a.y - b.y) < 10
                const up = !sameRow && y2 < y1
                const sy = up ? a.y : y1, ty = sameRow ? b.y + size(b)[1] : up ? b.y + size(b)[1] : y2
                const my = sameRow ? sy + 34 : (sy + ty) / 2
                const d = e.from === e.to ? '' : `M${x1},${sy} C${x1},${my} ${x2},${my} ${x2},${ty}`
                // label on the curve, staggered so labels leaving one person do not sit on top of each other
                const t = sameRow ? 0.5 : [0.5, 0.3, 0.7, 0.4, 0.6][k % 5]
                const bz = (p0: number, p1: number, p2: number, p3: number) => (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3
                const lx = bz(x1, x1, x2, x2), ly = sameRow ? my - 6 : bz(sy, my, my, ty)
                const lit = hover && (e.from === hover || e.to === hover)
                return (
                  <g key={i} className={`edge ${e.style} ${lit ? 'lit' : ''} ${hover && !lit ? 'dim' : ''}`} onClick={() => openEdge(e)}>
                    <path d={d} className="hit" />
                    <path d={d} className="ln" markerEnd={e.style === 'org' ? undefined : `url(#arrow-${e.style})`} />
                    {e.label && <foreignObject x={lx - 60} y={ly - 11} width={120} height={22}>
                      <div className={`elabel ${e.style}`} title={e.docs.length ? 'open the document' : e.tx ? 'open the ledger entry' : ''}>{e.label}</div>
                    </foreignObject>}
                  </g>
                )
              })}
              <defs>{['acted', 'approved', 'named', 'routine', 'money'].map(s => (
                <marker key={s} id={`arrow-${s}`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M0,0 L10,5 L0,10 z" className={`mk ${s}`} /></marker>))}</defs>
              {map.nodes.map(n => {
                const [w, h] = size(n)
                return (
                  <foreignObject key={n.id} x={n.x} y={n.y} width={w} height={h}>
                    <button className={`mnode k-${n.kind} ${n.role ? `r-${n.role}` : ''} ${n.suspect ? 'suspect' : ''} ${sel === n.id ? 'sel' : ''}`}
                      onMouseEnter={() => setHover(n.id)} onMouseLeave={() => setHover(null)}
                      onClick={() => n.kind === 'person' ? setSel(n.id) : n.kind === 'entry' ? onEntry(n.id) : undefined} title={n.label}>
                      <b>{n.label}</b><span>{n.sub}</span>
                      {n.profile && <span className="mn-meta">{limitShort(n.profile)}{n.profile.rights.length ? ` · ${n.profile.rights.slice(0, 2).join(', ')}${n.profile.rights.length > 2 ? '…' : ''}` : ''}</span>}
                      {n.role && <i className="mn-role">{roleInfo[n.role].label}</i>}
                    </button>
                  </foreignObject>
                )
              })}
            </svg>
          </div>
        )}
      </div>
      {selected?.profile && (
        <>
          <div className="scrim" onClick={() => setSel(null)} />
          <aside className="drawer" role="dialog" aria-label={selected.label}>
            <div className="drawer-head"><h3 style={{ fontFamily: 'inherit' }}>{selected.label}</h3><button className="x" onClick={() => setSel(null)} aria-label="Close">×</button></div>
            <div className="drawer-body">
              <p className="muted tl-small">{selected.profile.title}{selected.profile.department ? `, ${selected.profile.department}` : ''}{selected.role ? ` · ${roleInfo[selected.role].label} in this case` : ''}</p>
              <p className={`pp-dev ${selected.profile.deviates ? 'off' : ''}`}>{selected.profile.deviates ? '⚠ ' : ''}{selected.profile.deviations[0]}</p>
              <PersonBody p={selected.profile} ids={ids} onRecord={onRecord} />
            </div>
          </aside>
        </>
      )}
    </section>
  )
}

/** Phone width: the same map as a stacked list of people and what each did. */
function MapList({ map, onPerson, onEdge }: { map: ReturnType<typeof buildMap>; onPerson: (id: string) => void; onEdge: (e: MapEdge) => void }) {
  const name = (id: string) => map.nodes.find(n => n.id === id)?.label ?? id
  const people = map.nodes.filter(n => n.kind === 'person').sort((a, b) => Number(!!b.suspect) - Number(!!a.suspect))
  return (
    <div className="mlist">
      {people.map(n => {
        const out = map.edges.filter(e => e.from === n.id && e.style !== 'org')
        const boss = map.edges.find(e => e.style === 'org' && e.to === n.id)
        return (
          <div key={n.id} className={`mlist-row r-${n.role}`}>
            <button className="linkish" onClick={() => onPerson(n.id)}><b>{n.label}</b> <span className="muted">· {n.sub}</span></button>
            <span className="tl-small muted">{n.role ? roleInfo[n.role].label : ''}{boss ? ` · reports to ${name(boss.from)}` : ''} · {limitShort(n.profile)}</span>
            {out.length > 0 && <ul>{out.map((e, i) => <li key={i}><button className={`linkish elabel-inline ${e.style}`} onClick={() => onEdge(e)}>{e.label}</button> {name(e.to)}</li>)}</ul>}
          </div>
        )
      })}
      {map.edges.filter(e => e.style === 'money').map((e, i) => <p key={i} className="tl-small"><b>{name(e.from)}</b> {e.label} <b>{name(e.to)}</b></p>)}
    </div>
  )
}
