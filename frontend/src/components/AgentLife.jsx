import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { HeartPulse, Skull } from 'lucide-react'
import { useModule } from '../services/capabilities.js'
import * as api from '../services/api.js'

// An agent's life (Life Tokens), drawn the same everywhere: the trading panel, the Continuum page and a
// goal's page. Only where the module is installed and counts on that account; elsewhere nothing at all.
export const lifeTone = (pct) => (pct > 60 ? 'ok' : pct > 25 ? 'warn' : 'bad')

// One read shared by every place on screen, at most every 20 seconds.
let last = { at: 0, p: null }
export function readLife(force = false) {
  if (!force && last.p && Date.now() - last.at < 20000) return last.p
  last = { at: Date.now(), p: api.lifeHealth().catch(() => null) }
  return last.p
}

export function LifeAgent({ a }) {
  return (
    <div className="live-life-agent">
      <div className="live-life-who">
        <span>{a.who}</span>
        {a.alive
          ? <span className={'live-life-pct live-life-pct--' + lifeTone(a.health_pct)}>{Math.round(a.health_pct)}%</span>
          : <span className="live-life-pct live-life-pct--bad"><Skull size={12} /> Dead</span>}
      </div>
      <div className="live-life-bar">
        <span className={'live-life-fill live-life-fill--' + (a.alive ? lifeTone(a.health_pct) : 'bad')}
              style={{ width: `${a.alive ? Math.max(0, Math.min(100, a.health_pct)) : 0}%` }} />
      </div>
      <div className="live-life-sub">
        {a.alive
          ? <>{Math.round(a.life_left).toLocaleString()} of {Math.round(a.life_total).toLocaleString()} life
              {a.daily_allowance > 0 && a.left_today != null && <> · {Math.round(a.left_today).toLocaleString()} left today</>}</>
          : <>Stopped on this account. <Link to="/life-tokens">Revive it</Link></>}
      </div>
      {a.alive && (
        <div className="live-life-parts">
          {Object.entries(a.parts || {}).map(([p, pct]) => (
            <span key={p} className={'live-life-part live-life-part--' + lifeTone(pct)}>{p} {Math.round(pct)}%</span>
          ))}
        </div>
      )}
    </div>
  )
}

// A card with the named agents' life on one account. Nothing when Life Tokens does not count there.
export default function AgentLife({ account, agents = ['autopilot', 'continuum'], title = 'Its life' }) {
  const has = useModule('life-tokens')
  const [life, setLife] = useState(null)
  useEffect(() => {
    if (!has || !account) return
    let dead = false
    const load = (force) => readLife(force).then((r) => { if (!dead && r) setLife(r) })
    load(false)
    const t = setInterval(() => load(true), 30000)
    return () => { dead = true; clearInterval(t) }
  }, [has, account])
  if (!has || !life?.enabled) return null
  const here = (life.agents || []).filter((a) => String(a.account) === String(account) && agents.includes(a.agent))
  if (!here.length) return null
  return (
    <section className={'agent-life' + (here.some((a) => !a.alive) ? ' agent-life--dead' : '')}>
      <div className="agent-life-head">
        <HeartPulse size={15} strokeWidth={2} />
        <span>{title}</span>
        <Link to="/life-tokens" className="agent-life-link">Life Tokens</Link>
      </div>
      {here.map((a) => <LifeAgent key={a.agent} a={a} />)}
    </section>
  )
}
