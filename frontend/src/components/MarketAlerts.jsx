import { useEffect, useRef, useState } from 'react'
import { Newspaper, CalendarClock, Megaphone, BarChart3, X, Volume2, VolumeX,
         ShieldAlert, ShieldCheck, CalendarCheck, Target, HeartPulse } from 'lucide-react'
import { useAuth } from '../context/AuthContext.jsx'
import * as api from '../services/api.js'
import { flagsFor, countryFlag } from '../data/flags.js'
import { alertsChanged, onToast, chatReported, onExpectAlert } from '../services/alertBus.js'
import { ask, promptForAlert } from '../services/askAgent.js'
import { useNavigate } from 'react-router-dom'

// Toasts for things that HAPPEN while you are looking: a market-moving Truth
// post, a high-impact news story, a big release five minutes out, that release
// printing, and HMR notices.
//
// Two rules keep them from being a wall:
//   Only what happens while the app is open and on screen gets a card. What
//   arrived while it was closed or in a background tab is counted on the bell,
//   which is where it waits. Opening the app used to replay everything since the
//   browser was last open, one card on top of another.
//   One card per kind. Five news stories are one News card showing the newest,
//   with a count, the edges of the others behind it, and "+4 more" to read them.
const POLL_MS = 30000
const SHOW_MS = 20000
const MUTE_KEY = 'market_alerts_muted'

const ICON = {
  truth: Megaphone,
  news: Newspaper,
  calendar_soon: CalendarClock,
  calendar_out: BarChart3,
}
const MARKET = new Set(Object.keys(ICON))
// A scheduled action of yours that ran. Stored like a market alert, so it is
// dismissed the same way, but it has nothing to analyse: it opens its chat.
// A goal that ended (its target, its loss limit, its time, or stopped) opens that goal.
// An agent's life (Life Tokens): it died, fell low, spent its day or was charged for a mistake.
const STORED = new Set([...MARKET, 'action', 'goal', 'life'])
const chatOf = (a) => (a?.kind === 'action' && /^\/dashboard\/[\w-]+$/.test(a.url || '')
  ? a.url.split('/').pop() : null)
// How long after an action is due to keep looking for its notice.
const EXPECT_MS = 90000

// Browsers refuse to play audio until the page has been interacted with. Rather
// than let the first alert fail silently, the element is primed on the first
// click or key anywhere, by which time an alert can actually be heard.
function useChime(muted) {
  const ready = useRef(false)
  const cache = useRef({})

  useEffect(() => {
    const prime = () => {
      ready.current = true
      window.removeEventListener('pointerdown', prime)
      window.removeEventListener('keydown', prime)
    }
    window.addEventListener('pointerdown', prime)
    window.addEventListener('keydown', prime)
    return () => {
      window.removeEventListener('pointerdown', prime)
      window.removeEventListener('keydown', prime)
    }
  }, [])

  return (name) => {
    if (muted || !ready.current) return
    try {
      const src = `/sounds/${name === 'alert' ? 'alert' : 'notice'}.wav`
      let a = cache.current[src]
      if (!a) { a = new Audio(src); a.volume = 0.5; cache.current[src] = a }
      a.currentTime = 0
      a.play().catch(() => {})     // a refusal is not worth surfacing
    } catch { /* no audio on this device */ }
  }
}

function Flags({ alert }) {
  // What the alert is ABOUT, in pictures: the instruments if it named any,
  // otherwise the country whose number or politics moved.
  const marks = []
  for (const s of (alert.symbols || []).slice(0, 3)) {
    for (const f of flagsFor(s)) marks.push({ ...f, key: `${s}:${f.src}` })
  }
  if (!marks.length && alert.country) {
    const c = countryFlag(alert.country)
    if (c) marks.push({ ...c, key: c.src })
  }
  if (!marks.length) return null
  return (
    <span className="ma-flags">
      {marks.map((m) => <img key={m.key} className="ma-flag" src={m.src} alt={m.label} title={m.label} />)}
    </span>
  )
}

const iconFor = (a) => (a.kind === 'hmr' ? (a.tone === 'ok' ? ShieldCheck : ShieldAlert)
  : a.kind === 'action' ? CalendarCheck : a.kind === 'goal' ? Target : a.kind === 'life' ? HeartPulse : ICON[a.kind] || Megaphone)

export default function MarketAlerts() {
  const { user } = useAuth()
  const navigate = useNavigate()
  const [toasts, setToasts] = useState([])          // newest last
  const [open, setOpen] = useState({})              // kind -> expanded
  const [muted, setMuted] = useState(() => localStorage.getItem(MUTE_KEY) === '1')
  // Per session, not remembered: the first answer only sets where "new" starts.
  const sinceRef = useRef('')
  const timers = useRef({})                         // kind -> auto-hide timer
  const chime = useChime(muted)

  // Off screen after a while, kind by kind; the bell still has them. A stack
  // someone has opened stays until they close it.
  const openRef = useRef({})
  openRef.current = open
  const hideLater = (kind) => {
    clearTimeout(timers.current[kind])
    timers.current[kind] = setTimeout(() => {
      if (!openRef.current[kind]) setToasts((ts) => ts.filter((t) => t.kind !== kind))
    }, SHOW_MS)
  }

  const add = (list) => {
    const fresh = list.filter((a) => a && a.key)
    if (!fresh.length) return
    setToasts((ts) => {
      const have = new Set(ts.map((t) => t.key))
      return [...ts, ...fresh.filter((a) => !have.has(a.key))]
    })
    for (const k of new Set(fresh.map((a) => a.kind))) hideLater(k)
  }

  // Pressing X is the deliberate "I am done with these", so the whole stack is
  // cleared for good, from the bell as well.
  const dismissKind = (kind) => {
    const keys = toasts.filter((t) => t.kind === kind).map((t) => t.key)
    setToasts((ts) => ts.filter((t) => t.kind !== kind))
    setOpen((o) => ({ ...o, [kind]: false }))
    clearTimeout(timers.current[kind])
    if (STORED.has(kind)) {
      Promise.all(keys.map((k) => api.marketAlertDismiss(k).catch(() => {}))).then(alertsChanged)
    }
  }

  const removeKind = (kind) => {
    setToasts((ts) => ts.filter((t) => t.kind !== kind))
    setOpen((o) => ({ ...o, [kind]: false }))
  }

  // Cards from elsewhere (HMR), only while the app is on screen.
  useEffect(() => onToast((t) => {
    if (document.hidden) return
    add([t])
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [])

  // When something is due to run: [from, until] windows in which to look every
  // few seconds, so its notice shows when it happens and not up to 30 s later.
  const pollRef = useRef(null)
  const expectRef = useRef([])

  useEffect(() => {
    if (!user) return
    let alive = true
    let busy = false

    async function poll() {
      if (busy) return
      busy = true
      let r
      try { r = await api.marketAlerts(sinceRef.current) } catch { return } finally { busy = false }
      if (!alive || !r) return
      const first = !sinceRef.current
      if (r.now) sinceRef.current = r.now
      if (first || !r.alerts?.length) return
      // A report written into a chat: that chat, if it is open, shows it now,
      // whether or not this tab is on screen.
      const reported = r.alerts.filter((a) => a.kind === 'action')
      for (const id of new Set(reported.map(chatOf).filter(Boolean))) chatReported(id)
      if (reported.length) {
        const now = Date.now()
        expectRef.current = expectRef.current.filter(([from]) => from > now)
        alertsChanged()
      }
      // On opening the app, or in a background tab: counted on the bell, no cards.
      if (document.hidden) return

      add(r.alerts)
      chime(r.alerts.some((a) => a.sound === 'alert') ? 'alert' : 'notice')
    }
    pollRef.current = poll

    poll()
    const iv = setInterval(poll, POLL_MS)
    return () => { alive = false; clearInterval(iv); pollRef.current = null }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user, muted])

  useEffect(() => {
    const off = onExpectAlert((at) => {
      const from = Number(at) || Date.now()
      expectRef.current = [...expectRef.current, [from, from + EXPECT_MS]]
    })
    const iv = setInterval(() => {
      const now = Date.now()
      expectRef.current = expectRef.current.filter(([, until]) => until > now)
      if (expectRef.current.some(([from]) => from <= now)) pollRef.current?.()
    }, 3000)
    return () => { off(); clearInterval(iv) }
  }, [])

  useEffect(() => () => Object.values(timers.current).forEach(clearTimeout), [])

  if (!user || !toasts.length) return null

  // One stack per kind, the most recently active kind nearest the corner.
  const groups = []
  for (const t of toasts) {
    let g = groups.find((x) => x.kind === t.kind)
    if (!g) { g = { kind: t.kind, items: [] }; groups.push(g) }
    g.items.push(t)
  }
  groups.sort((a, b) => toasts.lastIndexOf(a.items[a.items.length - 1]) - toasts.lastIndexOf(b.items[b.items.length - 1]))

  return (
    <div className="ma-wrap" role="status" aria-live="polite">
      {groups.slice().reverse().map(({ kind, items }) => {
        const top = items[items.length - 1]
        const rest = items.slice(0, -1).reverse()
        const Icon = iconFor(top)
        const depth = Math.min(2, items.length - 1)
        const hot = items.some((a) => a.sound === 'alert') || (kind === 'hmr' && top.tone !== 'ok')
        const expanded = !!open[kind]
        return (
          <div key={kind} className={`ma-stack ma-stack--${expanded ? 0 : depth}`}>
            {!expanded && depth >= 2 && <span className="ma-layer ma-layer--2" />}
            {!expanded && depth >= 1 && <span className="ma-layer ma-layer--1" />}
            <div className={'ma-toast' + (hot ? (kind === 'hmr' ? ' ma-toast--warn' : ' ma-toast--hot') : '')}>
              <div className="ma-head">
                <Icon size={15} strokeWidth={1.9} />
                <Flags alert={top} />
                <span className="ma-title">{top.title}</span>
                {items.length > 1 && <span className="ma-count">{items.length}</span>}
                <button className="ma-x" onClick={() => dismissKind(kind)}
                        title={items.length > 1 ? `Dismiss all ${items.length}` : 'Dismiss'}>
                  <X size={14} strokeWidth={2} />
                </button>
              </div>
              {top.body ? <p className="ma-body">{top.body}</p> : null}

              {expanded && rest.length > 0 && (
                <ul className="ma-more">
                  {rest.map((a) => (
                    <li key={a.key}>
                      <span className="ma-more-title">{a.title}</span>
                      {MARKET.has(kind) && (
                        <button className="ma-link" onClick={() => {
                          removeKind(kind)
                          navigate('/dashboard')
                          ask(promptForAlert(a))
                        }}>Analyse</button>
                      )}
                    </li>
                  ))}
                </ul>
              )}

              <div className="ma-foot">
                {(kind === 'action' || kind === 'goal' || kind === 'life') && top.url && (
                  <button className="ma-link" onClick={() => {
                    removeKind(kind)
                    navigate(top.url)
                  }}>{chatOf(top) ? 'Open chat' : kind === 'goal' ? 'Open goal' : kind === 'life' ? 'Open Life Tokens' : 'Open'}</button>
                )}
                {MARKET.has(kind) && (
                  <button className="ma-link" onClick={() => {
                    removeKind(kind)
                    navigate('/dashboard')
                    ask(promptForAlert(top))
                  }}>Analyse this</button>
                )}
                {rest.length > 0 && (
                  <button className="ma-link ma-link--quiet" onClick={() => {
                    const v = !expanded
                    setOpen((o) => ({ ...o, [kind]: v }))
                    if (v) clearTimeout(timers.current[kind])
                    else hideLater(kind)
                  }}>
                    {expanded ? 'Show less' : `+${rest.length} more`}
                  </button>
                )}
                {MARKET.has(kind) && (
                  <button
                    className="ma-mute"
                    title={muted ? 'Alert sounds are off' : 'Alert sounds are on'}
                    onClick={() => {
                      const v = !muted
                      setMuted(v)
                      localStorage.setItem(MUTE_KEY, v ? '1' : '0')
                    }}>
                    {muted ? <VolumeX size={13} strokeWidth={1.9} /> : <Volume2 size={13} strokeWidth={1.9} />}
                  </button>
                )}
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}
