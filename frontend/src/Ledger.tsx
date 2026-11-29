import { useEffect, useMemo, useState } from 'react'
import { get } from './api'
import EntryDrawer from './EntryPanel'
import { money, sourceLabel } from './format'

type Row = {
  entry_number: string; date: string; source: string; doc: string; memo: string; amount: number; prep: string; prep_id: string
  appr: string; appr_id: string; accounts: string[]; rules: string[]; counterparty: string; held: boolean
}
type Page = { total: number; total_amount: number; offset: number; limit: number; page_amount: number; rows: Row[] }
type Facets = { sources: string[]; rules: { rule: string; title: string; hits: number }[]; accounts: string[]; range: { first: string; last: string } }
type Person = { person_id: string; name: string; title: string }

/** Filter keys, as they appear in the link (#ledger?person_id=p-00042&flagged=1). */
const KEYS = ['q', 'date_from', 'date_to', 'source', 'account', 'person_id', 'person_role', 'counterparty', 'amount_min', 'amount_max', 'flagged', 'rule', 'held', 'sort', 'page'] as const
type F = Partial<Record<(typeof KEYS)[number], string>>
const LIMIT = 50

/** A link that opens the Ledger with these filters, e.g. ledgerLink({ person_id }) for "see all of Laura's entries". */
export function ledgerLink(f: F): string {
  const p = new URLSearchParams(Object.entries(f).filter(([, v]) => v) as [string, string][])
  return `#ledger?${p}`
}
export function openLedger(f: F) { location.hash = ledgerLink(f) }

const fromHash = (): F => {
  const h = location.hash
  if (!h.startsWith('#ledger')) return {}
  const p = new URLSearchParams(h.split('?')[1] ?? '')
  return Object.fromEntries(KEYS.filter(k => p.get(k)).map(k => [k, p.get(k)!])) as F
}

export default function Ledger({ runId, onSpent }: { runId: string; onSpent: () => void }) {
  const [f, setF] = useState<F>(fromHash)
  const [q, setQ] = useState(f.q ?? '')
  const [data, setData] = useState<Page | null>(null)
  const [facets, setFacets] = useState<Facets | null>(null)
  const [people, setPeople] = useState<Person[]>([])
  const [entry, setEntry] = useState<string | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(() => Object.keys(fromHash()).some(k => k !== 'q' && k !== 'sort' && k !== 'page'))

  useEffect(() => { get<Facets>('/api/ledger/facets').then(setFacets).catch(() => {}) }, [])
  useEffect(() => { get<{ people: Person[] }>(`/api/runs/${runId}/org`).then(r => setPeople(r.people)).catch(() => {}) }, [runId])
  useEffect(() => { const on = () => { if (location.hash.startsWith('#ledger')) { const n = fromHash(); setF(n); setQ(n.q ?? '') } }; addEventListener('hashchange', on); return () => removeEventListener('hashchange', on) }, [])
  useEffect(() => { const t = setTimeout(() => setF(x => (x.q ?? '') === q ? x : { ...x, q, page: '' }), 300); return () => clearTimeout(t) }, [q])

  const set = (k: keyof F, v: string) => setF(x => ({ ...x, [k]: v, ...(k === 'page' ? {} : { page: '' }) }))
  const pageNo = Number(f.page || 1)
  useEffect(() => {
    history.replaceState(null, '', ledgerLink(f))
    const p = new URLSearchParams()
    for (const [k, v] of Object.entries(f)) if (v && k !== 'page' && k !== 'rule' && k !== 'source') p.set(k, v)
    if (f.source) p.append('source', f.source)
    if (f.rule) p.append('rule', f.rule)
    if (f.held) p.set('held', 'true')
    if (f.flagged) p.set('flagged', 'true')
    p.set('run_id', runId); p.set('offset', String((pageNo - 1) * LIMIT)); p.set('limit', String(LIMIT))
    setBusy(true)
    get<Page>(`/api/ledger/entries?${p}`).then(d => { setData(d); setErr('') }).catch(e => setErr(String(e))).finally(() => setBusy(false))
  }, [f, runId, pageNo])

  const ruleTitle = useMemo(() => Object.fromEntries((facets?.rules ?? []).map(r => [r.rule, r.title])), [facets])
  const personName = people.find(p => p.person_id === f.person_id)?.name
  const active = KEYS.filter(k => f[k] && !['q', 'sort', 'page'].includes(k)).length
  const pages = data ? Math.max(1, Math.ceil(data.total / LIMIT)) : 1

  return (
    <div className="ledger">
      <input className="search" placeholder="Search the ledger: memo, document number, person or entry number…" value={q} onChange={e => setQ(e.target.value)} autoFocus />
      <div className="lg-bar">
        <button className="btn" onClick={() => setOpen(o => !o)} aria-expanded={open}>Filters{active ? ` (${active})` : ''}</button>
        {active > 0 && <button className="linkish tl-small" onClick={() => { setF({ sort: f.sort }); setQ('') }}>Clear all filters</button>}
        <label className="tl-small lg-sort">Sort by <select value={f.sort || 'date_desc'} onChange={e => set('sort', e.target.value)}>
          <option value="date_desc">Newest first</option><option value="date_asc">Oldest first</option>
          <option value="amount_desc">Largest amount</option><option value="amount_asc">Smallest amount</option></select></label>
      </div>
      {open && (
        <div className="card lg-filters">
          <label className="field">From<input type="date" className="search" value={f.date_from ?? ''} min={facets?.range.first} max={facets?.range.last} onChange={e => set('date_from', e.target.value)} /></label>
          <label className="field">To<input type="date" className="search" value={f.date_to ?? ''} min={facets?.range.first} max={facets?.range.last} onChange={e => set('date_to', e.target.value)} /></label>
          <label className="field">Type of entry<select className="search" value={f.source ?? ''} onChange={e => set('source', e.target.value)}>
            <option value="">All types</option>{facets?.sources.map(s => <option key={s} value={s}>{sourceLabel(s)}{sourceLabel(s) !== s ? ` (${s})` : ''}</option>)}</select></label>
          <label className="field">Account<input className="search" list="lg-accounts" value={f.account ?? ''} onChange={e => set('account', e.target.value)} placeholder="Any account" />
            <datalist id="lg-accounts">{facets?.accounts.map(a => <option key={a} value={a} />)}</datalist></label>
          <label className="field">Person<input className="search" list="lg-people" defaultValue={personName ? `${personName} · ${f.person_id}` : f.person_id ?? ''} key={`${f.person_id ?? ''}|${personName ?? ''}`}
            placeholder="Name of who keyed or approved" onChange={e => { const id = e.target.value.match(/p-\d+/)?.[0]; if (id || !e.target.value) set('person_id', id ?? '') }} />
            <datalist id="lg-people">{people.map(p => <option key={p.person_id} value={`${p.name} · ${p.person_id}`}>{p.title}</option>)}</datalist></label>
          <label className="field">…who<select className="search" value={f.person_role || 'either'} onChange={e => set('person_role', e.target.value)} disabled={!f.person_id}>
            <option value="either">keyed or approved</option><option value="keyed">keyed it</option><option value="approved">approved it</option></select></label>
          <label className="field">Supplier, customer or payee<input className="search" value={f.counterparty ?? ''} onChange={e => set('counterparty', e.target.value)} placeholder="Part of the name" /></label>
          <label className="field">Amount from<input type="number" min="0" className="search" value={f.amount_min ?? ''} onChange={e => set('amount_min', e.target.value)} /></label>
          <label className="field">Amount to<input type="number" min="0" className="search" value={f.amount_max ?? ''} onChange={e => set('amount_max', e.target.value)} /></label>
          <label className="field">Flagged by a rule<select className="search" value={f.rule ? f.rule : f.flagged ? '*' : ''} onChange={e => setF(x => ({ ...x, flagged: e.target.value ? '1' : '', rule: e.target.value === '*' ? '' : e.target.value, page: '' }))}>
            <option value="">Flagged or not</option><option value="*">Flagged by any rule</option>
            {facets?.rules.map(r => <option key={r.rule} value={r.rule}>{r.title} ({r.hits})</option>)}</select></label>
          <label className="confirm"><input type="checkbox" checked={!!f.held} onChange={e => set('held', e.target.checked ? '1' : '')} /> Only entries whose documents this run holds</label>
        </div>
      )}
      {err && <div className="notice">{err}</div>}
      {data && (
        <p className="hint lg-sum">
          <b>{data.total.toLocaleString()}</b> entries{active || f.q ? ' match' : ''} · <b>{money(data.total_amount)}</b> in total
          {data.total > 0 && <> · showing {(data.offset + 1).toLocaleString()}–{(data.offset + data.rows.length).toLocaleString()} (this page {money(data.page_amount)})</>}
          {busy && <span className="muted"> · updating…</span>}
        </p>
      )}
      <table>
        <tbody>
          {data?.rows.map(h => (
            <tr key={h.entry_number} onClick={() => setEntry(h.entry_number)}>
              <td style={{ width: 150 }}><div style={{ fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 12 }}>{h.entry_number}</div><div className="muted">{h.date}</div>
                {h.held && <span className="lg-held" title="This run holds the documents">documents held</span>}</td>
              <td><div>{h.memo}</div>
                <div className="muted">{sourceLabel(h.source)} · keyed by {h.prep || '—'}{h.appr && ` · approved by ${h.appr}`}{h.counterparty && ` · ${h.counterparty}`}</div>
                {h.rules.length > 0 && <div className="lg-rules">{h.rules.map(r => <span key={r} className="sev med" title={r}>{ruleTitle[r] || r}</span>)}</div>}</td>
              <td className="num">{money(h.amount)}</td>
            </tr>
          ))}
          {data && !data.rows.length && <tr><td colSpan={3} className="muted">No entries match these filters.</td></tr>}
        </tbody>
      </table>
      {data && data.total > LIMIT && (
        <div className="lg-pager">
          <button className="btn" disabled={pageNo <= 1} onClick={() => set('page', String(pageNo - 1))}>← Previous</button>
          <span className="tl-small">Page {pageNo.toLocaleString()} of {pages.toLocaleString()}</span>
          <button className="btn" disabled={pageNo >= pages} onClick={() => set('page', String(pageNo + 1))}>Next →</button>
        </div>
      )}
      {entry && <EntryDrawer entry={entry} runId={runId} onClose={() => setEntry(null)} onSpent={() => { onSpent(); setF(x => ({ ...x })) }} />}
    </div>
  )
}
