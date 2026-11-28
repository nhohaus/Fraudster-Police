import { useEffect, useState } from 'react'
import { get } from './api'
import Investigate from './Leads'
import Ledger from './Ledger'

type Usage = { remote: { metered_units: number }; local_units: number; budget: number }

export default function App() {
  const [view, setView] = useState<'investigate' | 'ledger'>('investigate')
  const [usage, setUsage] = useState<Usage | null>(null)

  const refreshUsage = () => get<Usage>('/api/usage').then(setUsage).catch(() => {})
  useEffect(() => { refreshUsage() }, [])

  const used = usage?.remote.metered_units ?? 0
  const budget = usage?.budget ?? 1

  return (
    <>
      <header className="topbar">
        <div className="brand"><span className="logo">FP</span>Fraudster Police <small>Audit Clue</small></div>
        <nav className="nav">
          <button className={view === 'investigate' ? 'on' : ''} onClick={() => setView('investigate')}>Investigate</button>
          <button className={view === 'ledger' ? 'on' : ''} onClick={() => setView('ledger')}>Ledger</button>
        </nav>
        <div className="budget" title="Metered units spent by the team on document requests (fewer is better)">
          Units used <b>{usage ? used : '…'}</b>
          <span className="bar"><i style={{ width: `${Math.min(100, (used / budget) * 100)}%` }} /></span>
          <span>budget {usage ? budget : '…'}</span>
        </div>
      </header>
      {view === 'investigate' ? <Investigate onSpent={refreshUsage} /> : <Ledger onSpent={refreshUsage} />}
    </>
  )
}
