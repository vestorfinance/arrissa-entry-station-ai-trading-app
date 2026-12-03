import * as api from './api.js'

// Starter prompts for an empty chat, written from what is true right now: the
// positions open on the active account and the next high-impact release today.
// A fixed list of examples reads the same on a quiet Sunday as on payrolls day;
// these change with the user's desk.
//
// Nothing here may place a trade when clicked. A starter is a question, never an
// instruction like "buy 0.1 gold", because one tap sends it.

const FRESH_MS = 5 * 60 * 1000
let cache = null   // { account, at, list }

// One reading of the live positions, then the socket is closed. The live panel
// keeps a socket open while it is showing; an empty chat only needs to know
// what is open once, so it does not hold a broker session for the whole visit.
function positionsOnce(account, ms = 4500) {
  return new Promise((resolve) => {
    const token = localStorage.getItem('auth_token')
    if (!token || !account) { resolve(null); return }
    let ws
    let done = false
    const finish = (v) => {
      if (done) return
      done = true
      clearTimeout(timer)
      try { ws?.close() } catch { /* already closed */ }
      resolve(v)
    }
    const timer = setTimeout(() => finish(null), ms)
    try {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${location.host}/ws/positions/${account}?token=${token}`)
    } catch { finish(null); return }
    ws.onmessage = (e) => {
      try { const d = JSON.parse(e.data); finish(d && !d.error ? d : null) } catch { finish(null) }
    }
    ws.onerror = () => finish(null)
    ws.onclose = () => finish(null)
  })
}

const hhmm = (iso) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

// Asked when nothing better is known. All questions, none of them an order.
const FALLBACK = [
  { kind: 'goal', text: 'What would be a realistic goal for my account this week?' },
  { kind: 'read', text: 'Read gold on the 15 minute chart' },
  { kind: 'calendar', text: 'What is on the economic calendar today?' },
  { kind: 'account', text: 'What are my open positions and floating P/L?' },
]

const short = (t, n = 38) => { const s = String(t || '').trim(); return s.length > n ? `${s.slice(0, n - 1).trim()}…` : s }

// One about Autopilot, always first: the goal that needs them, the one running, the one not yet
// started, or a new one. Setting one up only prepares it; starting is still their own press.
function goalStarter(goals) {
  const list = goals?.goals || []
  const needs = list.find((g) => g.status === 'needs_user')
  if (needs) return { kind: 'goal', text: `My ${short(needs.title)} goal is waiting for me. What does it need?` }
  const live = list.find((g) => ['live', 'thinking'].includes(g.status))
  if (live) return { kind: 'goal', text: `How is my ${short(live.title)} goal doing, and what is it waiting for?` }
  const ready = list.find((g) => g.status === 'proposed')
  if (ready) return { kind: 'goal', text: `What is left before my ${short(ready.title)} goal can start?` }
  return { kind: 'goal', text: 'Can you set up a goal to make 1% today?' }
}

export async function starters(account) {
  if (cache && cache.account === account && Date.now() - cache.at < FRESH_MS) return cache.list
  const now = new Date()
  const end = new Date(now)
  end.setHours(23, 59, 59, 999)
  const [cal, snap, goals] = await Promise.all([
    api.calendarDay(now.toISOString(), end.toISOString(), 'high').catch(() => null),
    positionsOnce(account),
    api.listGoals().catch(() => null),
  ])

  const list = [goalStarter(goals)]
  const positions = (snap?.positions || []).filter((p) => p && p.symbol)
  if (positions.length) {
    const byProfit = [...positions].sort((a, b) => (Number(a.profit) || 0) - (Number(b.profit) || 0))
    const best = byProfit[byProfit.length - 1]
    const worst = byProfit[0]
    if (Number(best.profit) > 0) {
      list.push({ kind: 'position', symbol: best.symbol,
                  text: `Should I move my ${best.symbol} ${best.side} to break even?` })
    }
    if (Number(worst.profit) < 0 && worst !== best) {
      list.push({ kind: 'position', symbol: worst.symbol,
                  text: `My ${worst.symbol} ${worst.side} is losing. Hold it or close it?` })
    }
    if (list.length === 1) {
      list.push({ kind: 'position',
                  text: positions.length === 1 ? 'How is my open position doing?'
                    : `How are my ${positions.length} open positions doing?` })
    }
  }

  const next = (cal?.events || [])
    .filter((e) => e && e.event && Date.parse(e.time) > Date.now())
    .sort((a, b) => Date.parse(a.time) - Date.parse(b.time))[0]
  if (next) {
    const who = next.currency ? `${next.currency} ` : ''
    list.push({ kind: 'event', text: `What could ${who}${next.event} at ${hhmm(next.time)} do to my trades?` })
  }

  for (const f of FALLBACK) {
    if (list.length >= 4) break
    if (f.kind === 'calendar' && next) continue        // already asked about today's calendar
    if (f.text.startsWith('What are my open positions') && positions.length) continue
    list.push(f)
  }

  cache = { account, at: Date.now(), list }
  return list
}
