import { useEffect, useRef, useState } from 'react'
import { Plus, MessageSquare, Calendar, Bell, ChevronDown, Check, Star, Zap, Mic, ShieldCheck,
         X, Minus, Newspaper, Megaphone, Send, Wallet, Plug, Shield, CreditCard, Settings,
         Bot as BotIcon, Target, ChevronLeft, ChevronRight } from 'lucide-react'
import EntryBot from './EntryBot.jsx'
import InstrumentFlag from './InstrumentFlag.jsx'

// The one picture of the product on the home page, and it is not a picture: the chat
// page drawn in code, with the trade confirmation, the economic calendar and the
// news and Truth Social notifications all open at once.
//
// Being real layout is what makes it responsive. A screenshot can only shrink until
// its text is unreadable; this rearranges itself with container queries (Home.css),
// so the sidebar goes first, and below phone width the panes become tabs.
//
// It stays honest because the market content is real, copied from the live database
// on 7 Nov 2026: the candles are XAUUSD M15 from 23 and 24 July, the Truth Social post
// is from 24 July, and the headline and calendar rows are from Friday 6 November. The
// app rated both the post and the headline high impact. The account, the conversation
// and the trade are the example, and the caption under this scene says so. If this is
// ever edited, keep to that split: no invented headlines, and above all no invented
// words for a real person.

// open, high, low, close
const CANDLES = [[4041.1,4059.0,4040.5,4058.6],[4058.6,4067.6,4055.4,4056.4],[4056.4,4059.0,4042.7,4043.3],[4043.5,4051.4,4040.1,4048.1],[4047.9,4056.9,4042.2,4056.4],[4056.3,4060.8,4051.6,4056.9],[4057.1,4061.8,4055.9,4058.0],[4058.0,4059.4,4049.5,4051.3],[4051.2,4056.8,4045.4,4046.9],[4047.0,4053.3,4042.2,4048.0],[4048.1,4051.1,4046.8,4048.6],[4048.7,4050.9,4047.4,4050.3],[4050.3,4051.3,4045.8,4050.2],[4050.2,4050.9,4046.9,4049.9],[4049.9,4051.9,4047.9,4051.3],[4051.4,4054.7,4046.8,4047.3],[4047.4,4050.6,4046.1,4047.4],[4047.3,4049.3,4041.7,4043.0],[4042.9,4044.5,4041.7,4041.9],[4042.0,4044.3,4040.5,4042.1],[4042.1,4045.3,4040.6,4044.7],[4044.6,4048.5,4044.5,4046.4],[4046.4,4048.4,4044.7,4046.0],[4046.3,4048.6,4042.9,4043.4],[4043.3,4049.3,4043.1,4048.1],[4048.2,4051.1,4045.7,4045.7],[4045.9,4051.0,4044.8,4049.9],[4050.0,4051.3,4048.2,4049.7],[4049.4,4050.7,4047.5,4050.2],[4050.5,4050.6,4048.9,4049.9],[4049.9,4050.2,4047.4,4049.2],[4050.7,4050.8,4048.6,4049.1],[4049.1,4050.3,4049.1,4049.9],[4049.9,4050.6,4048.9,4049.3],[4049.3,4050.6,4048.6,4049.5],[4049.5,4050.0,4047.4,4048.4],[4048.5,4050.0,4047.0,4049.2],[4049.4,4050.8,4046.9,4048.4],[4048.4,4049.8,4046.5,4047.0],[4047.1,4050.0,4041.4,4041.7],[4041.8,4048.1,4041.1,4046.6],[4046.9,4050.3,4044.9,4049.4],[4049.4,4050.9,4048.4,4050.1],[4050.1,4050.4,4040.0,4042.6],[4042.4,4045.9,4041.5,4042.9],[4042.9,4050.6,4041.6,4049.9],[4049.8,4050.3,4041.5,4043.5],[4043.5,4046.0,4041.0,4045.6],[4045.6,4048.3,4042.6,4046.7],[4046.8,4048.1,4041.3,4041.8],[4041.8,4042.0,4023.1,4024.7],[4024.5,4032.2,4023.0,4031.7],[4031.7,4033.6,4028.1,4030.2],[4030.3,4033.4,4030.3,4031.5],[4031.6,4032.3,4028.3,4029.4],[4029.3,4030.2,4027.0,4028.3],[4028.3,4030.5,4027.7,4030.0],[4029.8,4030.6,4025.9,4026.7],[4026.9,4028.8,4025.7,4027.2],[4027.0,4032.4,4025.2,4027.7],[4027.7,4029.9,4022.3,4026.1],[4026.1,4031.6,4023.9,4024.9],[4024.9,4029.4,4021.9,4023.0],[4023.0,4026.3,4022.8,4026.0]]

const TOP = 4072
const BOTTOM = 4008
const yOf = (price) => ((TOP - price) / (TOP - BOTTOM)) * 100

const TRADE = { entry: 4040, stop: 4052, target: 4016, lots: 0.08, risk: '96.00', reward: '192.00' }

const LEVELS = [
  { key: 'stop', label: 'Stop', price: TRADE.stop },
  { key: 'entry', label: 'Entry', price: TRADE.entry },
  { key: 'target', label: 'Target', price: TRADE.target },
]

const RECENTS = ['Check gold after payrolls', 'Analyse GBPUSD and EURUSD', 'Last five stories on gold',
                 'Any Trump posts today?', 'Break even on my sells']

const MENU = [[Wallet, 'Accounts'], [Plug, 'Connections'], [Shield, 'Risk Settings'],
              [CreditCard, 'Plans & Billing'], [Settings, 'Settings']]

// Friday 6 November 2026, as the calendar printed them.
const RELEASES = [
  { time: '13:30', flag: 'us', event: 'Non Farm Payrolls', actual: '165K', forecast: '65K', previous: '60K', beat: 'up' },
  { time: '13:30', flag: 'us', event: 'Unemployment Rate', actual: '4.1', forecast: '4.2', previous: '4.2', beat: 'down' },
  { time: '13:30', flag: 'ca', event: 'Unemployment Rate', actual: '6.7', forecast: '6.5', previous: '6.5', beat: 'up' },
  { time: '15:00', flag: 'us', event: 'Michigan Sentiment', actual: '51', forecast: '48', previous: '46.3', beat: 'up' },
]

const PANES = [['chat', 'Chat'], ['trade', 'Trade'], ['calendar', 'Calendar']]

function Chart() {
  const holder = useRef(null)
  const [last, setLast] = useState(CANDLES[CANDLES.length - 1])

  // The forming bar is the only thing that moves. It wanders inside a small range
  // around where the real one closed, and only while the chart is on screen.
  useEffect(() => {
    const el = holder.current
    if (!el || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return undefined
    let timer = null
    const io = new IntersectionObserver(([e]) => {
      clearInterval(timer)
      if (!e.isIntersecting) return
      timer = setInterval(() => {
        setLast(([o, h, l, c]) => {
          const next = Math.max(4021.5, Math.min(4029.5, c + (Math.random() - 0.5) * 1.6))
          return [o, Math.max(h, next), Math.min(l, next), next]
        })
      }, 1100)
    })
    io.observe(el)
    return () => { io.disconnect(); clearInterval(timer) }
  }, [])

  const bars = [...CANDLES.slice(0, -1), last]
  const slot = 640 / bars.length
  return (
    <div className="sc-chart" ref={holder}>
      <div className="sc-chart-head">
        <InstrumentFlag symbol="XAUUSD" size="sm" />
        <strong>XAUUSD</strong>
        <span className="sc-chart-tf">M15</span>
        <span className="sc-live"><i /> Live</span>
      </div>
      <div className="sc-chart-plot">
        <svg viewBox="0 0 640 100" preserveAspectRatio="none" aria-hidden="true">
          {bars.map(([o, h, l, c], i) => {
            const x = i * slot + slot / 2
            const up = c >= o
            const top = yOf(Math.max(o, c))
            return (
              <g key={i} className={up ? 'sc-up' : 'sc-down'}>
                <line x1={x} x2={x} y1={yOf(h)} y2={yOf(l)} vectorEffect="non-scaling-stroke" />
                <rect x={x - slot * 0.32} width={slot * 0.64} y={top}
                      height={Math.max(0.5, yOf(Math.min(o, c)) - top)} />
              </g>
            )
          })}
        </svg>
        {LEVELS.map((l) => (
          <div className={`sc-level sc-level--${l.key}`} style={{ top: `${yOf(l.price)}%` }} key={l.key}>
            <span>{l.label} {l.price.toLocaleString('en-US')}</span>
          </div>
        ))}
        <div className="sc-level sc-level--now" style={{ top: `${yOf(last[3])}%` }}>
          <span>{last[3].toFixed(1)}</span>
        </div>
      </div>
    </div>
  )
}

function Conversation() {
  return (
    <div className="sc-thread">
      <div className="sc-bubble">Check gold. Is there a trade worth taking after that payrolls number?</div>
      <div className="sc-reply">
        <span className="sc-used"><Check size={12} strokeWidth={3} /> Read the news, calendar, Fed odds, positioning and price</span>
        <p>
          <strong>Bearish, medium conviction.</strong> Payrolls printed 165K against a 65K forecast,
          the dollar jumped and gold lost support at 4,040. I would not chase it down here. A retest
          of 4,040 is the better place to sell, with the stop above the last swing.
        </p>
        <Chart />
        <div className="sc-card">
          <div className="sc-card-head">
            <span className="sc-sell">SELL LIMIT</span>
            <strong>XAUUSD</strong>
            <span className="sc-muted">{TRADE.lots} lots</span>
            <span className="sc-stars" title="Confidence 3 of 5">
              {[1, 2, 3, 4, 5].map((i) => (
                <Star key={i} size={13} strokeWidth={1.75} fill={i <= 3 ? 'currentColor' : 'none'}
                      className={i <= 3 ? 'is-on' : ''} />
              ))}
            </span>
          </div>
          <div className="sc-card-levels">
            <div><span>Entry</span><b>4,040</b></div>
            <div><span>Stop</span><b>4,052</b></div>
            <div><span>Target</span><b>4,016</b></div>
          </div>
          <span className="sc-btn sc-btn--wide"><Zap size={14} strokeWidth={2} /> Place this trade</span>
        </div>
      </div>
    </div>
  )
}

function Composer() {
  return (
    <div className="sc-composer">
      <span className="sc-account">
        <Check size={12} strokeWidth={3} />
        10482217 <em>Demo</em>
      </span>
      <div className="sc-input"><span>Message Hexapus</span><Mic size={15} /></div>
      <small>Hexapus can place real trades. Review actions carefully.</small>
    </div>
  )
}

function CalendarCard() {
  return (
    <section className="sc-panel">
      <header className="sc-panel-head">
        <Calendar size={14} />
        <strong>Economic calendar</strong>
        <span className="sc-daynav"><ChevronLeft size={13} /> Fri 6 Nov <ChevronRight size={13} /></span>
      </header>
      <ul className="sc-cal">
        {RELEASES.map((r) => (
          <li key={r.flag + r.event}>
            <span className="sc-cal-time">{r.time}</span>
            <img src={`/flags/${r.flag}.svg`} alt="" width="16" height="16" />
            <span className="sc-cal-name"><i />{r.event}</span>
            <b className={`sc-beat sc-beat--${r.beat}`}>{r.actual}</b>
            <span className="sc-cal-num">{r.forecast}</span>
            <span className="sc-cal-num">{r.previous}</span>
          </li>
        ))}
      </ul>
      <footer className="sc-cal-foot">
        <span>High impact only</span><span>actual</span><span>fcst</span><span>prev</span>
      </footer>
    </section>
  )
}

function TradeModal() {
  const Amount = ({ label, tone, sign, value }) => (
    <div className={`sc-out sc-out--${tone}`}>
      <i>{label}</i>
      <div className="sc-amt">
        <span className="sc-step"><Minus size={12} strokeWidth={2.4} /></span>
        <b><u>{sign}</u>{value}<small>USD</small></b>
        <span className="sc-step"><Plus size={12} strokeWidth={2.4} /></span>
      </div>
    </div>
  )
  return (
    <section className="sc-modal">
      <header className="sc-modal-head">
        <h4><ShieldCheck size={17} strokeWidth={1.9} /> Confirm this trade</h4>
        <span className="sc-x"><X size={15} strokeWidth={2} /></span>
      </header>
      <p className="sc-modal-sub">
        <InstrumentFlag symbol="XAUUSD" size="sm" /><span className="sc-sideword">sell</span>{TRADE.lots} lots of XAUUSD
      </p>
      <div className="sc-outcome">
        <Amount label="If your stop is hit" tone="loss" sign="−" value={TRADE.risk} />
        <Amount label="If your target is hit" tone="win" sign="+" value={TRADE.reward} />
      </div>
      <div className="sc-reply-box">
        <span>Or tell it what you want, “risk 50, stop below yesterday&rsquo;s low”</span>
        <i><Send size={13} /></i>
      </div>
      <footer className="sc-modal-foot">
        <span className="sc-btn sc-btn--ghost">Cancel</span>
        <span className="sc-btn">Sell {TRADE.lots} XAUUSD</span>
      </footer>
    </section>
  )
}

function Alerts() {
  return (
    <div className="sc-alerts">
      <div className="sc-stack">
        <span className="sc-layer sc-layer--2" />
        <span className="sc-layer sc-layer--1" />
        <article className="sc-toast sc-toast--hot">
          <header>
            <strong>
              <Newspaper size={14} strokeWidth={1.9} />
              <InstrumentFlag symbol="XAUUSD" size="sm" />
              US Jobs Smash Forecasts, Sending Gold and Bitcoin Lower
            </strong>
            <span className="sc-count">3</span>
          </header>
          <footer><span>Analyse this</span><span className="sc-quiet">Show all 3</span></footer>
        </article>
      </div>
      <div className="sc-stack sc-stack--truth">
        <article className="sc-toast sc-toast--hot">
          <header>
            <strong><Megaphone size={14} strokeWidth={1.9} /> @realDonaldTrump, market-moving post</strong>
          </header>
          <p>&ldquo;&hellip;considering they are paying substantial TARIFFS to the United States, but
            the original Deal on the Bridge&hellip; no longer stands.&rdquo;</p>
          <em>Tariffs and trade deal changes</em>
          <footer><span>Analyse this</span></footer>
        </article>
      </div>
    </div>
  )
}

export default function AppScene() {
  const [pane, setPane] = useState('chat')
  const scene = useRef(null)
  const [seen, setSeen] = useState(false)

  // The notifications arrive when the window comes into view, once, the same way
  // they would land on someone already looking at the app.
  useEffect(() => {
    const el = scene.current
    if (!el) return undefined
    const io = new IntersectionObserver(([e]) => {
      if (e.isIntersecting) { setSeen(true); io.disconnect() }
    }, { threshold: 0.15 })
    io.observe(el)
    return () => io.disconnect()
  }, [])

  return (
    <figure className={'sc' + (seen ? ' is-seen' : '')} ref={scene}
            aria-label="The EntryStation chat page, with the assistant proposing a gold trade, the trade confirmation open, the economic calendar open, and news and Truth Social notifications on screen.">
      <div className="sc-win">
        <div className="sc-bar">
          <span className="sc-dots"><i /><i /><i /></span>
          <span className="sc-bar-title">EntryStation</span>
        </div>
        <div className="sc-app">
          <aside className="sc-side">
            <div className="sc-brand">
              <img src="/entry-station-mark.png" alt="" width="22" height="22" className="brand-mark" />
              EntryStation
            </div>
            <span className="sc-new"><Plus size={14} /> New chat</span>
            <span className="sc-label">Recents</span>
            <ul className="sc-recents">
              {RECENTS.map((t, i) => <li className={i === 0 ? 'is-on' : ''} key={t}>{t}</li>)}
            </ul>
            <ul className="sc-menu">
              <li><BotIcon size={14} /> Agents</li>
              <li><Target size={14} /> Autopilot</li>
              {MENU.map(([I, t]) => <li key={t}><I size={14} /> {t}</li>)}
            </ul>
          </aside>

          <div className="sc-main">
            <header className="sc-top">
              <span className="sc-top-title"><MessageSquare size={14} className="sc-hide" /> Chat</span>
              <span className="sc-model"><EntryBot size={16} /> Hexapus <ChevronDown size={12} /></span>
              <span className="sc-top-right">
                <span className="sc-icon is-on"><Calendar size={15} /></span>
                <span className="sc-icon"><Bell size={15} /><b>2</b></span>
                <span className="sc-user"><i>DR</i><span>David Richchild</span></span>
              </span>
            </header>

            <div className="sc-cols" data-pane={pane}>
              {/* Only exist on narrow screens, where the panes take turns. The
                  notifications are outside the turns: they stay on screen, above. */}
              <div className="sc-tabs" role="tablist" aria-label="Parts of the app">
                {PANES.map(([key, label]) => (
                  <button key={key} type="button" role="tab" aria-selected={pane === key}
                          className={pane === key ? 'is-on' : ''} onClick={() => setPane(key)}>
                    {label}
                  </button>
                ))}
              </div>
              <div className="sc-col-chat" data-part="chat">
                <Conversation />
                <Composer />
              </div>
              <div className="sc-rail">
                <div data-part="calendar"><CalendarCard /></div>
                <div data-part="trade"><TradeModal /></div>
                <div className="sc-part-alerts"><Alerts /></div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </figure>
  )
}
