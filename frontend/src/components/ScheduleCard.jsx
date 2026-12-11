import { useEffect, useState } from 'react'
import { Clock, Check, X, Eye, Loader2 } from 'lucide-react'
import * as api from '../services/api.js'
import InstrumentFlag from './InstrumentFlag.jsx'
import BrokerLogo from './BrokerLogo.jsx'
import { onChatReport } from '../services/alertBus.js'

// The card a chat shows where it scheduled something: what will run, on which
// account, a countdown to it, and, once it has run, what happened. It updates
// itself, so a trade set for 60 seconds from now is seen going through without
// leaving the chat.
//
// One poller for every card on the page, not one each: a long chat can hold a
// dozen of them. It looks every 1.5 s around a due time, every 15 s while only
// watches are open, and not at all once everything has finished.

const FINAL = new Set(['executed', 'failed', 'cancelled', 'expired'])
const FAST_MS = 1500
const SLOW_MS = 15000

const store = { rows: {}, offset: 0, subs: new Set(), ids: new Map(), timer: null, busy: false }

const serverNow = () => Date.now() + store.offset

function nextDelay() {
  const now = serverNow()
  let open = false
  let soon = false
  for (const id of store.ids.keys()) {
    const r = store.rows[id]
    if (r && FINAL.has(r.status)) continue
    open = true
    if (!r || r.status === 'executing') { soon = true; continue }
    if (!r.trigger && r.run_at && Date.parse(r.run_at) - now < 15000) soon = true
  }
  return !open ? null : soon ? FAST_MS : SLOW_MS
}

function schedule() {
  clearTimeout(store.timer)
  const d = nextDelay()
  if (d != null) store.timer = setTimeout(refresh, d)
}

async function refresh() {
  if (store.busy) return
  const ids = [...store.ids.keys()].filter((id) => !FINAL.has(store.rows[id]?.status))
  if (!ids.length) { schedule(); return }
  store.busy = true
  try {
    const r = await api.chatSchedule(ids)
    if (r?.now) store.offset = Date.parse(r.now) - Date.now()
    for (const a of r?.actions || []) store.rows[a.id] = a
    for (const f of store.subs) f()
  } catch { /* the next tick tries again */ } finally {
    store.busy = false
  }
  schedule()
}

// A report arrived: whatever it was about has finished, so look now.
onChatReport(() => refresh())

function useLive(ids) {
  const [, setTick] = useState(0)
  const key = ids.join(',')
  useEffect(() => {
    const f = () => setTick((t) => t + 1)
    store.subs.add(f)
    for (const id of ids) store.ids.set(id, (store.ids.get(id) || 0) + 1)
    refresh()
    return () => {
      store.subs.delete(f)
      for (const id of ids) {
        const n = (store.ids.get(id) || 1) - 1
        if (n <= 0) store.ids.delete(id)
        else store.ids.set(id, n)
      }
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}

// What the tool calls in a message scheduled, in the order they were made.
export function scheduledIn(actions) {
  return (actions || [])
    .filter((a) => (a.name === 'schedule_action' || a.name === 'watch_and_act')
      && a.result && a.result.ok && a.result.id)
    .map((a) => ({
      id: a.result.id,
      watch: a.name === 'watch_and_act',
      action: a.result.scheduled_action || a.result.then || a.input?.action,
      params: a.result.params || a.input?.params || {},
      account: a.result.account ?? a.input?.account,
      run_at: a.result.run_at,
      watching: a.result.watching,
      expires_at: a.result.expires_at,
    }))
}

function countdown(ms) {
  const s = Math.max(0, Math.ceil(ms / 1000))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const ss = String(s % 60).padStart(2, '0')
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`
}

const clock = (iso) => {
  const d = new Date(iso)
  const today = new Date().toDateString() === d.toDateString()
  return d.toLocaleString([], today
    ? { hour: '2-digit', minute: '2-digit', second: '2-digit' }
    : { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

// What it returned, for a time-scheduled row or a watch that fired.
function outcomeOf(row) {
  const res = row?.result
  if (row?.trigger && res && typeof res === 'object' && 'result' in res) return res.result
  return res
}

function detailOf(res) {
  if (!res || typeof res !== 'object') return ''
  // an order comes back as {order: {position_id, price, ...}}
  const out = res.order && typeof res.order === 'object' ? res.order : res
  if (Array.isArray(out.closed)) return `${out.closed.length} closed`
  const num = out.position_id ?? out.ticket ?? out.order_id ?? out.order
  const price = out.price ?? out.open_price
  return [num != null && typeof num !== 'object' ? `#${num}` : '', price ? `at ${price}` : '']
    .filter(Boolean).join(' ')
}

function What({ item }) {
  const p = item.params || {}
  const sym = p.symbol
  const side = String(p.side || '')
  const buy = side.startsWith('buy')
  const sell = side.startsWith('sell')
  let words
  if (item.action === 'place_order' || item.action === 'pending_order') {
    words = [p.volume ? `${p.volume}` : '', item.action === 'pending_order' && p.price ? `at ${p.price}` : '']
      .filter(Boolean).join(' ')
  } else if (item.action === 'close') {
    words = p.position_id ? `Close #${p.position_id}` : sym ? 'Close' : 'Close all'
  } else {
    words = String(item.action || '').replace(/_/g, ' ')
    words = words.charAt(0).toUpperCase() + words.slice(1)
  }
  return (
    <span className="sched-what">
      {item.watch && item.watching && <span className="sched-cond">When {item.watching}:</span>}
      {(buy || sell) && (
        <span className={'trade-card-side trade-card-side--' + (buy ? 'buy' : 'sell')}>
          {side.replace('_', ' ').toUpperCase()}
        </span>
      )}
      {!(buy || sell) && words && <span>{words}</span>}
      {sym && <><InstrumentFlag symbol={sym} size="sm" /><b>{sym}</b></>}
      {(buy || sell) && words && <span className="sched-vol">{words}</span>}
    </span>
  )
}

function Status({ item, row, now }) {
  const status = row?.status || 'scheduled'
  const out = outcomeOf(row)
  if (status === 'executed' && !(out && out.error)) {
    const d = detailOf(out)
    return <span className="sched-status sched-status--done"><Check size={13} strokeWidth={2.5} />Done{d && <em>{d}</em>}</span>
  }
  if (status === 'failed' || (status === 'executed' && out && out.error)) {
    const why = (out && out.error) || 'it did not go through'
    return (
      <span className="sched-status sched-status--failed" title={String(why)}>
        <X size={13} strokeWidth={2.5} />Failed<em>{String(why)}</em>
      </span>
    )
  }
  if (status === 'cancelled') return <span className="sched-status sched-status--off">Cancelled</span>
  if (status === 'expired') return <span className="sched-status sched-status--off">Expired</span>
  if (item.watch) {
    return <span className="sched-status sched-status--wait"><Eye size={13} strokeWidth={2.2} />Watching</span>
  }
  const runAt = row?.run_at || item.run_at
  const left = runAt ? Date.parse(runAt) - now : 0
  if (status === 'executing' || left <= 0) {
    return <span className="sched-status sched-status--wait"><Loader2 size={13} strokeWidth={2.2} className="sched-spin" />Running</span>
  }
  return (
    <span className="sched-status sched-status--wait" title={`Runs at ${clock(runAt)}`}>
      <Clock size={13} strokeWidth={2.2} />{left >= 86400000 ? clock(runAt) : countdown(left)}
    </span>
  )
}

export default function ScheduleCard({ items, accounts = [] }) {
  const ids = items.map((i) => i.id)
  useLive(ids)
  const rows = ids.map((id) => store.rows[id])
  const open = items.some((it, i) => !FINAL.has(rows[i]?.status || 'scheduled'))
  const ticking = items.some((it, i) => !it.watch && !FINAL.has(rows[i]?.status || 'scheduled'))

  const [now, setNow] = useState(serverNow())
  useEffect(() => {
    if (!ticking) return
    const iv = setInterval(() => setNow(serverNow()), 1000)
    return () => clearInterval(iv)
  }, [ticking])

  const watches = items.every((i) => i.watch)
  const done = rows.filter((r) => r && r.status === 'executed' && !outcomeOf(r)?.error).length
  const failed = rows.filter((r) => r && (r.status === 'failed' || (r.status === 'executed' && outcomeOf(r)?.error))).length
  const times = items.map((it, i) => (it.watch ? null : rows[i]?.run_at || it.run_at)).filter(Boolean)
  const first = times.length ? times.reduce((a, b) => (Date.parse(b) < Date.parse(a) ? b : a)) : null

  let summary
  if (open) summary = first && !watches ? `Runs at ${clock(first)}` : 'Open'
  else if (failed && done) summary = `${done} done, ${failed} failed`
  else if (failed) summary = failed > 1 ? `${failed} failed` : 'Failed'
  else if (done) summary = items.length > 1 ? `All ${done} done` : 'Done'
  else summary = 'Closed'

  return (
    <div className="sched-card">
      <div className="sched-head">
        {watches ? <Eye size={15} strokeWidth={2} /> : <Clock size={15} strokeWidth={2} />}
        <span className="sched-title">{watches ? 'Watching' : items.length > 1 ? 'Scheduled actions' : 'Scheduled action'}</span>
        <span className="sched-sum">{summary}</span>
      </div>
      <ul className="sched-rows">
        {items.map((it, i) => {
          const acct = accounts.find((a) => String(a.account_number) === String(it.account))
          return (
            <li key={it.id} className="sched-row">
              {it.account != null && (
                <span className="sched-acct" title={acct ? `${acct.account_type} · ${acct.is_real ? 'Real' : 'Demo'}` : undefined}>
                  {acct && <BrokerLogo size={14} broker={acct.broker} src={acct.logo} />}
                  {it.account}
                  {acct && <span className="acct-chip-tag">{acct.is_real ? 'Real' : 'Demo'}</span>}
                </span>
              )}
              <What item={it} />
              <Status item={it} row={rows[i]} now={now} />
            </li>
          )
        })}
      </ul>
    </div>
  )
}
