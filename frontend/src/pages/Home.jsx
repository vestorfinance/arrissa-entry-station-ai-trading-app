import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ArrowUpRight, ArrowRight, Check, Minus, Cloud, Server, CandlestickChart,
         Newspaper, CalendarClock, Landmark, Gauge, MessageSquare, TrendingUp, Scale,
         ShieldCheck, Users, Lock, Plus, Mic, Box } from 'lucide-react'
import { moduleIcon } from '../services/sections.js'
import * as api from '../services/api.js'
import EntryBot from '../components/EntryBot.jsx'
import AppScene from '../components/AppScene.jsx'
import { SiteHeader, SiteFooter, storeCatalogue } from '../components/SiteChrome.jsx'
import './Home.css'

// The front door. The previous page is kept at ./backup/Home.2026-11-07.jsx.
//
// The whole idea: the assistant is a character, and the character is our logo. Six
// candlesticks around a hexagon become a living thing, one body rooted at its corners
// (components/EntryBot.jsx), and that bot is who you trade with. There are no screenshots on this page. The one view of the app is
// drawn in code (components/AppScene.jsx), so it follows the theme and rearranges for
// a phone instead of shrinking.
//
// The words are the product's own: the desk, a read, a goal, limits, watches, analysts,
// Hexapus. An early draft borrowed another company's phrasing and the owner sent it back.
//
// Design language, unchanged: pills, no shadows, no outlines, separation by elevation.
// A hairline is allowed in the light theme, and only where white would sit on white.
//
// Three rules from the page before this one still hold, and they matter more than the
// look does:
//
//   Nothing is invented. No customer logos we do not have, no testimonials nobody
//   gave, no metrics nobody measured. Counts come from the live catalogue.
//
//   Nothing implies a result. The product makes a plan and places a trade. No number
//   on this page is money anybody made.
//
//   Write it as you would say it. Full sentences and ordinary words, the reader
//   addressed as "you". Slogans belong in the hero and the closing line, nowhere else.

// One colour per analyst. These are the page's only colours besides the app's own accent.
const JOBS = [
  { key: 'analyst', name: 'Market analyst', color: '#4d3dff',
    what: 'Runs your own analysis on any instrument and tells you what it thinks, including when the answer is to wait.',
    chat: [
      ['you', 'Analyse EURJPY'],
      ['bot', 'No trade yet. The fundamentals lean bullish, but price has not confirmed it. Wait for a 15 minute close above 186.70. A break below 186.20 weakens the case.'],
    ] },
  { key: 'autopilot', name: 'Autopilot trader', color: '#8b3dff',
    what: 'Takes a goal, agrees a plan with you, then trades it inside your limits and watches its levels between looks.',
    chat: [
      ['you', 'Trade gold and the majors this week. Risk 1% a trade and never hold over the weekend.'],
      ['bot', 'Here is the plan. I will look for intraday setups, put a stop and a target on every trade, and be flat before Friday’s close. Approve it and I start.'],
    ],
    action: 'Approve plan' },
  { key: 'news', name: 'News watcher', color: '#12a8ff',
    what: 'Scores financial news for impact, and only interrupts you for the stories that can move what you trade.',
    chat: [
      ['bot', 'High impact on gold: US Jobs Smash Forecasts, Sending Gold and Bitcoin Lower.'],
      ['you', 'What does that mean for my short?'],
      ['bot', 'It supports the idea, but the move is already large. I would not add here. Your stop is still above your entry.'],
    ] },
  { key: 'calendar', name: 'Calendar watcher', color: '#f59e0b',
    what: 'Warns you before a big release, and tells you the number the moment it prints.',
    chat: [
      ['bot', 'Non Farm Payrolls in 5 minutes. Forecast 65K, previous 60K.'],
      ['bot', 'Printed 165K, well above the forecast.'],
      ['you', 'Analyse this'],
    ] },
  { key: 'truth', name: 'Truth Social filter', color: '#ff2fa8',
    what: 'Reads Donald Trump’s posts as they land, ignores the noise, and keeps the ones with market impact along with the reason.',
    chat: [
      ['bot', 'New post from @realDonaldTrump, rated high impact. Reason: tariffs and trade deal changes.'],
      ['you', 'Does that touch anything I trade?'],
      ['bot', 'USDCAD most directly. You have no position there, so nothing needs doing yet.'],
    ] },
  { key: 'risk', name: 'Risk manager', color: '#10c98f',
    what: 'Works out stops, targets and position size from market structure and your risk, and refuses anything that breaks your rules.',
    chat: [
      ['you', 'Buy 0.35 gold, stop 4033'],
      ['bot', 'Refused. A long from 4032.9 cannot have its stop at 4033.0. A stop has to sit below a buy. Do you want it at 4019, under the last swing?'],
    ] },
]

const SOURCES = [
  { Icon: CandlestickChart, tone: 'indigo', name: 'Market data' },
  { Icon: Newspaper, tone: 'ok', name: 'Market news' },
  { Icon: CalendarClock, tone: 'amber', name: 'Economic calendar' },
  { Icon: Landmark, tone: 'blue', name: 'Fed Watch' },
  { Icon: Gauge, tone: 'orange', name: 'Retail sentiment' },
  { Icon: TrendingUp, tone: 'teal', name: 'Bond yields' },
  { Icon: MessageSquare, tone: 'pink', name: 'Truth Social' },
]

// What the desk actually wrote during a live session on 6 Nov 2026, lightly trimmed.
const DESK = [
  { tag: 'sat down', tone: 'plain', text: 'USDJPY M15 trading above the 20-bar high, 158.54 now.' },
  { tag: 'read the market', tone: 'read', text: 'USDJPY: long, conviction 3 of 5. Wrong if it closes decisively below 158.00.' },
  { tag: 'refused', tone: 'no', text: 'Buy 0.3 USDJPY. The market closes for the weekend within the hour and this goal does not hold over it.' },
  { tag: 'thinking', tone: 'plain', text: 'No trade placed. Waiting for the next session to act on USDJPY.' },
]

const SAFETY = [
  { Icon: Scale, title: 'Margin is checked before execution',
    body: 'If there is not enough free margin, the order is refused, you are shown exactly how much you are short, and you are offered a size that does fit.' },
  { Icon: ShieldCheck, title: 'Position sizes that are actually valid',
    body: 'Volumes are adjusted to meet each instrument’s minimum, so an order never fails on a technicality, and you are always told when an adjustment was made.' },
  { Icon: Users, title: 'Your account stays private',
    body: 'Trading accounts are kept apart from one another. No other member can see or touch your positions, your orders or your account details.' },
  { Icon: Lock, title: 'Your money stays with your broker',
    body: 'Your deposits are never held here. Funds, margin and execution all stay with your broker. We are the intelligence and control layer, never your custodian.' },
]

const FAQ = [
  { q: 'Can it trade without me?',
    a: 'Only if you start a goal and approve its plan. Until then it proposes and you press the button. A running goal can be paused or stopped whenever you want, and the limits you agreed are checked in code before every order, rather than by asking the model to behave.' },
  { q: 'Do you hold my money?',
    a: 'No. Your funds, your margin and your execution all stay with your broker. We give you the market intelligence and the trading controls over an account that remains entirely yours, and we never take custody of your deposits.' },
  { q: 'Do you store my broker password?',
    a: 'It depends on how you connect. A TradeLocker password is used once to get a session and is never stored. A MetaTrader 5 connection, including the Exness gateway, has to be able to log back in by itself, so that password is kept encrypted. You can connect with an investor password instead, which shows prices and positions but cannot place orders.' },
  { q: 'Which brokers does it work with?',
    a: 'Exness and TradeLocker out of the box. The MT5 Gateway module lets you add any other MetaTrader 5 broker by importing a capture from its web terminal.' },
  { q: 'What happens if I cancel my subscription?',
    a: 'Your account switches to read-only. You can still open your previous conversations, your analysts and your settings, but new automated activity stops until you subscribe again. None of your data is deleted.' },
  { q: 'Is Community missing features compared with Cloud?',
    a: 'No, it is the same core software. The difference is that you manage the server, supply your own AI provider keys and buy any extra modules you want.' },
  { q: 'Can I use my own AI keys?',
    a: 'Yes, on Community: OpenAI, Anthropic, DeepSeek, Gemini, Grok, Groq and OpenRouter are all supported. Cloud runs on our own managed AI infrastructure, so there is nothing for you to configure and a month costs a figure you can predict.' },
  { q: 'Can I move a licence to another server?',
    a: 'Yes. A licence is assigned to an installation rather than to you personally, so you can move one between servers a limited number of times, and we will help with any transfers beyond that.' },
]

// The Model Context Protocol's own mark, drawn so it can never fail to load.
function McpMark() {
  return (
    <svg viewBox="0 0 24 24" width="1em" height="1em" fill="currentColor"
         fillRule="evenodd" aria-hidden="true" focusable="false">
      <path d="M15.688 2.343a2.588 2.588 0 00-3.61 0l-9.626 9.44a.863.863 0 01-1.203 0 .823.823 0 010-1.18l9.626-9.44a4.313 4.313 0 016.016 0 4.116 4.116 0 011.204 3.54 4.3 4.3 0 013.609 1.18l.05.05a4.115 4.115 0 010 5.9l-8.706 8.537a.274.274 0 000 .393l1.788 1.754a.823.823 0 010 1.18.863.863 0 01-1.203 0l-1.788-1.753a1.92 1.92 0 010-2.754l8.706-8.538a2.47 2.47 0 000-3.54l-.05-.049a2.588 2.588 0 00-3.607-.003l-7.172 7.034-.002.002-.098.097a.863.863 0 01-1.204 0 .823.823 0 010-1.18l7.273-7.133a2.47 2.47 0 00-.003-3.537z" />
      <path d="M14.485 4.703a.823.823 0 000-1.18.863.863 0 00-1.204 0l-7.119 6.982a4.115 4.115 0 000 5.9 4.314 4.314 0 006.016 0l7.12-6.982a.823.823 0 000-1.18.863.863 0 00-1.204 0l-7.119 6.982a2.588 2.588 0 01-3.61 0 2.47 2.47 0 010-3.54l7.12-6.982z" />
    </svg>
  )
}

// The agent builder, as a small diagram. SVG so that it scales down with the card and
// the lines stay joined to the nodes at every width. The labels are the builder's own.
function FlowDiagram() {
  const left = [{ y: 18, t: 'News', c: '#12a8ff' }, { y: 74, t: 'Calendar', c: '#f59e0b' },
                { y: 130, t: 'Fed Watch', c: '#8b3dff' }, { y: 186, t: 'Market Data', c: '#10c98f' }]
  const W = 104
  const H = 40
  const Node = ({ x, y, w = W, t, c, strong }) => (
    <g>
      <rect className={strong ? 'hp-fl-node is-strong' : 'hp-fl-node'} x={x} y={y} width={w} height={H} rx="12" />
      {!strong && <circle cx={x + 16} cy={y + H / 2} r="5" fill={c} />}
      <text x={strong ? x + w / 2 : x + 28} y={y + H / 2 + 4.5} textAnchor={strong ? 'middle' : 'start'}
            className={strong ? 'hp-fl-text is-strong' : 'hp-fl-text'}>{t}</text>
    </g>
  )
  const curve = (x1, y1, x2, y2) => `M${x1} ${y1} C${(x1 + x2) / 2} ${y1},${(x1 + x2) / 2} ${y2},${x2} ${y2}`
  return (
    <svg className="hp-flow" viewBox="0 0 440 244" role="img"
         aria-label="An analysis agent: a trigger feeds news, calendar, Fed Watch and market data into an assessment, which responds with a verdict.">
      {left.map((n) => (
        <g key={n.t}>
          <path className="hp-fl-edge" d={curve(92, 122, 160, n.y + H / 2)} />
          <path className="hp-fl-edge" d={curve(264, n.y + H / 2, 322, 94)} />
        </g>
      ))}
      <path className="hp-fl-edge" d="M372 114 L372 150" />
      <Node x={10} y={102} w={82} t="Trigger" c="#fff" strong />
      {left.map((n) => <Node key={n.t} x={160} y={n.y} t={n.t} c={n.c} />)}
      <Node x={322} y={74} w={100} t="Assess" c="#fff" strong />
      <Node x={322} y={150} w={100} t="Respond" c="#fff" strong />
    </svg>
  )
}

function Phone({ job }) {
  return (
    <div className="hp-phone">
      <div className="hp-phone-screen">
        <span className="hp-phone-island" />
        <header className="hp-phone-head">
          <EntryBot size={30} color={job.color} busy />
          <div><strong>{job.name}</strong><small>Hexapus</small></div>
        </header>
        {/* Keyed by job, so changing job replays the conversation arriving. */}
        <div className="hp-phone-chat" key={job.key}>
          {job.chat.map(([who, text], i) => (
            <p className={'hp-msg hp-msg--' + who} style={{ animationDelay: `${i * 0.28}s` }} key={i}>{text}</p>
          ))}
          {job.action && (
            <span className="hp-msg-action" style={{ animationDelay: `${job.chat.length * 0.28}s` }}>
              <Check size={13} strokeWidth={3} /> {job.action}
            </span>
          )}
        </div>
        <div className="hp-phone-input">
          <Plus size={15} /><span>Message Hexapus</span><Mic size={15} />
        </div>
      </div>
    </div>
  )
}

function Jobs() {
  const [active, setActive] = useState(0)
  const [auto, setAuto] = useState(true)

  // Walks through the jobs until someone chooses one, then leaves them to read it.
  useEffect(() => {
    if (!auto || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return undefined
    const t = setInterval(() => setActive((i) => (i + 1) % JOBS.length), 5200)
    return () => clearInterval(t)
  }, [auto])

  const job = JOBS[active]
  return (
    <section className="hp-sec" id="analysts">
      <div className="hp-wrap hp-jobs">
        <div>
          <h2 className="hp-h2">The analysts on your desk</h2>
          <p className="hp-lead">
            Hexapus is who you talk to. Behind Hexapus sits whatever you set running: an analyst you
            built, a goal it is trading to, a watch on one release. Every finished analyst becomes a tool
            Hexapus can call by name, so you never have to remember where anything lives.
          </p>
          <div className="hp-job-list" role="tablist" aria-label="Example analysts">
            {JOBS.map((j, i) => (
              <button key={j.key} type="button" role="tab" aria-selected={i === active}
                      className={'hp-job' + (i === active ? ' is-on' : '')}
                      onClick={() => { setActive(i); setAuto(false) }}>
                <EntryBot size={22} color={j.color} headOnly />
                {j.name}
              </button>
            ))}
          </div>
          <p className="hp-job-what" key={job.key}>{job.what}</p>
          <p className="hp-fine">
            The same assistant answers on Telegram if you connect a bot, so all of this works from
            your phone with nothing to install.
          </p>
        </div>
        <Phone job={job} />
      </div>
    </section>
  )
}

function Pricing({ plans }) {
  const [annual, setAnnual] = useState(true)
  if (!plans.length) return null
  const some = (n) => (n == null ? 'Unlimited' : String(n))
  return (
    <section className="hp-sec" id="pricing">
      <div className="hp-wrap">
        <h2 className="hp-h2 hp-center">Choose the capacity that suits you</h2>
        <p className="hp-lead hp-center">
          Every plan includes Autopilot and every module. Plans differ by how much you can run at once,
          and developer mode and the API come with Elite.
        </p>
        <div className="hp-toggle" role="group" aria-label="Billing period">
          <button type="button" className={annual ? '' : 'is-on'} onClick={() => setAnnual(false)}>Monthly</button>
          <button type="button" className={annual ? 'is-on' : ''} onClick={() => setAnnual(true)}>Annual, save 20%</button>
        </div>
        <div className="hp-plans">
          {plans.map((p) => {
            const l = p.limits || {}
            const pick = p.key === 'pro'
            const history = l.history_days == null ? 'Unlimited'
              : l.history_days >= 365 ? `${Math.round(l.history_days / 365)} year${l.history_days >= 730 ? 's' : ''}`
              : `${l.history_days} days`
            const rows = [
              ['Trading accounts', some(l.accounts)], ['Autopilot goals', some(l.goals)],
              ['Analysis agents', some(l.agents)],
              ['Live monitors', some(l.monitors)], ['Checks as often as', `every ${l.monitor_min_interval_min} min`],
              ['Scheduled actions', some(l.scheduled)], ['Trade history', history],
            ]
            return (
              <article className={'hp-plan' + (pick ? ' is-pick' : '')} key={p.key}>
                <h3>{p.name}{pick && <span>Most chosen</span>}</h3>
                <p className="hp-plan-price">
                  <strong>${annual ? p.price_annual_usd : p.price_usd}</strong><small>/mo</small>
                </p>
                <p className="hp-plan-credits">{p.credits.toLocaleString()} AI credits a month</p>
                <p className="hp-plan-blurb">{p.blurb}</p>
                <Link className={'btn ' + (pick ? 'btn--primary' : 'btn--ghost')} to="/signup">Sign up</Link>
                <ul>
                  {rows.map(([label, value]) => (
                    <li key={label}><span>{label}</span><strong>{value}</strong></li>
                  ))}
                  <li className={p.developer ? '' : 'is-off'}>
                    <span>Developer mode and API</span>
                    {p.developer ? <Check size={14} strokeWidth={3} /> : <Minus size={14} />}
                  </li>
                </ul>
              </article>
            )
          })}
        </div>
        <p className="hp-fine hp-center hp-narrow">
          Credits cover the AI-powered work: a conversation, a market analysis, a voice reply. You do
          not spend them reading prices, watching your positions or placing a trade you have already
          decided to make. There is no free plan on Cloud, and if you stop subscribing your account
          switches to read-only with nothing deleted.
        </p>
      </div>
    </section>
  )
}

export default function Home() {
  const [cfg, setCfg] = useState(null)
  const [store, setStore] = useState(null)
  const [open, setOpen] = useState(0)

  useEffect(() => {
    api.appConfig().then(setCfg).catch(() => {})
    storeCatalogue().then(setStore)
  }, [])

  const name = cfg?.app_name || 'EntryStation'
  const plans = cfg?.plans || []
  const conns = cfg?.connections || []
  // `exness` is the old browser-based connector. Beside "Exness MT5 Gateway, Free" it
  // only raises a question, so it stays out of the shop window while it is being retired.
  const mods = (store?.modules || []).filter((m) => m.id !== 'exness')
  const paid = mods.filter((m) => m.price_usd > 0)
  const free = mods.filter((m) => m.price_usd === 0)
  // Only while it is on sale: over a single paid module it has no price.
  const everything = (store?.bundles || []).find((b) => b.all_access && b.price_usd)

  // Arriving from another page at /#pricing. The browser cannot do this itself: the page
  // is drawn after it loads and scrolls inside its own container. Pricing appears when the
  // plans arrive, so it tries again then.
  const { hash } = useLocation()
  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView()
  }, [hash, plans.length, mods.length])

  return (
    <div className="home hp">
      <SiteHeader name={name} />

      <section className="hp-hero">
        <div className="hp-wrap">
          <a className="hp-news" href="#autopilot">
            <strong>Autopilot on every plan</strong> Give it a goal
            <span><ArrowUpRight size={13} strokeWidth={2.4} /></span>
          </a>
          <h1 className="hp-h1">Trade with <EntryBot track label="Hexapus, the EntryStation bot" /> Hexapus</h1>
          <p className="hp-sub">
            Your AI trading assistant. Hexapus reads the news, the calendar, the Fed and the chart, then
            trades on your own broker account, either when you press the button or inside limits you set.
          </p>
          <div className="hp-cta">
            <Link className="btn btn--primary" to="/signup">Sign up</Link>
            {/* Straight to the instructions: somebody who presses this has decided. */}
            <Link className="btn btn--ghost" to="/install">Run it on your own server</Link>
          </div>
        </div>
        <div className="hp-wrap hp-wrap--wide">
          <div className="hp-stage"><AppScene /></div>
          <p className="hp-caption">
            Drawn from the app. The headline, post, releases and candles are real market data. The
            account and the trade are examples, and nothing here is a trading result.
          </p>
        </div>
      </section>

      <section className="hp-wrap hp-mate-wrap">
        <div className="hp-mate">
          <EntryBot track className="hp-mate-bot" />
          <div className="hp-mate-text">
            <h2 className="hp-h2">Ask when you need it.<br />Let it watch the rest.</h2>
            <p>
              Whether you ask a question in chat or schedule an analyst to run at 03:00, you are using
              the same intelligence and the same underlying tools. The analyst you built by talking is
              the same one that runs while you sleep.
            </p>
          </div>
        </div>
      </section>

      <section className="hp-sec" id="how">
        <div className="hp-wrap">
          <h2 className="hp-h2 hp-center">From a read to a placed order</h2>
          <p className="hp-lead hp-center">
            Economic news, rate expectations, positioning and price all move the market, and keeping
            up with them takes time you would rather spend trading. So hand it over, and stay in
            charge of the decisions that matter.
          </p>

          <div className="hp-bento">
            <article className="hp-cell" style={{ '--c': '#8b3dff' }} id="autopilot">
              <h3>Give it a goal and it sits at the desk</h3>
              <p>
                Set a target, a time limit and the most you can lose. It reads the market, plans, takes
                trades, watches levels between looks and learns from what it closes. Every decision is
                written down, including the ones it talked itself out of.
              </p>
              <div className="hp-vig">
                <ul className="hp-desk">
                  {DESK.map((d) => (
                    <li key={d.tag}>
                      <span className={'hp-tag hp-tag--' + d.tone}>{d.tag}</span>
                      <span>{d.text}</span>
                    </li>
                  ))}
                </ul>
              </div>
            </article>

            <article className="hp-cell" style={{ '--c': '#12a8ff' }}>
              <h3>Build the analyst you would hire</h3>
              <p>
                Choose what it should examine and in what order, on a canvas or just by describing it.
                You can see exactly how it reached a conclusion, run it on a schedule, and export it as
                JSON so a good analyst travels.
              </p>
              <div className="hp-vig hp-vig--flow"><FlowDiagram /></div>
            </article>

            <article className="hp-cell" style={{ '--c': '#10c98f' }}>
              <h3>It reads what actually moves the market</h3>
              <p>
                A chart only tells you part of the story. {SOURCES.length} sources are gathered for you
                in the background and ready the moment you ask, so you stop refreshing five sites.
              </p>
              <div className="hp-sources">
                {SOURCES.map(({ Icon, tone, name: n }) => (
                  <span className="hp-source" key={n} style={{ '--t': `var(--tone-${tone})` }}>
                    <Icon size={16} strokeWidth={1.9} /> {n}
                  </span>
                ))}
              </div>
            </article>

            <article className="hp-cell" style={{ '--c': '#ff2fa8' }}>
              <h3>It says no when it should</h3>
              <p>
                Your limits are enforced in code before any order goes out, not by asking the model to
                behave. Whatever places the order, a chat message, a schedule, a goal or the API, passes
                through the same checks.
              </p>
              <div className="hp-vig">
                <div className="hp-refusal">
                  <span className="hp-tag hp-tag--no">refused</span>
                  <p>Sell 0.02 XAUUSD with a stop at 4119 risks 111.19, and this goal can only put
                     103.36 more at risk.</p>
                </div>
                <div className="hp-limits">
                  <span>1% per trade</span><span>3 positions at once</span><span>No weekend holds</span>
                </div>
              </div>
            </article>
          </div>
        </div>
      </section>

      <Jobs />

      <section className="hp-sec">
        <div className="hp-wrap">
          <h2 className="hp-h2 hp-center">Automation should never mean giving up control</h2>
          <p className="hp-lead hp-center">
            Whether an order comes from a chat message, a trade card, a scheduled analyst or an API
            request, the same safeguards apply, because they sit underneath all four.
          </p>
          <div className="hp-safe">
            {SAFETY.map(({ Icon, title, body }) => (
              <div key={title}>
                <Icon size={20} strokeWidth={1.8} />
                <h3>{title}</h3>
                <p>{body}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="hp-sec" id="connect">
        <div className="hp-wrap hp-dev">
          <div className="hp-dev-text">
            <span className="hp-mcp"><McpMark /></span>
            <h2 className="hp-h2">Connect it to the AI tools you already use</h2>
            <p className="hp-lead">
              {name} includes an MCP server, so Claude Desktop, Claude Code, Cursor or anything else that
              speaks the protocol can reach your accounts, prices, positions and analysts. These are the
              same tools Hexapus uses, not a reduced copy, and read-only mode gives AI access without
              trading permissions.
            </p>
            <p className="hp-lead">
              Prefer your own code? Every capability is an authenticated API, including the Truth Social
              feed filtered down to the posts that matter.
            </p>
            <code className="hp-api">
              <b>GET</b> /api/truth/posts?user=trump&amp;impact=high&amp;hours=24
            </code>
          </div>
          <pre className="hp-code">{`{
  "mcpServers": {
    "entrystation": {
      "command": "npx",
      "args": [
        "-y", "mcp-remote",
        "https://your-instance.com/api/v1/mcp",
        "--header",
        "Authorization: Bearer ak_live_..."
      ]
    }
  }
}`}</pre>
        </div>
        {conns.length > 0 && (
          <div className="hp-wrap">
            <p className="hp-logos-label">Works with the brokers, AI providers and services you already rely on</p>
            <div className="hp-logos">
              {conns.map((c) => (
                <span className={'hp-logo hp-logo--' + (c.tone || 'slate')} key={c.kind} title={c.name}>
                  {c.logo ? <img src={c.logo} alt={c.name} loading="lazy" /> : <b>{c.mark || c.name.slice(0, 1)}</b>}
                </span>
              ))}
            </div>
          </div>
        )}
      </section>

      <Pricing plans={plans} />

      <section className="hp-sec" id="editions">
        <div className="hp-wrap">
          <h2 className="hp-h2 hp-center">Hosted by us, or run by you</h2>
          <p className="hp-lead hp-center">
            It is the same core software either way. What differs is who runs the server and who pays
            for the intelligence.
          </p>
          <div className="hp-doors">
            <article className="hp-door">
              <header><Cloud size={20} strokeWidth={1.8} /><h3>Cloud</h3><span>Hosted by us</span></header>
              <ul>
                <li><Check size={15} strokeWidth={3} /><span>We manage the servers, the updates and the availability</span></li>
                <li><Check size={15} strokeWidth={3} /><span>The AI is included, so there is nothing to configure and one predictable bill</span></li>
                <li><Check size={15} strokeWidth={3} /><span>Every module is included in your subscription</span></li>
              </ul>
              <p>
                Cloud is open to clients who opened their Exness account through our partnership. That
                relationship funds the hosted platform. We are not a broker: we never hold client funds
                and never trade against you.
              </p>
              <Link className="btn btn--primary btn--sm" to="/signup">Sign up <ArrowRight size={14} /></Link>
            </article>
            <article className="hp-door">
              <header><Server size={20} strokeWidth={1.8} /><h3>Community</h3><span>Free, your own server</span></header>
              <ul>
                <li><Check size={15} strokeWidth={3} /><span>The core application, free, single user and source-available</span></li>
                <li><Check size={15} strokeWidth={3} /><span>Connect your own AI provider and keys</span></li>
                <li><Check size={15} strokeWidth={3} /><span>Autopilot included, with no limit on goals</span></li>
                <li><Check size={15} strokeWidth={3} /><span>Free modules install themselves; buy only the extra ones you want</span></li>
              </ul>
              <p>
                You manage the server, the AI costs, the keys and the updates. That is the real price of
                Community, and if you want full control of your environment it is the better one to pay.
              </p>
              <Link className="btn btn--ghost btn--sm" to="/install">Installation guide <ArrowRight size={14} /></Link>
            </article>
          </div>

          {mods.length > 0 && (
            <div className="hp-store">
              <h3>The module store, for Community</h3>
              <p className="hp-fine">
                Each module adds one capability: install it when you want it, remove it whenever you
                like. Anything already installed keeps working if a licence lapses.
                {everything && (everything.renews_usd && everything.renews_usd !== everything.price_usd
                  ? <> <strong>{everything.name} costs ${everything.price_usd} for the first year,
                      then ${everything.renews_usd} a year.</strong></>
                  : <> <strong>{everything.name} costs ${everything.price_usd} a year.</strong></>)}
              </p>
              <div className="hp-mods">
                {[...paid, ...free].map((m) => {
                  const I = moduleIcon(m.icon, Box)
                  return (
                    <span className="hp-mod" key={m.id}>
                      <I size={15} strokeWidth={1.9} style={{ color: `var(--tone-${m.tone || 'slate'})` }} />
                      <strong>{m.name}</strong>
                      <small>{m.price_usd ? `$${m.price_usd}/yr` : 'Free'}</small>
                    </span>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      </section>

      <section className="hp-sec">
        <div className="hp-wrap hp-faq">
          <h2 className="hp-h2">The things people ask before they start</h2>
          <div>
            {FAQ.map((f, i) => (
              <div className={'hp-q' + (open === i ? ' is-open' : '')} key={f.q}>
                <button type="button" aria-expanded={open === i} onClick={() => setOpen(open === i ? -1 : i)}>
                  {f.q}<Plus size={16} />
                </button>
                {open === i && <p>{f.a}</p>}
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="hp-final">
        <div className="hp-wrap">
          <h2 className="hp-h1 hp-h1--sm">Your trading setup could do a lot more</h2>
          <div className="hp-cta">
            <Link className="btn btn--primary" to="/signup">Sign up</Link>
            <Link className="btn btn--ghost" to="/install">Explore Community</Link>
          </div>
        </div>
        <EntryBot track className="hp-final-bot" />
      </section>

      <SiteFooter name={name} />
    </div>
  )
}
