export type Run = {
  run_id: string; name: string; notes: string; owner: string; created_at: string; archived: number
  weights: string; code_version: string; unit_budget: number
  run_units: number; fresh_units: number; documents: number; last_request: string | null
  accused: number; correct: number; wrong: number
}

const KEY = 'fp.run'
export const savedRun = () => { try { return localStorage.getItem(KEY) ?? 'baseline' } catch { return 'baseline' } }
export const saveRun = (id: string) => { try { localStorage.setItem(KEY, id) } catch { /* private mode */ } }

/** Rules whose weight differs from the reference run: what this strategy changed. */
export function weightChanges(run: Run, ref: Run | undefined): string[] {
  if (!ref) return []
  try {
    const a = JSON.parse(run.weights || '{}') as Record<string, number>
    const b = JSON.parse(ref.weights || '{}') as Record<string, number>
    return Object.keys({ ...a, ...b }).filter(k => a[k] !== b[k]).map(k => `${k} ${b[k] ?? '–'} → ${a[k] ?? '–'}`)
  } catch { return [] }
}
