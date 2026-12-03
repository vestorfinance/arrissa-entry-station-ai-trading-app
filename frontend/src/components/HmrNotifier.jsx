import { useEffect, useRef } from 'react'
import { useAuth } from '../context/AuthContext.jsx'
import * as api from '../services/api.js'
import { useModule } from '../services/capabilities.js'
import { pushToast } from '../services/alertBus.js'

// Polls HMR alerts for the user's open positions and hands a card to the shared
// toast corner when a High Margin Requirement window is about to apply, is
// active, or has just lifted. It draws nothing itself: every card lives in one
// place now, stacked with others of its kind (see MarketAlerts).
//
// Opening the app does not replay what is already true. On the first look an HMR
// window that is already active or has already lifted is only noted; "applying
// soon" still shows, because that one is about to change your margin.
const POLL_MS = 60000

const fmtTime = (iso) => {
  try { return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) } catch { return '' }
}
const fmtMins = (sec) => {
  const m = Math.max(0, Math.round((sec || 0) / 60))
  return m <= 1 ? 'under a minute' : `~${m} min`
}

export default function HmrNotifier() {
  // HMR is a module. Polling its endpoint when it is not installed is a 404
  // every 60 seconds, forever, for an answer we already have.
  const hasHmr = useModule('hmr')
  const { user } = useAuth()
  const shown = useRef(new Set())        // keys already handled (dedupe across polls)

  useEffect(() => {
    if (!user || !hasHmr) return
    let alive = true
    let first = true
    async function poll() {
      let a
      try { a = await api.getHmrAlerts() } catch { return }
      if (!alive || !a) return
      const quiet = document.hidden
      const nextTxt = a.next ? ` Next HMR ${fmtTime(a.next.start)}.` : ''
      const once = (key, toast, onOpen = false) => {
        if (shown.current.has(key)) return
        shown.current.add(key)
        if (quiet || (first && !onOpen)) return
        pushToast({ key, kind: 'hmr', ...toast })
      }
      for (const p of a.applying_soon || [])
        once(`soon:${p.id}`, { tone: 'warn', title: 'HMR applying soon',
          body: `${(p.symbols || []).join(', ')}: leverage capped 1:${p.leverage} in ${fmtMins(p.in_seconds)}. Lifts ${fmtTime(p.end)}.` }, true)
      for (const p of a.active || [])
        once(`active:${p.id}`, { tone: 'warn', title: 'HMR active now',
          body: `${(p.symbols || []).join(', ')}: leverage capped 1:${p.leverage}. Lifts ${fmtTime(p.lifts_at)}.` })
      for (const p of a.lifted_recently || [])
        once(`lifted:${p.id}`, { tone: 'ok', title: 'HMR lifted',
          body: `${(p.symbols || []).join(', ')} back to normal leverage.${nextTxt}` })
      first = false
    }
    poll()
    const iv = setInterval(poll, POLL_MS)
    return () => { alive = false; clearInterval(iv) }
  }, [user, hasHmr])

  return null
}
