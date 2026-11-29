// Plain-language views derived from a case file: the story, where the money went, who did what,
// how strong the evidence is, the for-and-against trial and what to check next. Pure functions, no fetching.
import { money, sourceLabel } from './format'

export type Doc = { document_id: string; filename: string; kind?: string; shows?: { statement: string; red_flag: boolean }[]; cited?: boolean; transaction_id?: string }
export type Check = { met: boolean; evidence: string; documents: Doc[] }
export type Link = { link_type: string; strength: string; person_hint: string; detail: string; document_ids: string[] }
export type StepPerson = { name: string; person_id: string; involvement: string; knowing_involvement: boolean }
export type Step = {
  transaction_id: string; held: boolean; summary: string; hard_links: Link[]; documents: Doc[]; people?: StepPerson[]
  ledger: { date: string; source: string; memo: string; amount: number; preparer: string; approver: string } | null
}
type CaseLike = {
  verdict: 'suggested' | 'review' | 'unfinished' | 'dismissed'; reason: string
  person: { person_id: string; name: string }
  checks: { knowledge: Check; money_link: Check; concealment: Check }
  money_link_from_document: string
  bystanders: { name: string; why_not: string }[]
  trail: Step[]
  draft: { transaction_ids: string[]; document_ids: string[] }
  assessment: Record<string, unknown>
  trial?: unknown
  scheme_kind?: SchemeKind
  motive?: { met: boolean; evidence: string; document_ids?: string[] }
}
export type SchemeKind = 'money_taken' | 'books_misstated' | 'none'
/** Books made to look better (cut-off, unshipped sales, capitalised costs, stock, write-offs): nobody pockets money, the motive replaces the money link. */
export const isBooks = (c: { scheme_kind?: string; assessment?: Record<string, unknown>; trial?: unknown }) =>
  (c.scheme_kind ?? (c.assessment?.scheme_kind as string | undefined) ?? ((c.trial ?? c.assessment?.trial) as { scheme_kind?: string } | undefined)?.scheme_kind) === 'books_misstated'
/** A company record cited as evidence ("rec:<path in the records zip>"), not a document received for an entry. */
export const isRecord = (id = '') => id.startsWith('rec:')
export const recordUrl = (id: string) => `/api/records/file/${id.replace(/^rec:/, '').split('/').map(encodeURIComponent).join('/')}`

const ACCT = /ACCT-\d+/g
const stripId = (s = '') => s.replace(/\s*\(p-\d+\)/g, '').trim()
const sameName = (a = '', b = '') => stripId(a).toLowerCase() === stripId(b).toLowerCase()

/** Entries the case actually rests on: the ones it cites and holds paperwork for; else every held one. */
export function caseSteps(c: CaseLike): Step[] {
  const cited = new Set(c.draft.transaction_ids)
  const held = c.trail.filter(s => s.held)
  const mine = held.filter(s => cited.has(s.transaction_id))
  return mine.length ? mine : held
}

/** Every document in the case, by id, so ids in other fields can be shown as clickable chips. */
export function docIndex(c: CaseLike): Record<string, Doc> {
  const out: Record<string, Doc> = {}
  for (const s of c.trail) for (const d of s.documents) out[d.document_id] = { ...d, transaction_id: s.transaction_id }
  for (const k of Object.values(c.checks)) for (const d of k.documents) out[d.document_id] ??= d
  return out
}
export const docsFor = (ids: unknown, idx: Record<string, Doc>): Doc[] =>
  (Array.isArray(ids) ? ids : []).map(x => typeof x === 'string' ? (idx[x] ?? (isRecord(x) ? { document_id: x, filename: x.slice(4), kind: 'company_record' } : { document_id: x, filename: x }))
    : x && typeof x === 'object' && 'document_id' in x ? (x as Doc) : null).filter((d): d is Doc => !!d)

// ---------- story ----------
export type StoryEvent = { date: string; who: string; text: string; amount?: number; tx?: string; kind: 'setup' | 'payment' | 'cover' }
const linkVerb: Record<string, string> = {
  BANK_DETAILS_CHANGED_BY: 'changed the bank details', ACCOUNT_KEYED_BY: 'keyed the payee bank account',
  RECORD_CREATED_BY: 'created the record', SUPPLIER_ONBOARDED_BY: 'brought in the supplier', LEAVER_REACTIVATED_BY: 'reactivated a leaver',
  CONTROL_OVERRIDDEN_BY: 'overrode a control', APPROVAL_SET_BY_OTHER: 'set the approval under someone else’s id',
  SELF_APPROVAL_RECORDED: 'approved their own entry', CLAIM_SUBMITTED_BY: 'submitted the claim', INSTRUCTION_BY: 'wrote the instruction',
}

export function story(c: CaseLike): StoryEvent[] {
  const steps = caseSteps(c)
  const ev: StoryEvent[] = []
  const seen = new Set<string>()
  for (const s of steps) {
    for (const l of s.hard_links) {
      const date = /(\d{4}-\d{2}-\d{2})/.exec(l.detail)?.[1]
      const verb = linkVerb[l.link_type]
      if (!date || !verb || !l.person_hint) continue
      const acct = l.detail.match(ACCT)?.[0]
      const supplier = /^(supplier-\d+)/.exec(l.detail)?.[1]
      const key = `${l.link_type}|${l.person_hint}|${date}|${acct}`
      if (seen.has(key)) continue
      seen.add(key)
      const payee = s.ledger ? payeeOf(s.ledger.memo) : supplier
      ev.push({ date, who: stripId(l.person_hint), kind: l.link_type === 'CONTROL_OVERRIDDEN_BY' ? 'cover' : 'setup', tx: s.transaction_id,
        text: `${verb}${l.link_type === 'BANK_DETAILS_CHANGED_BY' && payee ? ` of ${payee}` : ''}${acct ? ` to ${acct}` : ''}` })
    }
    if (s.ledger) {
      const acct = accountsOf(s)[0]
      const by = [s.ledger.preparer && `keyed by ${s.ledger.preparer}`, s.ledger.approver && `approved by ${s.ledger.approver}`].filter(Boolean).join(', ')
      ev.push({ date: s.ledger.date, who: 'Company', kind: 'payment', amount: s.ledger.amount, tx: s.transaction_id,
        text: /payable|disbursement|expense|payroll/i.test(s.ledger.source)
          ? `paid ${money(s.ledger.amount)} as a ${sourceLabel(s.ledger.source).toLowerCase()} to ${payeeOf(s.ledger.memo)}${acct ? `, into ${acct}` : ''}${by ? ` (${by})` : ''}`
          : `booked ${money(s.ledger.amount)} as a ${sourceLabel(s.ledger.source).toLowerCase()}: ${s.ledger.memo}${by ? ` (${by})` : ''}` })
    }
  }
  return ev.sort((a, b) => a.date.localeCompare(b.date) || (a.kind === 'payment' ? 1 : -1))
}

/** The payee as the ledger memo names it ("Yarview Consulting Ltd inv A872268R" -> "Yarview Consulting Ltd"). */
export function payeeOf(memo = ''): string {
  const m = memo.replace(/^(wire payment|payment|transfer)\s*[-–:]\s*/i, '')
  return m.replace(/\s+(inv|invoice|ref|settlement|instalment|installment)\b.*$/i, '').replace(/\s+[A-Z]{2,}-?\d[\w-]*$/, '').trim() || memo
}

// ---------- money flow ----------
export type Flow = { account: string; holder: string; holderKnown: boolean; payees: string[]; total: number; entries: { tx: string; date: string; amount: number }[]; keyedBy: string[] }

function accountsOf(s: Step): string[] {
  const strong = s.hard_links.filter(l => /BANK|ACCOUNT|HOLDER|DIVERTED|PAYEE_IDENTITY/.test(l.link_type)).flatMap(l => l.detail.match(ACCT) ?? [])
  const rest = [...s.hard_links.flatMap(l => l.detail.match(ACCT) ?? []), ...(s.people ?? []).flatMap(p => p.involvement.match(ACCT) ?? []), ...(s.summary.match(ACCT) ?? [])]
  return [...new Set([...strong, ...rest])]
}

export function moneyFlow(c: CaseLike): Flow[] {
  const texts = [c.checks.money_link.evidence, c.checks.knowledge.evidence, c.money_link_from_document, ...c.trail.map(s => s.summary)].join(' ')
  const flows: Record<string, Flow> = {}
  for (const s of caseSteps(c)) {
    const acct = accountsOf(s)[0]
    if (!acct || !s.ledger) continue
    const f = flows[acct] ??= { account: acct, holder: '', holderKnown: false, payees: [], total: 0, entries: [], keyedBy: [] }
    f.total += Number(s.ledger.amount) || 0
    f.entries.push({ tx: s.transaction_id, date: s.ledger.date, amount: s.ledger.amount })
    const payee = payeeOf(s.ledger.memo)
    if (!f.payees.includes(payee)) f.payees.push(payee)
    for (const l of s.hard_links) if (l.person_hint && l.detail.includes(acct) && /CHANGED|KEYED|CREATED/.test(l.link_type)) {
      const n = stripId(l.person_hint); if (!f.keyedBy.includes(n)) f.keyedBy.push(n)
    }
    if (!f.holder) {
      const p = (s.people ?? []).find(p => p.involvement.includes(acct) && /holder|owner|holds|held|belongs|into which/i.test(p.involvement))
      if (p) { f.holder = p.name; f.holderKnown = true }
    }
  }
  for (const f of Object.values(flows)) if (!f.holder) {
    const m = new RegExp(`${f.account}[^.]{0,40}?(?:held by|belonging to|owned by|in the name of)\\s+([A-Z][a-z]+(?:\\s[A-Z]\\.)?\\s[A-Z][\\w-]+)`).exec(texts)
    if (m) { f.holder = m[1]; f.holderKnown = true }
  }
  return Object.values(flows).sort((a, b) => b.total - a.total)
}

// ---------- who did what ----------
export type Role = 'acted' | 'approved' | 'received' | 'processed' | 'named' | 'outside' | 'bystander'
export const roleInfo: Record<Role, { label: string; hint: string }> = {
  acted: { label: 'Acted', hint: 'did something deliberate the scheme needed' },
  received: { label: 'Received the money', hint: 'holds the account the money went to' },
  approved: { label: 'Approved', hint: 'signed off on the entry' },
  processed: { label: 'Only processed it', hint: 'keyed, paid or logged it as routine' },
  named: { label: 'Named, did not act', hint: 'the ledger names them, but the change history shows someone else set it under their id' },
  outside: { label: 'Outside party', hint: 'owns or runs the supplier on paper' },
  bystander: { label: 'Mentioned', hint: 'appears in the paperwork only' },
}
export type PersonRole = { name: string; person_id: string; role: Role; suspect: boolean; what: string[]; cleared: string; entries: string[] }

export function roles(c: CaseLike): PersonRole[] {
  const steps = caseSteps(c)
  const flows = moneyFlow(c)
  const by: Record<string, PersonRole & { knowing: boolean; approver: boolean; preparer: boolean; namedOnly: boolean }> = {}
  const get = (name: string, pid = '') => {
    const key = (pid || stripId(name)).toLowerCase()
    const hit = Object.values(by).find(p => (pid && p.person_id === pid) || sameName(p.name, name))
    if (hit) { if (pid && !hit.person_id) hit.person_id = pid; return hit }
    return by[key] = { name: stripId(name), person_id: pid, role: 'bystander', suspect: false, what: [], cleared: '', entries: [], knowing: false, approver: false, preparer: false, namedOnly: false }
  }
  for (const s of steps) {
    for (const p of s.people ?? []) {
      const r = get(p.name, p.person_id)
      if (p.involvement && !r.what.includes(p.involvement)) r.what.push(p.involvement)
      r.knowing ||= p.knowing_involvement
      if (!r.entries.includes(s.transaction_id)) r.entries.push(s.transaction_id)
    }
    const setByOther = approvalSetByOther(s)
    if (s.ledger?.approver) { const r = get(s.ledger.approver); if (setByOther) r.namedOnly = true; else r.approver = true }
    if (setByOther) get(setByOther).knowing = true
    if (s.ledger?.preparer) get(s.ledger.preparer).preparer = true
  }
  const suspect = c.person.name ? get(c.person.name, c.person.person_id) : null
  if (suspect) suspect.suspect = true
  const holders = new Set(flows.filter(f => f.holderKnown).map(f => stripId(f.holder).toLowerCase()))
  for (const r of Object.values(by)) {
    const t = r.what.join(' ')
    if (holders.has(r.name.toLowerCase()) || (!r.suspect && /account holder|holds .*account|owner of (the )?bank account|into which|received the payment/i.test(t))) r.role = 'received'
    else if (r.suspect ? c.checks.knowledge.met : r.knowing) r.role = 'acted'
    else if (r.namedOnly && !r.approver) r.role = 'named'
    else if (r.approver || /\bapprov/i.test(t)) r.role = 'approved'
    else if (r.preparer || /prepar|keyed|process|logged|onboard|accepted the (physical )?deliver|voucher|paid|entered/i.test(t)) r.role = 'processed'
    else if (!r.person_id && /shareholder|director|owner|manager|member of/i.test(t)) r.role = 'outside'
    if (!r.suspect) r.cleared = c.bystanders.find(b => sameName(b.name, r.name))?.why_not ?? ''
  }
  for (const b of c.bystanders) if (!Object.values(by).some(r => sameName(r.name, b.name))) {
    const r = get(b.name); r.cleared = b.why_not
  }
  const order: Role[] = ['acted', 'received', 'approved', 'processed', 'named', 'outside', 'bystander']
  return Object.values(by).map(({ knowing: _k, approver: _a, preparer: _p, namedOnly: _n, ...r }) => r)
    .sort((a, b) => Number(b.suspect) - Number(a.suspect) || order.indexOf(a.role) - order.indexOf(b.role))
}

// ---------- evidence strength ----------
export type Strength = { level: 'strong' | 'moderate' | 'thin'; checksMet: number; hardLinks: number; redFlags: number; documents: number; entries: number; total: number }
export function strength(c: CaseLike): Strength {
  const steps = caseSteps(c)
  const money = isBooks(c) ? !!c.motive?.met : c.checks.money_link.met || !!c.money_link_from_document
  const checksMet = [c.checks.knowledge.met, money, c.checks.concealment.met].filter(Boolean).length
  const hardLinks = steps.flatMap(s => s.hard_links).filter(l => l.strength === 'hard' && (!c.person.name || l.person_hint.includes(c.person.name))).length
  const redFlags = steps.flatMap(s => s.documents.flatMap(d => d.shows ?? [])).filter(x => x.red_flag).length
  const total = steps.reduce((t, s) => t + (Number(s.ledger?.amount) || 0), 0)
  const level = c.checks.knowledge.met && money && hardLinks > 0 ? 'strong' : checksMet >= 2 ? 'moderate' : 'thin'
  return { level, checksMet, hardLinks, redFlags, documents: c.draft.document_ids.length, entries: steps.length, total }
}

// ---------- what to check next ----------
export type NextStep = { why: string; check: string; entries: string[] }
export function nextStep(reason = '', assessment: Record<string, unknown> = {}, trial?: Trial | null): NextStep {
  const r = reason.toLowerCase()
  const check = r.includes('ties the money') || r.includes('money link')
    ? 'Find out who holds the account the money went to: request the bank statement or payee record behind the payment, and compare the account holder and address with the staff and household records.'
    : r.includes('acted') || r.includes('payee or beneficiary')
      ? 'Find who set the payment up: request the bank-detail change history or record-creation log of this payee. The person who changed it is the one to accuse, not the one who was paid.'
      : r.includes('control breach') || r.includes('decoy')
        ? 'A control was broken but nothing shows who gained. Look for an account, address or company tying the payee to the person before accusing.'
        : 'Open the trail below and request the entries whose paperwork is still missing.'
  const entries = [...(Array.isArray(assessment.next_entries) ? assessment.next_entries as string[] : []), ...(trial?.settle?.entry ? [trial.settle.entry] : [])]
  return { why: reason, check: trial?.settle?.what || check, entries: [...new Set(entries)] }
}

// ---------- for and against (adversarial trial) ----------
export type TrialPoint = { point: string; documents: string[]; ruledOut?: boolean; ruledOutBy: string[]; answer?: string
  kind?: string; plausibility?: string; wouldRuleOut?: string; aspect?: string; status?: string }
export type Trial = { pro: TrialPoint[]; contra: TrialPoint[]; conclusion: string; ruling?: string; rounds?: number; failed?: boolean
  settle?: { entry?: string; what: string; requested?: boolean } }

const str = (...v: unknown[]) => (v.find(x => typeof x === 'string' && x.trim()) as string | undefined) ?? ''
const ids = (...v: unknown[]): string[] => {
  for (const x of v) if (Array.isArray(x)) return x.map(y => typeof y === 'string' ? y : (y as Doc)?.document_id).filter(Boolean)
  return []
}
function point(x: unknown): TrialPoint | null {
  if (typeof x === 'string') return { point: x, documents: [], ruledOutBy: [] }
  if (!x || typeof x !== 'object') return null
  const o = x as Record<string, unknown>
  const text = str(o.point, o.claim, o.argument, o.text, o.statement, o.explanation, o.innocent_explanation)
  if (!text) return null
  const status = str(o.status)
  const ruled = o.ruled_out ?? (status ? status !== 'supported' : undefined) ?? o.refuted ?? o.excluded ?? o.dismissed ?? (o.status === 'ruled_out' ? true : o.status === 'open' ? false : undefined)
  const docs = ids(o.document_ids, o.documents, o.evidence)
  // A defense point's document_ids are the documents that contradict it (empty when it survives).
  const isDefense = 'explanation' in o || 'would_rule_out' in o
  const by = ids(o.ruled_out_by, o.refuted_by, o.rebuttal_document_ids, o.counter_document_ids)
  return { point: text, documents: isDefense ? [] : docs, ruledOut: typeof ruled === 'boolean' ? ruled : undefined,
    ruledOutBy: by.length ? by : isDefense ? docs : [], answer: str(o.ruling, o.rebuttal, o.why, o.answer, o.ruled_out_because, o.reply),
    kind: str(o.kind) || undefined, plausibility: str(o.plausibility) || undefined, wouldRuleOut: str(o.would_rule_out) || undefined,
    aspect: str(o.aspect) || undefined, status: status || undefined }
}
/** Accepts the trial in a few plausible shapes; returns null when absent so nothing renders. */
export function normalizeTrial(raw: unknown): Trial | null {
  if (!raw || typeof raw !== 'object') return null
  const t = raw as Record<string, unknown>
  const list = (...v: unknown[]) => { for (const x of v) if (Array.isArray(x)) return x.map(point).filter((p): p is TrialPoint => !!p); return [] }
  const side = (o: unknown, k: string) => (o && typeof o === 'object' ? (o as Record<string, unknown>)[k] : undefined)
  const pro = list(t.pro, t.for, t.prosecution, side(t.prosecution, 'points'))
  const contra = list(t.contra, t.against, t.defense, t.defence, side(t.defense, 'points'), side(t.defence, 'points'))
  const j = (t.judge && typeof t.judge === 'object' ? t.judge : t) as Record<string, unknown>
  const settleRaw = j.settle ?? j.what_would_settle ?? j.settling ?? t.settling_entry ?? t.what_would_settle
  const so = settleRaw && typeof settleRaw === 'object' ? settleRaw as Record<string, unknown> : {}
  const settleWhat = typeof settleRaw === 'string' && !/^GJ-/.test(settleRaw) ? settleRaw : str(so.why, so.what, so.text, so.reason, so.request)
  const settleEntry = str(so.entry, so.transaction_id, so.entry_number, typeof settleRaw === 'string' && /^GJ-/.test(settleRaw) ? settleRaw : '')
  // B's shape: conclusion = 'suggested' | 'review', reason = the sentence.
  const verdictWord = (v: unknown) => typeof v === 'string' && /^(suggested|review|accuse|dismiss(ed)?)$/i.test(v)
  const conclusion = str(t.reason, typeof t.judge === 'string' ? t.judge : '', verdictWord(j.conclusion) ? '' : j.conclusion, j.summary, j.reasoning, j.ruling_text)
  const ruling = str(verdictWord(t.conclusion) ? t.conclusion : '', j.ruling, j.verdict, j.decision)
  // Innocent explanations nobody contradicted, listed apart by the judge: make sure they show as still open.
  if (Array.isArray(t.surviving)) for (const s of t.surviving.map(point)) if (s && !contra.some(c => c.point === s.point)) contra.push({ ...s, ruledOut: false })
  if (!pro.length && !contra.length && !conclusion && t.failed !== true) return null
  return { pro, contra, conclusion, ruling, rounds: typeof t.rounds === 'number' ? t.rounds : undefined, failed: t.failed === true,
    settle: settleWhat || settleEntry ? { entry: settleEntry || undefined, what: settleWhat, requested: typeof so.requested === 'boolean' ? so.requested : undefined } : undefined }
}

/** A sample trial for building the UI before the real one exists (open a case with ?mocktrial in the URL). */
export function mockTrial(c: CaseLike): unknown {
  const d = (k: Check) => k.documents.map(x => x.document_id)
  const review = c.verdict !== 'suggested'
  return {  // the shape session B returns (casefile `trial`)
    conclusion: review ? 'review' : 'suggested',
    reason: review ? 'Sample (mocked): the account holder may be a genuine contractor; no document says who holds it.' : 'Sample (mocked): every innocent explanation is contradicted by a document.',
    surviving: review ? [{ kind: 'mis_sent_payment', explanation: 'The account holder may be a genuine contractor of the supplier.' }] : [],
    settling_entry: review ? { transaction_id: c.trail[0]?.transaction_id, why: 'Its bank statement would show who holds the receiving account.', requested: false } : null,
    prosecution: [
      { aspect: 'act', point: c.checks.knowledge.evidence || 'They changed the payee bank details themselves.', document_ids: d(c.checks.knowledge).slice(0, 2) },
      { aspect: 'money', point: c.checks.money_link.evidence || 'The money landed in an account tied to them.', document_ids: c.checks.money_link.met ? d(c.checks.money_link).slice(0, 2) : [] },
      { aspect: 'intent', point: c.checks.concealment.evidence || 'They hid it.', document_ids: d(c.checks.concealment).slice(0, 1) },
    ],
    defense: [
      { kind: 'someone_else_acted', explanation: 'The supplier itself asked for the new bank details; the employee only passed the change on.', plausibility: 'medium',
        would_rule_out: 'vendor change history', status: 'contradicted', ruled_out: true, ruling: 'The change history shows the employee entered it, with no request on file from the supplier.', document_ids: d(c.checks.concealment).slice(0, 1) },
      { kind: 'mis_sent_payment', explanation: 'The account holder may be a genuine contractor of the supplier.', plausibility: 'low', would_rule_out: 'bank statement of the receiving account',
        status: review ? 'supported' : 'contradicted', ruled_out: !review, ruling: review ? 'No document says who holds the account.' : 'The registry shows the holder is the employee’s household.', document_ids: review ? [] : d(c.checks.money_link).slice(0, 1) },
    ],
    rounds: 1, seconds: 0, model: 'mock', at: new Date().toISOString(),
  }
}

// ---------- gate (replaces the LLM confidence, which does not tell right from wrong) ----------
export type Gate = { acted: boolean; money: boolean; refuted?: number; tested?: number; passed: boolean; books?: boolean }
export function gate(a: { knowledge?: { met?: boolean }; benefit?: { met?: boolean }; motive?: { met?: boolean }; scheme_kind?: string; money_link_from_document?: string; trial?: unknown } | undefined, verdict: string): Gate {
  const t = normalizeTrial(a?.trial)
  const books = isBooks({ scheme_kind: a?.scheme_kind, trial: a?.trial })
  const acted = !!a?.knowledge?.met, money = books ? !!a?.motive?.met : !!a?.benefit?.met || !!a?.money_link_from_document
  const tested = t?.contra.length, refuted = t?.contra.filter(p => p.ruledOut).length
  return { acted, money, tested, refuted, books, passed: verdict === 'suggested' && acted && money && (tested == null || refuted === tested) }
}

/** Who really set the approval when the change history shows it was entered under another person's id. */
export function approvalSetByOther(s: Step): string {
  const l = s.hard_links.find(x => x.link_type === 'APPROVAL_SET_BY_OTHER')
  return l ? stripId(l.person_hint) : ''
}

// ---------------------------------------------------------------- where a lead came from (B's mid-run actors)

export type LeadOrigin = { branches: string[]; discovered_by?: string; entries?: string[]; pattern?: { act?: string; entries?: string[]; counterparties?: string[] | number } | null; followup?: boolean }
type RoleNormal = { act?: string; title?: string; count?: number; peers?: Record<string, number>; peer_average?: number | null; ratio_to_peers?: number | null }
const ACTS: Record<string, string> = {
  HOLD_RELEASED_BY: 'releasing payment holds', CONTROL_OVERRIDDEN_BY: 'overriding a control', BANK_DETAILS_CHANGED_BY: 'changing bank details',
  ACCOUNT_KEYED_BY: 'keying payee bank accounts', SUPPLIER_ONBOARDED_BY: 'onboarding suppliers', SUPPLIER_BANK_CHANGED: 'changing supplier bank details',
  APPROVAL_SET_BY_OTHER: "setting approvals under someone else's id", SELF_APPROVAL_RECORDED: 'approving their own entries',
  LEAVER_REACTIVATED_BY: 'reactivating leavers', INSTRUCTION_BY: 'giving payment instructions', RECORD_CREATED_BY: 'creating records',
  CLAIM_SUBMITTED_BY: 'submitting claims', REQUESTED_AND_ACCEPTED: 'requesting and accepting changes',
}
export const actWords = (a = '') => ACTS[a] ?? a.toLowerCase().replace(/_by$/, '').replace(/_/g, ' ')

/** One plain sentence on why a Pattern actor or Document actor lead was raised, with the peers of the same title. */
export function originText(o: LeadOrigin | undefined, a: Record<string, unknown>): string {
  const pattern = (a.pattern as LeadOrigin['pattern']) ?? o?.pattern
  const rn = a.role_normal as RoleNormal | undefined
  const branches = o?.branches ?? []
  const isPattern = branches.includes('Pattern actor') || !!pattern
  const isDoc = branches.includes('Document actor')
  if (!isPattern && !isDoc) return ''
  const act = actWords(pattern?.act || rn?.act)
  const n = pattern?.entries?.length ?? rn?.count ?? o?.entries?.length ?? 0
  const cps = Array.isArray(pattern?.counterparties) ? pattern!.counterparties.length : typeof pattern?.counterparties === 'number' ? pattern.counterparties : 0
  const peers = rn?.peers ? Object.keys(rn.peers).length : 0
  const peerText = rn?.title && peers
    ? ` Other ${rn.title}s (${peers}): ${rn.peer_average != null ? `${Math.round(rn.peer_average * 10) / 10} on average` : 'none seen'}${rn.ratio_to_peers ? `, so ${rn.ratio_to_peers}× their usual` : ''}.`
    : rn?.title ? ` No other ${rn.title} to compare with.` : ''
  if (isPattern) return `Found because the documents show them ${act || 'acting'} on ${n} entr${n === 1 ? 'y' : 'ies'}${cps ? ` across ${cps} counterpart${cps === 1 ? 'y' : 'ies'}` : ''}.${peerText}`
  return `Found in the documents of ${o?.discovered_by ? `the ${o.discovered_by} lead` : 'another lead'}: they are shown ${act || 'acting'}${n ? ` on ${n} entr${n === 1 ? 'y' : 'ies'}` : ''}.${peerText}`
}
