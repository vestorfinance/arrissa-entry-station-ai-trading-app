import { useEffect, useRef, useState } from 'react'
import InstrumentFlag from './InstrumentFlag.jsx'
import RiskModal from './RiskModal.jsx'
import { Briefcase, X, Trash2, Scale, XCircle, AlertTriangle, CandlestickChart, ChevronDown, ChevronUp, HeartPulse, Skull } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useModule } from '../services/capabilities.js'
import InstrumentPicker from './InstrumentPicker.jsx'
import * as api from '../services/api.js'
import BrokerLogo from './BrokerLogo.jsx'
import { backdrop } from '../services/backdrop.js'
import ChartWindow from './ChartWindow.jsx'
import { getActiveAccount, setActiveAccount, useActiveAccount } from '../services/activeAccount.js'
import Loader from './Loader.jsx'

const NO_CONFIRM_KEY = 'arrissa.live.closeNoConfirm'
// Life Tokens, where installed: the selected account's agents' health, opened from the panel's foot.
const LIFE_OPEN_KEY = 'arrissa.live.lifeOpen'
export const LIFE_SHOW_EVENT = 'lt-health-show'
const lifeTone = (pct) => (pct > 60 ? 'ok' : pct > 25 ? 'warn' : 'bad')
const readJSON = (k, fb) => { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : fb } catch { return fb } }
const CUR_SYMBOL = { USD: '$', ZAR: 'R', EUR: '€', GBP: '£', JPY: '¥', AUD: 'A$', NZD: 'NZ$', CAD: 'C$', CHF: 'CHF ', NGN: '₦', INR: '₹' }
const curSymbol = (code) => CUR_SYMBOL[(code || 'USD').toUpperCase()] || ((code ? code + ' ' : '$'))

// Floating live-positions panel. Real-time via WebSocket (tick-driven), no polling.
// Whether it (and any chart windows) is open, plus its dragged position and active
// account: is remembered across refreshes, so it stays floating until closed.
export default function LivePanel() {
  const [open, setOpen] = useState(() => localStorage.getItem('arrissa.live.open') === '1')
  const [accounts, setAccounts] = useState([])
  const [acctsReady, setAcctsReady] = useState(false)   // reserve tab space until loaded
  const [active, setActive] = useState(() => getActiveAccount())   // shared across the app
  const sharedActive = useActiveAccount()
  const [snap, setSnap] = useState(null)
  const [status, setStatus] = useState('connecting')
  const [errMsg, setErrMsg] = useState(null)   // what the broker actually said
  const [pos, setPos] = useState(() => readJSON('arrissa.live.pos', null))  // {left, top} once dragged
  const [expanded, setExpanded] = useState(null)   // position_id whose actions are shown
  // the quick ticket: SELL | lots | BUY, and the risk check it may raise
  const [tradeSymbol, setTradeSymbol] = useState('')
  const [picking, setPicking] = useState(false)    // the instrument picker is open
  const [lots, setLots] = useState('0.01')
  const [ticketBusy, setTicketBusy] = useState(false)
  const [gate, setGate] = useState(null)      // ctx for RiskModal
  const [ticketMsg, setTicketMsg] = useState(null)
  const [orders, setOrders] = useState(null)       // the active account's pending orders
  const [busy, setBusy] = useState({})             // {position_id|'all': true} while acting
  const [err, setErr] = useState(null)
  const [confirm, setConfirm] = useState(null)     // {position_id, label} pending close
  const [confirmAgain, setConfirmAgain] = useState(false)  // "don't ask again" checkbox
  const [noConfirm, setNoConfirm] = useState(() => localStorage.getItem(NO_CONFIRM_KEY) === '1')
  const [charts, setCharts] = useState(() => readJSON('arrissa.live.charts', []))  // open chart windows
  const [mobile, setMobile] = useState(() => typeof window !== 'undefined'
    && window.matchMedia('(max-width: 860px)').matches)
  const wsRef = useRef(null)
  const modalRef = useRef(null)
  const dragRef = useRef(null)
  const hasLife = useModule('life-tokens')
  const [life, setLife] = useState(null)            // every agent where Life Tokens counts
  const [lifeOpen, setLifeOpen] = useState(() => localStorage.getItem(LIFE_OPEN_KEY) === '1')

  // persist the floating state so a refresh restores it
  useEffect(() => { localStorage.setItem('arrissa.live.open', open ? '1' : '0') }, [open])
  // a change made elsewhere (the chat composer) selects that account here too
  useEffect(() => {
    if (sharedActive != null && accounts.some((a) => a.account_number === sharedActive) && sharedActive !== active) {
      setActive(sharedActive)
    }
  }, [sharedActive, accounts, active])
  // seed the shared active from the panel's pick the first time nothing is set
  useEffect(() => {
    if (active != null && getActiveAccount() == null) {
      const a = accounts.find((x) => x.account_number === active)
      setActiveAccount(active, { broker: a?.broker })
    }
  }, [active, accounts])
  useEffect(() => { if (pos) localStorage.setItem('arrissa.live.pos', JSON.stringify(pos)) }, [pos])
  useEffect(() => { localStorage.setItem('arrissa.live.charts', JSON.stringify(charts)) }, [charts])

  // on small screens the panel is a full-screen sheet, not a floating window
  useEffect(() => {
    const mq = window.matchMedia('(max-width: 860px)')
    const onChange = () => setMobile(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  useEffect(() => { localStorage.setItem(LIFE_OPEN_KEY, lifeOpen ? '1' : '0') }, [lifeOpen])
  // Read often while the life section is showing, now and then otherwise (for the dot on the button).
  useEffect(() => {
    if (!hasLife) return
    let dead = false
    const load = () => api.lifeHealth().then((r) => { if (!dead) setLife(r) }).catch(() => {})
    load()
    const t = setInterval(load, open && lifeOpen ? 30000 : 120000)
    return () => { dead = true; clearInterval(t) }
  }, [hasLife, open, lifeOpen])
  // The Life Tokens page's "Show agents' health" opens the panel on its life section.
  useEffect(() => {
    const show = () => { setOpen(true); setLifeOpen(true) }
    window.addEventListener(LIFE_SHOW_EVENT, show)
    return () => window.removeEventListener(LIFE_SHOW_EVENT, show)
  }, [])

  // drag the floating window by its header
  function onDragStart(e) {
    if (mobile) return                       // no dragging the full-screen sheet
    if (e.target.closest('button')) return   // let tab/close clicks through
    const rect = modalRef.current.getBoundingClientRect()
    dragRef.current = { dx: e.clientX - rect.left, dy: e.clientY - rect.top }
    window.addEventListener('mousemove', onDragMove)
    window.addEventListener('mouseup', onDragEnd)
    e.preventDefault()
  }
  function onDragMove(e) {
    const { dx, dy } = dragRef.current || {}
    const el = modalRef.current
    if (!el) return
    const w = el.offsetWidth, h = el.offsetHeight
    const left = Math.max(8, Math.min(e.clientX - dx, window.innerWidth - w - 8))
    const top = Math.max(8, Math.min(e.clientY - dy, window.innerHeight - h - 8))
    setPos({ left, top })
  }
  function onDragEnd() {
    window.removeEventListener('mousemove', onDragMove)
    window.removeEventListener('mouseup', onDragEnd)
  }

  // load the active/selected accounts (both brokers) when the panel opens
  useEffect(() => {
    if (!open) return
    // One list across every installed broker. This used to read Exness's own
    // endpoint and then re-shape TradeLocker's connections separately, which
    // meant a branch per broker here, in the chat picker and on the Accounts
    // page: and the Exness branch went out with its module.
    api.getTradableAccounts().then(({ accounts: pool, active: appActiveRef }) => {
      setAccounts(pool)
      const inPool = (n) => pool.some((a) => a.account_number === n)
      const appActive = appActiveRef?.account != null
        ? (Number(appActiveRef.account) || appActiveRef.account) : null
      const shared = getActiveAccount()
      setActive((cur) => {
        if (shared != null && inPool(shared)) return shared    // the remembered shared active (composer/live)
        if (cur && inPool(cur)) return cur                     // keep a valid current pick
        if (appActive != null && inPool(appActive)) return appActive   // the app's active account (any broker)
        return pool[0]?.account_number || null                 // else the first account
      })
    }).catch(() => {}).finally(() => setAcctsReady(true))
  }, [open])

  // Persistent live WebSocket for the open panel's active tab. It auto-reconnects
  // on any drop (network blip, proxy idle-close, backend restart) and pings to stay
  // warm: so it never silently dies until a refresh.
  useEffect(() => {
    if (!open || !active) return
    setSnap(null)
    setStatus('connecting')
    setExpanded(null)
    let closedByUs = false
    let reconnectTimer = null
    let pingTimer = null

    const connect = () => {
      const token = localStorage.getItem('auth_token')
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      const ws = new WebSocket(`${proto}://${location.host}/ws/positions/${active}?token=${token}`)
      wsRef.current = ws
      ws.onopen = () => {
        // keep traffic flowing so Cloudflare/Caddy (~100s idle) don't close the socket
        clearInterval(pingTimer)
        pingTimer = setInterval(() => { try { if (ws.readyState === 1) ws.send('ping') } catch { /* ignore */ } }, 25000)
      }
      ws.onmessage = (e) => {
        try {
          const d = JSON.parse(e.data)
          // The server says WHY when it can, "Exness refused account 436807609"
          // is worth reading; "Connection error" sends you looking at your wifi.
          if (d.error) { setErrMsg(d.error); setStatus('error') }
          else { setErrMsg(null); setSnap(d); setStatus('live') }
        } catch { /* ignore */ }
      }
      ws.onerror = () => { /* the close handler below drives reconnect */ }
      ws.onclose = (e) => {
        clearInterval(pingTimer)
        if (closedByUs) return
        if (e.code === 4401) { setStatus('error'); return }   // auth failed: don't loop, refresh needed
        setStatus('connecting')                     // reconnecting: not "disconnected"
        reconnectTimer = setTimeout(connect, 2000)  // retry until it's back
      }
    }
    connect()

    return () => {
      closedByUs = true
      clearInterval(pingTimer)
      clearTimeout(reconnectTimer)
      try { wsRef.current?.close() } catch { /* ignore */ }
    }
  }, [open, active])

  // Pending orders are not in the live socket (each broker builds its own
  // snapshot), so they are read beside it: every few seconds while the panel is
  // open, and at once when the number of open trades changes, since a pending
  // order filling is exactly what changes it.
  const ordersLoad = useRef(() => {})
  useEffect(() => {
    if (!open || !active) { setOrders(null); return undefined }
    let live = true
    let timer = null
    setOrders(null)
    const load = () => {
      clearTimeout(timer)
      if (document.hidden) { timer = setTimeout(load, 4000); return }
      api.accountOrders(active)
        .then((r) => { if (live) setOrders(r.orders || []) })
        .catch(() => { /* keep what is shown; the next look may work */ })
        .finally(() => { if (live) timer = setTimeout(load, 4000) })
    }
    ordersLoad.current = load
    load()
    return () => { live = false; clearTimeout(timer); ordersLoad.current = () => {} }
  }, [open, active])
  const openCount = snap?.positions?.length
  useEffect(() => { if (openCount != null) ordersLoad.current() }, [openCount])

  // currency follows the active account (e.g. a ZAR account shows R, not $).
  // Until the account's REAL currency is known we return null so the value shows
  // a ghost placeholder: never a wrong "$" that then flashes to "R".
  const acct = accounts.find((a) => a.account_number === active)
  const curReady = !!acct?.currency
  const cur = curSymbol(acct?.currency)
  const money = (n) => (!curReady || n == null ? null
    : (n < 0 ? '-' : '') + cur + Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }))
  const pnl = (n) => (n > 0 ? 'pnl-up' : n < 0 ? 'pnl-down' : '')

  // ── actions ─────────────────────────────────────────────
  function mark(key, on) {
    setBusy((b) => { const n = { ...b }; if (on) n[key] = true; else delete n[key]; return n })
  }
  // surface per-position failures the endpoint returns (it responds 200 with a
  // results array even when a broker close/break-even actually failed).
  function failMsg(res) {
    const fails = (res?.result || []).filter((r) => r && r.ok === false)
    return fails.length ? (fails[0].error || `${fails.length} action(s) failed`) : null
  }
  async function doBreakEven(positionId = null) {
    const key = positionId || 'all'
    mark(key, true); setErr(null)
    try { const m = failMsg(await api.breakEvenPositions(active, positionId)); if (m) setErr(m) }
    catch (e) { setErr(e.message) }
    finally { mark(key, false) }
  }
  async function doClose(positionId = null) {
    const key = positionId || 'all'
    mark(key, true); setErr(null)
    try {
      const m = failMsg(await api.closePositions(active, positionId))
      if (m) setErr(m)
      else setSnap((s) => (s ? { ...s, positions: positionId == null ? [] : s.positions.filter((p) => String(p.position_id) !== String(positionId)) } : s))
    } catch (e) { setErr(e.message) }
    finally { mark(key, false) }
  }
  async function doCancel(ticket) {
    const key = `o:${ticket}`
    mark(key, true); setErr(null)
    try {
      await api.cancelOrder(active, ticket)
      setOrders((os) => (os || []).filter((o) => o.ticket !== ticket))
    } catch (e) { setErr(e.message) }
    finally { mark(key, false) }
  }
  // target = {position_id, label} for a trade, {ticket, label} for a pending order
  function requestClose(target) {
    if (noConfirm) { if (target.ticket) doCancel(target.ticket); else doClose(target.position_id) }
    else { setConfirmAgain(false); setConfirm(target) }
  }
  function confirmClose() {
    if (confirmAgain) { setNoConfirm(true); localStorage.setItem(NO_CONFIRM_KEY, '1') }
    if (confirm.ticket) doCancel(confirm.ticket)
    else doClose(confirm.position_id)
    setConfirm(null)
  }
  // A trade from the panel goes: check → (usually) straight out. The modal only
  // appears when the check found something, which is the whole point of doing
  // the arithmetic server-side before any model is involved.
  async function submit(side) {
    const symbol = tradeSymbol.trim() || snap?.positions?.[0]?.symbol
    const volume = Number(lots)
    if (!symbol || !volume || volume <= 0 || ticketBusy) return
    setTicketBusy(true)
    setTicketMsg(null)
    try {
      // ALWAYS confirm. A trade opened from this card is one click away from
      // real money and cannot be taken back, so it always gets a look at what it
      // risks and what it makes first, even when nothing is wrong with it. The
      // check still runs before the modal, so it opens already knowing the
      // answer and costs no extra wait.
      const ctx = await api.tradePrecheck({ symbol, side, volume, account: active })
      setGate(ctx)
    } catch (e) {
      setTicketMsg(e.message)
    } finally {
      setTicketBusy(false)
    }
  }

  async function place({ symbol, side, volume, sl, tp, override }) {
    const sym = symbol || gate?.trade?.symbol
    const sd = side || gate?.trade?.side
    const r = await api.tradeExecute({
      symbol: sym, side: sd, volume, sl, tp, account: active, override: !!override,
    })
    setTicketMsg(`${sd} ${volume} ${sym} placed.`)
    ordersLoad.current()
    setTimeout(() => setTicketMsg(null), 6000)
    return r
  }


  function openChart(symbol) {
    const id = `${active}:${symbol}`
    setCharts((cs) => (cs.some((c) => c.id === id) ? cs : cs.concat({ id, symbol, account: active })))
  }
  function closeChart(id) {
    setCharts((cs) => cs.filter((c) => c.id !== id))
    try { localStorage.removeItem(`arrissa.chart.${id}`) } catch { /* ignore */ }
  }

  return (
    <>
      <button className="live-fab" onClick={() => setOpen((o) => !o)} title="Live positions">
        <Briefcase size={22} strokeWidth={2} />
        {/* An agent dead on any account shows here, on the button, before anything is opened. */}
        {hasLife && life?.enabled && (life.agents || []).some((a) => !a.alive) && (
          <span className="live-fab-dot" title="An agent has died (Life Tokens)" />
        )}
      </button>

      {/* the remembered drag position is DESKTOP-only, applying it on a phone would
          override the full-screen-sheet CSS and park the sheet off-screen */}
      {open && (
        <div className={'live-modal' + (mobile ? ' live-modal--mobile' : '')} ref={modalRef}
             style={!mobile && pos ? { left: pos.left, top: pos.top, right: 'auto', bottom: 'auto' } : undefined}>
          <div className="live-head" onMouseDown={onDragStart}>
            <div className="live-tabs">
              {!acctsReady
                ? [0, 1].map((i) => <span key={i} className="live-tab-ghost live-ghost" aria-hidden="true" />)
                : accounts.map((a) => (
                    <button key={a.account_number}
                            className={'live-tab' + (a.account_number === active ? ' live-tab--active' : '')}
                            onClick={() => { setActive(a.account_number); setActiveAccount(a.account_number, { broker: a.broker }) }}>
                      {/* An account number alone does not say whose it is, and
                          these tabs mix brokers. The mark does. */}
                      <BrokerLogo size={16} src={a.logo}
                                  broker={a.broker} />
                      {a.account_number}
                      <span className="live-tab-tag">{a.is_real ? 'Real' : 'Demo'}</span>
                    </button>
                  ))}
            </div>
            <button className="live-close" onClick={() => setOpen(false)} title="Close"><X size={18} /></button>
          </div>

          <div className="live-stats">
            <Stat label="Balance" value={money(snap?.balance)} />
            <Stat label="Equity" value={money(snap?.equity)} />
            <Stat label="Floating P/L" value={money(snap?.floating_profit)} cls={pnl(snap?.floating_profit)} />
          </div>

          <div className="live-status">
            <span className={'live-dot' + (status === 'live' ? ' live-dot--on' : '')} />
            {status === 'live' ? 'Live' : status === 'connecting' ? 'Connecting…'
              : status === 'error' ? (errMsg || 'Connection error') : 'Disconnected'}
          </div>

          <div className="live-positions">
            <div className="live-row live-row--head">
              <span>Symbol</span><span>Side</span><span>Lots</span><span className="live-right">P/L</span><span />
            </div>
            {!snap ? (
              <Loader compact />
            ) : snap.positions.length === 0 ? (
              <p className="live-empty">No open trades</p>
            ) : (
              snap.positions.map((p) => {
                const isOpen = expanded === p.position_id
                const label = `${p.symbol} ${p.side} ${p.volume}`
                return (
                  <div key={p.position_id}>
                    <div className={'live-row live-row--trade' + (isOpen ? ' live-row--open' : '')}
                         onClick={() => setExpanded(isOpen ? null : p.position_id)}>
                      <span className="live-sym">
                        <InstrumentFlag symbol={p.symbol} size="sm" />
                        {p.symbol}
                      </span>
                      <span className={'live-side live-side--' + p.side}>{p.side}</span>
                      <span>{p.volume}</span>
                      <span className={'live-right ' + pnl(p.profit)}>{money(p.profit)}</span>
                      <span className="live-row-btns">
                        <button className="live-rowbtn" title="Show chart"
                                onClick={(e) => { e.stopPropagation(); openChart(p.symbol) }}>
                          <CandlestickChart size={14} strokeWidth={1.75} />
                        </button>
                        <button className="live-rowbtn live-rowbtn--danger" title="Close this trade"
                                onClick={(e) => { e.stopPropagation(); requestClose({ position_id: p.position_id, label }) }}>
                          <Trash2 size={14} strokeWidth={1.75} />
                        </button>
                      </span>
                    </div>
                    {isOpen && (
                      <div className="live-row-actions">
                        <button className="live-mini-btn" disabled={busy[p.position_id]}
                                onClick={() => doBreakEven(p.position_id)}>
                          <Scale size={13} strokeWidth={1.9} /> Break even
                        </button>
                        <button className="live-mini-btn live-mini-btn--danger" disabled={busy[p.position_id]}
                                onClick={() => requestClose({ position_id: p.position_id, label })}>
                          <XCircle size={13} strokeWidth={1.9} /> Close
                        </button>
                      </div>
                    )}
                  </div>
                )
              })
            )}

            {orders && orders.length > 0 && (
              <>
                <div className="live-subhead">
                  Pending orders <span className="live-subhead-n">{orders.length}</span>
                </div>
                {orders.map((o) => {
                  const dir = String(o.side).startsWith('sell') ? 'sell' : 'buy'
                  const kind = String(o.side).replace(/^(buy|sell)_?/, '').replace(/_/g, ' ')
                  const label = `${o.symbol} ${dir} ${kind} ${o.volume} at ${o.price}`
                  const levels = [o.sl ? `SL ${o.sl}` : null, o.tp ? `TP ${o.tp}` : null].filter(Boolean).join(' · ')
                  return (
                    <div key={o.ticket} className="live-order">
                      <div className="live-row live-row--order">
                        <span className="live-sym">
                          <InstrumentFlag symbol={o.symbol} size="sm" />
                          {o.symbol}
                        </span>
                        <span className={'live-side live-side--' + dir}>{dir} {kind}</span>
                        <span>{o.volume}</span>
                        <span className="live-right live-order-px">@ {o.price}</span>
                        <span className="live-row-btns">
                          <button className="live-rowbtn" title="Show chart" onClick={() => openChart(o.symbol)}>
                            <CandlestickChart size={14} strokeWidth={1.75} />
                          </button>
                          <button className="live-rowbtn live-rowbtn--danger" title="Cancel this order"
                                  disabled={busy[`o:${o.ticket}`]}
                                  onClick={() => requestClose({ ticket: o.ticket, label })}>
                            <Trash2 size={14} strokeWidth={1.75} />
                          </button>
                        </span>
                      </div>
                      {levels && <div className="live-order-levels">{levels}</div>}
                    </div>
                  )
                })}
              </>
            )}
          </div>

          {err && <div className="live-status" style={{ color: 'var(--danger)' }}>{err}</div>}

          {/* Quick ticket: SELL left, size middle, BUY right. The symbol sits
              above rather than in that row, so the three controls stay the shape
              they were asked for, and a ticket needs to know what it is buying. */}
          <div className="live-ticket-wrap">
          {/* Tapped, not typed: it opens the picker (full screen on a phone). */}
          <div className="live-ticket-sym">
            <button type="button" className="tk-sym tk-sym--pick" onClick={() => setPicking(true)}
                    aria-label="Choose instrument">
              <InstrumentFlag symbol={tradeSymbol || snap?.positions?.[0]?.symbol} size="sm" />
              <span className={'tk-sym-text' + (tradeSymbol ? '' : ' tk-sym-text--ph')}>
                {tradeSymbol || snap?.positions?.[0]?.symbol || 'Choose instrument'}
              </span>
              <ChevronDown size={15} strokeWidth={2} />
            </button>
          </div>
          <div className="live-ticket">
            <button className="tk-btn tk-btn--sell" disabled={ticketBusy}
                    onClick={() => submit('sell')}>Sell</button>
            <input className="tk-lots" value={lots} inputMode="decimal"
                   onChange={(e) => setLots(e.target.value.replace(/[^\d.]/g, ''))}
                   aria-label="Lot size" />
            <button className="tk-btn tk-btn--buy" disabled={ticketBusy}
                    onClick={() => submit('buy')}>Buy</button>
          </div>
          {ticketMsg && <p className="live-ticket-msg">{ticketMsg}</p>}
          </div>

          {hasLife && lifeOpen && (
            <LifeSection life={life} account={active} />
          )}

          {(hasLife || (snap && snap.positions.length > 0)) && (
            <div className="live-foot">
              {hasLife && (
                <button className={'live-mini-btn live-life-btn' + (lifeOpen ? ' live-life-btn--on' : '')}
                        onClick={() => setLifeOpen((v) => !v)} aria-expanded={lifeOpen}
                        title="This account's agents' life (Life Tokens)">
                  <HeartPulse size={14} strokeWidth={1.9} /> Life
                  {lifeOpen ? <ChevronDown size={13} /> : <ChevronUp size={13} />}
                </button>
              )}
              {snap && snap.positions.length > 0 && (
                <>
                  <button className="live-mini-btn" disabled={busy.all} onClick={() => doBreakEven(null)}>
                    <Scale size={14} strokeWidth={1.9} /> Break even all
                  </button>
                  <button className="live-mini-btn live-mini-btn--danger" disabled={busy.all}
                          onClick={() => requestClose({ position_id: null, label: `all ${snap.positions.length} trades` })}>
                    <XCircle size={14} strokeWidth={1.9} /> Close all
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      )}

      {picking && open && (
        <InstrumentPicker
          account={active}
          current={tradeSymbol || snap?.positions?.[0]?.symbol}
          openSymbols={(snap?.positions || []).map((p) => p.symbol)}
          onPick={(s) => { setTradeSymbol(s); setTicketMsg(null) }}
          onClose={() => setPicking(false)}
        />
      )}

      {/* Its own modal, deliberately not hung off the Live card: it is a decision
          about money, and it must survive the panel being dragged or scrolled. */}
      {gate && (
        <RiskModal
          ctx={gate}
          onClose={() => setGate(null)}
          onPlace={({ volume, sl, tp, override }) =>
            place({ symbol: gate.trade.symbol, side: gate.trade.side, volume, sl, tp, override })}
        />
      )}

      {confirm && (
        <div className="modal-overlay" style={{ zIndex: 80 }} {...backdrop(() => setConfirm(null))}>
          <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 400 }}>
            <div className="modal-head">
              <AlertTriangle className="modal-warn-icon" size={18} strokeWidth={1.75} />
              <span className="modal-title">{confirm.ticket ? 'Cancel this order?' : 'Close this trade?'}</span>
            </div>
            <p className="modal-body">
              {confirm.ticket ? <>Cancel <strong>{confirm.label}</strong>? The order is removed and will not fill.</>
                : confirm.position_id ? <>Close <strong>{confirm.label}</strong>? This exits the position at market.</>
                : <>Close <strong>{confirm.label}</strong>? This exits every open position at market.</>}
            </p>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, margin: '4px 0 16px', cursor: 'pointer' }}>
              <input type="checkbox" checked={confirmAgain} onChange={(e) => setConfirmAgain(e.target.checked)} />
              Don’t ask again
            </label>
            <div className="modal-actions">
              <button className="btn btn--ghost" onClick={() => setConfirm(null)}>
                {confirm.ticket ? 'Keep it' : 'Cancel'}
              </button>
              <button className="btn btn--danger" onClick={confirmClose}>
                {confirm.ticket ? 'Cancel order' : 'Close trade'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* detachable chart windows: stay open even when the panel is closed */}
      {charts.map((c, i) => (
        <ChartWindow key={c.id} id={c.id} symbol={c.symbol} account={c.account} index={i}
                     onClose={() => closeChart(c.id)} />
      ))}
    </>
  )
}

function Stat({ label, value, cls }) {
  return (
    <div className="live-stat">
      <span className="live-stat-label">{label}</span>
      {value == null
        ? <span className="live-stat-value live-ghost" aria-hidden="true">&nbsp;</span>
        : <span className={'live-stat-value ' + (cls || '')}>{value}</span>}
    </div>
  )
}

// The selected account's agents, from Life Tokens: life left, today's spending, each body part.
function LifeSection({ life, account }) {
  if (!life) return <div className="live-life"><p className="live-life-note">Reading their life…</p></div>
  const here = (life.agents || []).filter((a) => String(a.account) === String(account))
  if (!life.enabled || !here.length) {
    return (
      <div className="live-life">
        <p className="live-life-note">
          {!life.enabled ? 'Life Tokens is switched off for every account.' : `Life Tokens is off for ${account}.`}{' '}
          <Link to="/life-tokens">Switch it on</Link>
        </p>
      </div>
    )
  }
  return (
    <div className="live-life">
      {here.map((a) => (
        <div key={a.agent} className="live-life-agent">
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
                <span key={p} className={'live-life-part live-life-part--' + lifeTone(pct)}>
                  {p} {Math.round(pct)}%
                </span>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  )
}
