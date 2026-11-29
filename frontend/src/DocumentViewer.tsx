import { useEffect, useMemo, useRef, useState } from 'react'
import { get } from './api'

export type ViewDoc = {
  document_id: string; filename?: string; kind?: string; transaction_id?: string
  shows?: { statement: string; red_flag: boolean }[]
}
type Kind = 'pdf' | 'html' | 'csv' | 'image' | 'text' | 'other'

const isRec = (id: string) => id.startsWith('rec:')
export const docUrl = (id: string) => isRec(id)
  ? `/api/records/file/${id.slice(4).split('/').map(encodeURIComponent).join('/')}`
  : `/api/documents/${encodeURIComponent(id)}`
const kindOf = (name = ''): Kind => {
  const ext = name.toLowerCase().split('.').pop() ?? ''
  return ext === 'pdf' ? 'pdf' : ['html', 'htm'].includes(ext) ? 'html' : ext === 'csv' ? 'csv'
    : ['jpg', 'jpeg', 'png', 'gif', 'webp'].includes(ext) ? 'image' : ext === 'txt' ? 'text' : 'other'
}
const pretty = (s = '') => s.replace(/[_-]+/g, ' ').replace(/\.\w+$/, '').replace(/^\w/, c => c.toUpperCase())

/** Terms worth finding in a document: account and person ids, amounts, dates and names from the claim. */
export function terms(claim = ''): string[] {
  const t = [...claim.matchAll(/ACCT-\d+|p-\d{5}|\d{1,3}(?:,\d{3})*\.\d{2}|\d{4}-\d{2}-\d{2}|[A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+|[A-Z]{2,}-[\w-]+/g)].map(m => m[0])
  return [...new Set(t.flatMap(x => /^\d/.test(x) && x.includes(',') ? [x, x.replace(/,/g, '')] : [x]))]
}
const termRe = (words: string[]) => words.length ? new RegExp(`(${words.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi') : null

/** One viewer for every document: the original rendered inline (PDF, HTML, image, CSV), the AI's facts above it,
 *  the claim's terms highlighted with "next match", and the other documents of the entry or case one click away. */
export default function DocumentViewer({ docs, start = 0, highlight, onClose }: {
  docs: ViewDoc[]; start?: number; highlight?: string; onClose: () => void
}) {
  const [i, setI] = useState(Math.min(Math.max(start, 0), Math.max(docs.length - 1, 0)))
  const [meta, setMeta] = useState<Record<string, { filename: string; text: string | null }>>({})
  const d = docs[i]
  const words = useMemo(() => terms(highlight), [highlight])
  useEffect(() => {
    if (!d || isRec(d.document_id) || meta[d.document_id]) return
    get<{ filename: string; text: string | null }>(`/api/documents/${encodeURIComponent(d.document_id)}/text`)
      .then(m => setMeta(x => ({ ...x, [d.document_id]: m }))).catch(() => setMeta(x => ({ ...x, [d.document_id]: { filename: d.filename || d.document_id, text: null } })))
  }, [d, meta])
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest('input, textarea, select')) return
      if (e.key === 'Escape') onClose()
      if (e.key === 'ArrowRight' && e.altKey) setI(x => Math.min(x + 1, docs.length - 1))
      if (e.key === 'ArrowLeft' && e.altKey) setI(x => Math.max(x - 1, 0))
    }
    addEventListener('keydown', on); return () => removeEventListener('keydown', on)
  }, [docs.length, onClose])
  if (!d) return null
  const name = isRec(d.document_id) ? d.document_id.slice(4) : (d.filename && d.filename !== d.document_id ? d.filename : meta[d.document_id]?.filename) || ''
  const kind = kindOf(name)
  const url = docUrl(d.document_id)

  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="drawer dv" role="dialog" aria-label={name || d.document_id}>
        <div className="drawer-head">
          <h3 style={{ fontFamily: 'inherit' }}>{pretty(d.kind || name.split('/').pop() || d.document_id)}</h3>
          <button className="x" onClick={onClose} aria-label="Close">×</button>
        </div>
        {docs.length > 1 && (
          <nav className="dv-tabs" aria-label="Documents">
            <button className="btn" disabled={i === 0} onClick={() => setI(i - 1)} aria-label="Previous document">←</button>
            <div className="dv-tablist">{docs.map((x, k) => (
              <button key={x.document_id + k} className={`dv-tab ${k === i ? 'on' : ''}`} onClick={() => setI(k)} title={x.filename || x.document_id}>
                {pretty(x.kind || (x.filename && x.filename !== x.document_id ? x.filename : meta[x.document_id]?.filename) || x.document_id.slice(0, 14))}</button>))}</div>
            <span className="tl-small muted">{i + 1} of {docs.length}</span>
            <button className="btn" disabled={i === docs.length - 1} onClick={() => setI(i + 1)} aria-label="Next document">→</button>
          </nav>
        )}
        <div className="drawer-body dv-body">
          <p className="muted tl-small">{name || '…'} · {d.document_id}{d.transaction_id ? ` · behind ${d.transaction_id}` : ''}</p>
          {!!d.shows?.length && <div className="summary"><b>What this document shows</b><ul className="why">{d.shows.map((x, k) => <li key={k} className={x.red_flag ? 'flagtext' : ''}>{x.statement}</li>)}</ul></div>}
          {highlight && !words.length && <p className="tl-small muted">No ids, amounts or names in this claim to highlight: read the facts above.</p>}
          {!name ? <p className="muted">Loading…</p>
            : kind === 'pdf' ? <PdfView key={url} url={url} words={words} />
            : kind === 'html' ? <HtmlView key={url} url={url} words={words} />
            : kind === 'csv' ? <CsvView key={url} url={url} words={words} />
            : kind === 'image' ? <ImageView key={url} url={url} alt={name} />
            : <TextView key={url} url={url} plain={kind === 'text'} words={words} fallback={meta[d.document_id]?.text} />}
          <div className="tl-buttons"><a className="btn" href={`${url}?download=1`} download>Download the original</a></div>
        </div>
      </aside>
    </>
  )
}

/** "3 matches · Next match" for the claim's terms. */
function Matches({ n, at, onNext }: { n: number; at: number; onNext: () => void }) {
  if (!n) return null
  return <div className="dv-matches tl-small"><mark>{n} match{n > 1 ? 'es' : ''}</mark>{at >= 0 && <span className="muted">· {at + 1} of {n}</span>}
    <button className="btn" onClick={onNext}>Next match ↓</button></div>
}

function useFetched<T>(url: string, how: (r: Response) => Promise<T>) {
  const [v, setV] = useState<T | null>(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    let live = true
    if (!url) return
    fetch(url, { credentials: 'same-origin' }).then(r => { if (!r.ok) throw new Error(`${r.status}`); return how(r) })
      .then(x => live && setV(x)).catch(e => live && setErr(`Could not load the document (${e.message}).`))
    return () => { live = false }
  }, [url])  // eslint-disable-line react-hooks/exhaustive-deps
  return [v, err] as const
}

// ---------------------------------------------------------------- HTML

/** The original HTML in a sandboxed frame: scripts never run (no allow-scripts, a CSP meta, script tags and handlers removed).
 *  allow-same-origin without scripts lets us highlight and scroll to matches inside it. */
function HtmlView({ url, words }: { url: string; words: string[] }) {
  const [html, err] = useFetched(url, r => r.text())
  const frame = useRef<HTMLIFrameElement>(null)
  const [n, setN] = useState(0)
  const [at, setAt] = useState(-1)
  const [h, setH] = useState(480)
  const doc = useMemo(() => html == null ? '' : sanitize(html, words), [html, words])
  const onLoad = () => {
    const d = frame.current?.contentDocument
    if (!d) return
    setN(d.querySelectorAll('mark.fp-hl').length)
    setH(Math.min(Math.max(d.documentElement.scrollHeight + 24, 240), 2400))
  }
  const next = () => {
    const marks = [...(frame.current?.contentDocument?.querySelectorAll('mark.fp-hl') ?? [])]
    if (!marks.length) return
    const k = (at + 1) % marks.length
    marks.forEach((m, j) => m.classList.toggle('cur', j === k))
    const r = marks[k].getBoundingClientRect(), fr = frame.current!.getBoundingClientRect()
    frame.current!.closest('.dv-body')?.scrollBy({ top: fr.top + r.top - 160, behavior: 'smooth' })
    setAt(k)
  }
  if (err) return <div className="notice">{err}</div>
  if (html == null) return <p className="muted">Loading…</p>
  return <>
    <Matches n={n} at={at} onNext={next} />
    <iframe ref={frame} className="dv-html" sandbox="allow-same-origin" srcDoc={doc} onLoad={onLoad} style={{ height: h }} title="Document" referrerPolicy="no-referrer" />
  </>
}

export function sanitize(html: string, words: string[]): string {
  const d = new DOMParser().parseFromString(html, 'text/html')
  d.querySelectorAll('script, iframe, frame, object, embed, link, meta, base, form').forEach(e => e.remove())
  d.querySelectorAll('*').forEach(e => {
    for (const a of [...e.attributes]) {
      if (/^on/i.test(a.name) || /^\s*javascript:/i.test(a.value) || (a.name === 'src' && !/^data:/i.test(a.value))) e.removeAttribute(a.name)
    }
  })
  const re = termRe(words)
  if (re) {
    const walk = d.createTreeWalker(d.body, NodeFilter.SHOW_TEXT)
    const hits: Text[] = []
    while (walk.nextNode()) { const t = walk.currentNode as Text; re.lastIndex = 0; if (re.test(t.data)) hits.push(t) }
    for (const t of hits) {
      const frag = d.createDocumentFragment()
      t.data.split(re).forEach((part, k) => {
        if (k % 2) { const m = d.createElement('mark'); m.className = 'fp-hl'; m.textContent = part; frag.append(m) } else if (part) frag.append(part)
      })
      t.replaceWith(frag)
    }
  }
  const head = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">`
    + '<style>body{font:14px/1.5 system-ui,sans-serif;margin:12px;color:#111;background:#fff}mark.fp-hl{background:#ffe066}mark.fp-hl.cur{background:#ff9f1c;outline:2px solid #ff9f1c}table{border-collapse:collapse}td,th{border:1px solid #ddd;padding:3px 6px}</style>'
  return `<!doctype html><html><head>${head}${d.head.innerHTML}</head><body>${d.body.innerHTML}</body></html>`
}

// ---------------------------------------------------------------- PDF

type PdfDoc = import('pdfjs-dist').PDFDocumentProxy
async function pdfjs() {
  const lib = await import('pdfjs-dist')
  const worker = (await import('pdfjs-dist/build/pdf.worker.min.mjs?url')).default
  lib.GlobalWorkerOptions.workerSrc = worker
  return lib
}

/** PDF drawn with pdf.js (bundled) onto a canvas, with a selectable text layer, pages, zoom and matches. */
function PdfView({ url, words }: { url: string; words: string[] }) {
  const [buf, err] = useFetched(url, r => r.arrayBuffer())
  const [pdf, setPdf] = useState<PdfDoc | null>(null)
  const [page, setPage] = useState(1)
  const [zoom, setZoom] = useState(0)  // 0 = fit the width
  const [hits, setHits] = useState<number[]>([])  // pages with a match, in order (repeated per match)
  const [at, setAt] = useState(-1)
  const [perr, setPerr] = useState('')
  const box = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const text = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!buf) return
    let live = true
    pdfjs().then(lib => lib.getDocument({ data: new Uint8Array(buf), isEvalSupported: false }).promise).then(async p => {
      if (!live) return
      setPdf(p)
      const re = termRe(words), found: number[] = []
      if (re) for (let k = 1; k <= Math.min(p.numPages, 60); k++) {
        const t = (await (await p.getPage(k)).getTextContent()).items.map(x => ('str' in x ? x.str : '')).join(' ')
        found.push(...Array((t.match(re) ?? []).length).fill(k))
      }
      if (live) { setHits(found); if (found.length) setPage(found[0]) }
    }).catch(e => live && setPerr(`This PDF could not be drawn (${e.message}). Use “Download the original”.`))
    return () => { live = false }
  }, [buf, words])

  useEffect(() => {
    if (!pdf || !canvas.current || !text.current || !box.current) return
    let live = true, task: { cancel: () => void } | null = null
    ;(async () => {
      const lib = await pdfjs()
      const pg = await pdf.getPage(page)
      const base = pg.getViewport({ scale: 1 })
      const scale = zoom || Math.max(0.4, (box.current!.clientWidth - 4) / base.width)
      const vp = pg.getViewport({ scale })
      const ratio = window.devicePixelRatio || 1
      const c = canvas.current!
      c.width = Math.floor(vp.width * ratio); c.height = Math.floor(vp.height * ratio)
      c.style.width = `${Math.floor(vp.width)}px`; c.style.height = `${Math.floor(vp.height)}px`
      const r = pg.render({ canvasContext: c.getContext('2d')!, viewport: vp, transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined })
      task = r
      await r.promise
      if (!live) return
      const layer = text.current!
      layer.replaceChildren()
      layer.parentElement!.style.setProperty('--scale-factor', String(scale))
      const tl = new lib.TextLayer({ textContentSource: await pg.getTextContent(), container: layer, viewport: vp })
      await tl.render()
      const re = termRe(words)
      if (re) layer.querySelectorAll('span').forEach(s => { re.lastIndex = 0; if (re.test(s.textContent ?? '')) s.classList.add('fp-hl') })
      layer.querySelector('.fp-hl.cur, .fp-hl')?.scrollIntoView({ block: 'center' })
    })().catch(e => {
      if (e?.name === 'RenderingCancelledException') return
      console.warn('[pdf]', e)
      if (live) setPerr(String(e.message || e))
    })
    return () => { live = false; task?.cancel() }
  }, [pdf, page, zoom, words])

  const next = () => { if (!hits.length) return; const k = (at + 1) % hits.length; setAt(k); setPage(hits[k]) }
  if (err || perr) return <div className="notice">{err || perr}</div>
  if (!pdf) return <p className="muted">Drawing the PDF…</p>
  const fit = () => setZoom(0)
  const cur = zoom || 1
  return <>
    <Matches n={hits.length} at={at} onNext={next} />
    <div className="dv-tools">
      <button className="btn" disabled={page <= 1} onClick={() => setPage(page - 1)}>← Page</button>
      <span className="tl-small">Page {page} of {pdf.numPages}</span>
      <button className="btn" disabled={page >= pdf.numPages} onClick={() => setPage(page + 1)}>Page →</button>
      <span className="dv-sp" />
      <button className="btn" onClick={() => setZoom(Math.max(0.5, (zoom || cur) - 0.25))} aria-label="Zoom out">−</button>
      <button className="btn" onClick={fit}>Fit width</button>
      <button className="btn" onClick={() => setZoom(Math.min(4, (zoom || 1.25) + 0.25))} aria-label="Zoom in">+</button>
    </div>
    <div ref={box} className="dv-pdf">
      <div className="dv-page"><canvas ref={canvas} /><div ref={text} className="textLayer" /></div>
    </div>
  </>
}

// ---------------------------------------------------------------- image

/** A receipt or scan: zoom with the buttons, pan by dragging. */
function ImageView({ url, alt }: { url: string; alt: string }) {
  const [zoom, setZoom] = useState(0)  // 0 = fit
  const box = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; y: number; l: number; t: number } | null>(null)
  return <>
    <div className="dv-tools">
      <button className="btn" onClick={() => setZoom(z => Math.max(0.25, (z || 1) - 0.25))} aria-label="Zoom out">−</button>
      <button className="btn" onClick={() => setZoom(0)}>Fit</button>
      <button className="btn" onClick={() => setZoom(z => Math.min(5, (z || 1) + 0.5))} aria-label="Zoom in">+</button>
      <span className="tl-small muted">{zoom ? `${Math.round(zoom * 100)}% · drag to move` : 'Fitted to the panel'}</span>
    </div>
    <div ref={box} className={`dv-img ${zoom ? 'zoomed' : ''}`}
      onPointerDown={e => { if (!zoom || !box.current) return; drag.current = { x: e.clientX, y: e.clientY, l: box.current.scrollLeft, t: box.current.scrollTop }; box.current.setPointerCapture(e.pointerId) }}
      onPointerMove={e => { const d = drag.current; if (d && box.current) { box.current.scrollLeft = d.l - (e.clientX - d.x); box.current.scrollTop = d.t - (e.clientY - d.y) } }}
      onPointerUp={() => { drag.current = null }}>
      <img src={url} alt={alt} draggable={false} style={zoom ? { width: `${zoom * 100}%`, maxWidth: 'none' } : undefined} />
    </div>
  </>
}

// ---------------------------------------------------------------- CSV

export function parseCsv(text: string): string[][] {
  const rows: string[][] = []; let row: string[] = [], cell = '', q = false
  for (let k = 0; k < text.length; k++) {
    const ch = text[k]
    if (q) { if (ch === '"') { if (text[k + 1] === '"') { cell += '"'; k++ } else q = false } else cell += ch }
    else if (ch === '"') q = true
    else if (ch === ',') { row.push(cell); cell = '' }
    else if (ch === '\n' || ch === '\r') { if (ch === '\r' && text[k + 1] === '\n') k++; row.push(cell); rows.push(row); row = []; cell = '' }
    else cell += ch
  }
  if (cell || row.length) { row.push(cell); rows.push(row) }
  return rows
}

/** Record CSVs open with a "key,value" block, a blank line, then the table (as the loader reads them). */
export function splitCsv(rows: string[][]): { meta: [string, string][]; table: string[][] } {
  const blank = rows.findIndex(r => r.every(c => !c.trim()))
  if (blank > 0 && blank < 40 && rows.slice(0, blank).every(r => r.filter(c => c.trim()).length <= 2) && rows.length > blank + 1)
    return { meta: rows.slice(0, blank).map(r => [r[0] ?? '', r[1] ?? '']), table: rows.slice(blank + 1).filter(r => r.some(c => c.trim())) }
  return { meta: [], table: rows.filter(r => r.some(c => c.trim())) }
}

/** A statement, change history or list as a table: sticky headers, search, and the rows the claim refers to highlighted. */
function CsvView({ url, words }: { url: string; words: string[] }) {
  const [text, err] = useFetched(url, r => r.text())
  const [q, setQ] = useState('')
  const [only, setOnly] = useState(false)
  const [at, setAt] = useState(-1)
  const box = useRef<HTMLDivElement>(null)
  const { meta, table } = useMemo(() => splitCsv(parseCsv(text ?? '')), [text])
  const re = useMemo(() => termRe(words), [words])
  const [head, ...body] = table
  const hit = (r: string[]) => !!re && r.some(c => { re.lastIndex = 0; return re.test(c) })
  const shown = body.map((r, k) => ({ r, k })).filter(({ r }) => (!q.trim() || r.join(' ').toLowerCase().includes(q.trim().toLowerCase())) && (!only || hit(r)))
  const hitRows = shown.filter(({ r }) => hit(r)).map(({ k }) => k)
  const next = () => {
    if (!hitRows.length) return
    const k = (at + 1) % hitRows.length; setAt(k)
    box.current?.querySelector(`[data-row="${hitRows[k]}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }
  const cell = (c: string) => {
    if (!re) return c
    return c.split(re).map((p, j) => j % 2 ? <mark key={j}>{p}</mark> : p)
  }
  if (err) return <div className="notice">{err}</div>
  if (text == null) return <p className="muted">Loading…</p>
  return <>
    {meta.length > 0 && <dl className="dv-meta">{meta.map(([k, v], j) => <div key={j}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>}
    <div className="dv-tools">
      <input className="search" value={q} onChange={e => setQ(e.target.value)} placeholder={`Search ${body.length} row${body.length === 1 ? "" : "s"}`} aria-label="Search rows" />
      {re && <label className="confirm tl-small"><input type="checkbox" checked={only} onChange={e => setOnly(e.target.checked)} /> Only matching rows</label>}
    </div>
    <Matches n={hitRows.length} at={at} onNext={next} />
    <div ref={box} className="dv-csv">
      <table>
        {head && <thead><tr>{head.map((h, j) => <th key={j}>{h}</th>)}</tr></thead>}
        <tbody>{shown.map(({ r, k }) => <tr key={k} data-row={k} className={`${hit(r) ? 'hl' : ''} ${hitRows[at] === k ? 'cur' : ''}`}>{r.map((c, j) => <td key={j}>{cell(c)}</td>)}</tr>)}</tbody>
      </table>
      {!shown.length && <p className="muted tl-small">No rows match.</p>}
    </div>
  </>
}

// ---------------------------------------------------------------- text / other

function TextView({ url, plain, words, fallback }: { url: string; plain: boolean; words: string[]; fallback?: string | null }) {
  const [text, err] = useFetched(plain ? url : '', r => r.text())
  const t = plain ? text : fallback
  const ref = useRef<HTMLPreElement>(null)
  useEffect(() => { ref.current?.querySelector('mark')?.scrollIntoView({ block: 'center' }) }, [t])
  if (plain && err) return <div className="notice">{err}</div>
  if (!t) return <p className="muted">This file type cannot be shown here. Use “Download the original”.</p>
  const re = termRe(words)
  return <pre ref={ref} className="doctext">{re ? t.split(re).map((p, j) => j % 2 ? <mark key={j}>{p}</mark> : p) : t}</pre>
}

// ---------------------------------------------------------------- open from anywhere

type OpenEvent = { docs: ViewDoc[]; start: number; highlight?: string }
/** Open documents in the shared viewer from any page (one viewer, mounted once in the app). */
export function openDocuments(docs: ViewDoc[], start = 0, highlight?: string) {
  if (docs.length) window.dispatchEvent(new CustomEvent<OpenEvent>('fp:open-docs', { detail: { docs, start, highlight } }))
}
export const openRecordFile = (path: string) => openDocuments([{ document_id: `rec:${path.replace(/^rec:/, '')}`, kind: 'company_record' }])

export function DocumentHost() {
  const [open, setOpen] = useState<OpenEvent | null>(null)
  useEffect(() => {
    const on = (e: Event) => setOpen((e as CustomEvent<OpenEvent>).detail)
    addEventListener('fp:open-docs', on); return () => removeEventListener('fp:open-docs', on)
  }, [])
  if (!open) return null
  return <DocumentViewer key={`${open.docs.map(d => d.document_id).join()}|${open.start}|${open.highlight ?? ''}`} docs={open.docs} start={open.start} highlight={open.highlight} onClose={() => setOpen(null)} />
}
