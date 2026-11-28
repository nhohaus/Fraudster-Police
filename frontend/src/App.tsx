import { useEffect, useState } from 'react'
import { get } from './api'
import Leads from './Leads'
import Ledger from './Ledger'

type Usage = { remote: { metered_units: number }; local_units: number; budget: number }

export default function App() {
  const [view, setView] = useState<'leads' | 'ledger'>('leads')
  const [usage, setUsage] = useState<Usage | null>(null)

  const refreshUsage = () => get<Usage>('/api/usage').then(setUsage).catch(() => {})
  useEffect(() => { refreshUsage() }, [])

  return (
    <>
      <header>
        <h1>Fraudster Police</h1>
        <nav className="tabs">
          <button className={view === 'leads' ? 'on' : ''} onClick={() => setView('leads')}>Leads</button>
          <button className={view === 'ledger' ? 'on' : ''} onClick={() => setView('ledger')}>Ledger</button>
        </nav>
        <span className="badge">
          {usage ? `metered units: ${usage.remote.metered_units} · ours: ${usage.local_units}/${usage.budget}` : 'usage …'}
        </span>
      </header>
      {view === 'leads' ? <Leads onSpent={refreshUsage} /> : <Ledger onSpent={refreshUsage} />}
    </>
  )
}
