import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { HeartPulse, X, Skull } from 'lucide-react'
import { useModule } from '../services/capabilities.js'
import * as api from '../services/api.js'
import './LifeHealth.css'

// The agents' health, floating over the app wherever Life Tokens counts on at least one account.
// Closing it keeps it closed until an agent dies after that, which opens it again: a death is never
// something to find out by accident. The Life Tokens page can also open it.
const CLOSED_KEY = 'lt-health-closed-at'
const SHOW_EVENT = 'lt-health-show'
let remembered = null        // the last read, so a page change paints at once

export const showLifeHealth = () => {
  localStorage.removeItem(CLOSED_KEY)
  window.dispatchEvent(new Event(SHOW_EVENT))
}

const tone = (pct) => (pct > 60 ? 'ok' : pct > 25 ? 'warn' : 'bad')

export default function LifeHealth() {
  const has = useModule('life-tokens')
  const [d, setD] = useState(remembered)
  const [closedAt, setClosedAt] = useState(() => localStorage.getItem(CLOSED_KEY) || '')

  useEffect(() => {
    if (!has) return
    let dead = false
    const load = () => api.lifeHealth().then((r) => { remembered = r; if (!dead) setD(r) }).catch(() => {})
    load()
    const t = setInterval(load, 30000)
    const show = () => { setClosedAt(''); load() }
    window.addEventListener(SHOW_EVENT, show)
    return () => { dead = true; clearInterval(t); window.removeEventListener(SHOW_EVENT, show) }
  }, [has])

  if (!has || !d || !d.enabled || !(d.agents || []).length) return null
  // A death after it was closed opens it again.
  const lastDeath = d.agents.map((a) => a.died_at).filter(Boolean).sort().pop() || ''
  if (closedAt && !(lastDeath && lastDeath > closedAt)) return null

  const close = () => {
    const at = new Date().toISOString()
    localStorage.setItem(CLOSED_KEY, at)
    setClosedAt(at)
  }
  const anyDead = d.agents.some((a) => !a.alive)

  return (
    <aside className={'lh' + (anyDead ? ' lh--dead' : '')} aria-label="Your agents' health">
      <div className="lh-head">
        <HeartPulse size={15} strokeWidth={2} />
        <b>Agents' health</b>
        <button type="button" className="lh-x" onClick={close} aria-label="Close"><X size={14} /></button>
      </div>
      <ul className="lh-list">
        {d.agents.map((a) => (
          <li key={a.account + a.agent} className="lh-row">
            <div className="lh-who">
              <span>{a.who}</span>
              <span className="lh-acct">{a.account}</span>
              {a.alive
                ? <span className={'lh-pct lh-pct--' + tone(a.health_pct)}>{Math.round(a.health_pct)}%</span>
                : <span className="lh-pct lh-pct--bad"><Skull size={12} /> Dead</span>}
            </div>
            <div className="lh-bar">
              <span className={'lh-fill lh-fill--' + (a.alive ? tone(a.health_pct) : 'bad')}
                    style={{ width: `${a.alive ? Math.max(0, Math.min(100, a.health_pct)) : 0}%` }} />
            </div>
            <div className="lh-sub">
              {a.alive
                ? <>{Math.round(a.life_left).toLocaleString()} of {Math.round(a.life_total).toLocaleString()} life
                    {a.daily_allowance > 0 && a.left_today != null && <> · {Math.round(a.left_today)} left today</>}</>
                : <>Stopped on this account until you revive it.</>}
            </div>
          </li>
        ))}
      </ul>
      <Link to="/life-tokens" className="lh-link">{anyDead ? 'Revive on the Life Tokens page' : 'Open Life Tokens'}</Link>
    </aside>
  )
}
