import { useCallback, useEffect, useState } from 'react'
import { get } from './api'
import Investigate from './Leads'
import Ledger from './Ledger'
import Report from './Report'
import Company from './Company'
import { DocumentHost } from './DocumentViewer'
import Review from './Review'
import Runs from './Runs'
import { type Run, saveRun, savedRun } from './runStore'

type Usage = { remote: { metered_units: number }; local_units: number; budget: number }
type View = 'report' | 'investigate' | 'ledger' | 'runs' | 'company' | 'review'

export default function App() {
  const fromHash = (): View | null => location.hash.startsWith('#company') ? 'company' : location.hash.startsWith('#review') ? 'review' : location.hash.startsWith('#ledger') ? 'ledger' : null
  const [view, setView] = useState<View>(() => fromHash() ?? 'report')
  useEffect(() => { const on = () => { const v = fromHash(); if (v) setView(v) }; addEventListener('hashchange', on); return () => removeEventListener('hashchange', on) }, [])
  const [usage, setUsage] = useState<Usage | null>(null)
  const [runs, setRuns] = useState<Run[]>([])
  const [runId, setRunId] = useState(savedRun())

  const refresh = useCallback(() => {
    get<Usage>('/api/usage').then(setUsage).catch(() => {})
    get<Run[]>('/api/runs').then(rs => {
      setRuns(rs)
      // A run archived or missing on this device: fall back to the baseline.
      setRunId(id => (rs.some(r => r.run_id === id) ? id : 'baseline'))
    }).catch(() => {})
  }, [])
  useEffect(() => { refresh() }, [refresh])

  const switchRun = (id: string) => { setRunId(id); saveRun(id) }
  const run = runs.find(r => r.run_id === runId)

  return (
    <>
      <header className="topbar">
        <div className="brand"><span className="logo">FP</span>Fraudster Police <small>Audit Clue</small></div>
        <nav className="nav">
          <button className={view === 'report' ? 'on' : ''} onClick={() => setView('report')}>Investigation</button>
          <button className={view === 'investigate' ? 'on' : ''} onClick={() => setView('investigate')}>Leads</button>
          <button className={view === 'ledger' ? 'on' : ''} onClick={() => setView('ledger')}>Ledger</button>
          <button className={view === 'company' ? 'on' : ''} onClick={() => setView('company')}>Company</button>
          <button className={view === 'review' ? 'on' : ''} onClick={() => { setView('review'); history.replaceState(null, '', '#review') }}>Review</button>
          <button className={view === 'runs' ? 'on' : ''} onClick={() => setView('runs')}>Runs</button>
        </nav>
        <div className="runbox" title="The run you are working in. Requests are logged against it.">
          <span className="muted">Run</span>
          <select value={runId} onChange={e => switchRun(e.target.value)}>
            {runs.map(r => <option key={r.run_id} value={r.run_id}>{r.name}</option>)}
          </select>
          <span><b>{run?.run_units ?? 0}</b>{run?.unit_budget ? ` / ${run.unit_budget}` : ''} run units</span>
        </div>
        <div className="budget" title="The organisers' counter for the whole team. It never resets; fewer is better.">
          Team units <b>{usage ? usage.remote.metered_units : '…'}</b>
        </div>
      </header>
      {view === 'investigate' && <Investigate key={runId} runId={runId} onSpent={refresh} />}
      {view === 'report' && <Report run={run} onSpent={refresh} />}
      {view === 'ledger' && <Ledger runId={runId} onSpent={refresh} />}
      {view === 'company' && <Company key={runId} runId={runId} onSpent={refresh} onOpenCase={id => { history.replaceState(null, '', `#case=${encodeURIComponent(id)}`); setView('report') }} />}
      {view === 'review' && <Review key={runId} runId={runId} onOpenCase={(id, run) => { if (run && run !== runId) switchRun(run); history.replaceState(null, '', `#case=${encodeURIComponent(id)}`); setView('report') }} />}
      <DocumentHost />
      {view === 'runs' && <Runs runs={runs} current={runId} onSwitch={switchRun} onChanged={refresh} />}
    </>
  )
}
