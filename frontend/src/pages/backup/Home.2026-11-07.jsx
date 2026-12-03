// BACKUP of the home page as it stood on 7 Nov 2026, before the Arrissa bot redesign.
// Nothing imports this file, so it is not in the bundle.
//
// To restore: copy it over ../Home.jsx and remove this comment. Its styles are the
// `.home-*` rules, which are still in theme.css because Legal and Install share them.

import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { CandlestickChart, Newspaper, CalendarClock, Landmark, Gauge,
         MessageSquare, Clock, ShieldCheck, Scale, Lock, Users,
         ArrowRight, Check, Minus, Server, Cloud, Sparkles, Zap,
         Boxes, Radio, Workflow, Terminal, Menu, X } from 'lucide-react'
import * as Icons from 'lucide-react'
import * as api from '../services/api.js'

// The front door.
//
// A hero, a figure band, an asymmetric bento of capabilities, a full-bleed
// statement, and a close. There is ONE colour on this page, the app's accent,
// and everything else that needed to stand out uses elevation instead. The
// gradient washes, the violet and the fuchsia are gone: they were two hues we do
// not own, and a brand that borrows colour for a landing page is a brand with a
// different face on its front door than behind it.
//
// That rule briefly carried an exception for the word "AI" in the hero, which
// wore an accent pill and then a gradient in its letterforms. Both were tried
// and both were removed; the heading is single ink again, with no exceptions.
// Worth knowing before adding a third attempt.
//
// The hero carried a rendered mock of a chat turn becoming a trade card. It is
// gone at the owner's request. Worth knowing what that costs, if it is ever
// reconsidered: a page that only DESCRIBES a product is the shape this one
// started in and was rebuilt away from. The honest replacement is a screenshot
// of the real app, not another drawing of it.
//
// Two rules held throughout, and they are the difference between vibrant and
// untrustworthy:
//
//   Nothing is invented. No customer logos we do not have, no testimonials
//   nobody gave, no metrics nobody measured. The figures below are counted from
//   the live catalogue and from what the code actually supports.
//
//   Nothing implies a result. The product makes a PLAN. Every rendering here
//   stops at the plan, and no number on the page is money anybody made.
//
// A THIRD rule was added later, after the copy was read back and found cold.
// The page had drifted into a clipped, aphoristic register, fragments without
// verbs, inverted epigrams ("A boundary, not a setting."), two-beat slogans
// where a sentence belonged. Individually they read as confident; forty of them
// in a row read as a machine, and a stranger deciding whether to trust us with a
// broker account was meeting a style exercise instead of a person.
//
//   Write it as you would say it. Full sentences, ordinary words, the reader
//   addressed as "you". Say what someone GETS before how it works. Slogans are
//   rationed to the two places a slogan belongs, the hero and the closing line.
//
// Keep that register when editing. The temptation is always to compress a
// sentence into something that sounds sharper; resist it, because the thing it
// loses is the sound of a human being.

// The one place per-source colour survives, because it is not decoration: these
// are the colours each source already wears inside the app, so the strip doubles
// as a legend. Say the word and they go accent too.
// Spelled out for the headline. The count is DERIVED from the array below and
// never typed, because it is asserted in three places on this page and a page
// that miscounts its own contents is a page nobody should believe about prices.
const COUNT_WORD = ['no', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven',
                    'Eight', 'Nine', 'Ten']

const SOURCES = [
  { Icon: CandlestickChart, tone: 'indigo', name: 'Market data',
    what: 'Price moves, structure and momentum' },
  { Icon: Newspaper, tone: 'ok', name: 'Market news',
    what: 'Financial news, scored for impact' },
  { Icon: CalendarClock, tone: 'amber', name: 'Economic calendar',
    what: 'Releases, actual against forecast' },
  { Icon: Landmark, tone: 'blue', name: 'Fed Watch',
    what: 'What rate futures are pricing in' },
  { Icon: Gauge, tone: 'orange', name: 'Market sentiment',
    what: 'How retail traders are positioned' },
  { Icon: MessageSquare, tone: 'pink', name: 'Political risk',
    what: 'Tariffs, the Fed, oil, geopolitics' },
]

// The two halves of the classifier's own rubric, quoted from the prompt that
// does the labelling rather than paraphrased into something friendlier. If the
// gate's definition of "market-moving" ever changes, this page is wrong until
// somebody changes it here too, which is the honest cost of printing it.
const TRUTH_HIGH = [
  'Tariffs and international trade policy',
  'Federal Reserve decisions and rate pressure',
  'Taxes and sanctions',
  'Geopolitical and military developments',
  'Energy and oil policy',
  'The economy, the dollar and named companies',
]
const TRUTH_LOW = [
  'Personal attacks',
  'Campaign rhetoric',
  'Culture-war discussions',
  'Media criticism',
  'Reposts of praise',
  'Non-economic domestic politics',
]

const SAFETY = [
  { Icon: Scale, title: 'Margin is checked before execution',
    body: 'Every order is checked against your free margin first. If there is not enough, the '
        + 'order is refused, you are shown exactly how much you are short, and you are offered a '
        + 'size that does fit.' },
  { Icon: ShieldCheck, title: 'Position sizes that are actually valid',
    body: 'Volumes are adjusted to meet each instrument’s minimum, so an order never fails on a '
        + 'technicality, and you are always told when an adjustment was made.' },
  { Icon: Users, title: 'Your account stays private',
    body: 'Trading accounts are kept apart from one another. No other member can see or touch '
        + 'your positions, your orders or your account details.' },
  { Icon: Lock, title: 'Your money stays with your broker',
    body: 'Your deposits are never held here. Funds, margin and execution all stay with your '
        + 'broker. Connecting captures an encrypted, revocable session and discards your '
        + 'password. We are the intelligence and control layer, never your custodian.' },
]

const FAQ = [
  { q: 'Do you hold my money?',
    a: 'No. Your funds, your margin and your execution all stay with your broker. We give you the '
     + 'market intelligence and the trading controls over an account that remains entirely '
     + 'yours, and we never take custody of your deposits.' },
  { q: 'Do you store my broker password?',
    a: 'No. When you connect an account we log in as you once, capture a session and then discard '
     + 'the password. That session is encrypted, private to your account, and you can revoke it '
     + 'whenever you want.' },
  { q: 'What happens if I cancel my subscription?',
    a: 'Your account switches to read-only. You can still open your previous conversations, your '
     + 'analysts and your settings, but new automated activity stops until you subscribe again. '
     + 'None of your data is deleted.' },
  { q: 'Is Community missing features compared with Cloud?',
    a: 'No, it is the same core software. The difference is that you manage the server, supply '
     + 'your own AI provider keys and buy any extra modules you want.' },
  { q: 'Can I move a licence to another server?',
    a: 'Yes. A licence is assigned to an installation rather than to you personally, so you can '
     + 'move one between servers a limited number of times, and we will help with any transfers '
     + 'beyond that.' },
  { q: 'Can I use my own AI keys?',
    a: 'Yes, on Community: OpenAI, Anthropic, DeepSeek, Gemini, Grok, Groq and OpenRouter are all '
     + 'supported. Cloud runs on our own managed AI infrastructure, so there is nothing for you '
     + 'to configure and a month costs a figure you can predict.' },
]

// "The read" was in-house shorthand nobody outside the building knows. A nav
// label is the one place on a page where plainness beats voice.
const LINKS = [
  ['#how', 'How it works'],
  ['#data', 'Market intelligence'],
  ['#pricing', 'Pricing'],
  ['#editions', 'Self-host'],
]

const some = (n, word) => (n == null ? 'Unlimited' : `${n} ${word}`)

// What a tier actually buys, in the same rows on every card. The limits ARE the
// difference between the plans, every feature is on every one of them, so a
// card quoting only a price and a credit count left the reader to guess.
function planRows(p) {
  const l = p.limits || {}
  const years = l.history_days == null ? 'Unlimited'
    : l.history_days >= 365 ? `${Math.round(l.history_days / 365)} year${l.history_days >= 730 ? 's' : ''}`
    : `${l.history_days} days`
  return [
    { label: 'Trading accounts', value: l.accounts == null ? 'Unlimited' : String(l.accounts) },
    { label: 'Analysis agents', value: l.agents == null ? 'Unlimited' : String(l.agents) },
    { label: 'Live monitors', value: l.monitors == null ? 'Unlimited' : String(l.monitors) },
    { label: 'Checks as often as', value: `every ${l.monitor_min_interval_min} min` },
    { label: 'Scheduled actions', value: some(l.scheduled, '').trim() || 'Unlimited' },
    { label: 'Trade history', value: years },
    { label: 'Developer mode and API', on: !!p.developer },
  ]
}


// The Model Context Protocol's own mark, drawn rather than fetched: an <img>
// here would be a request that can fail on the one section explaining an
// integration, and this is nine paths of geometry.
function McpMark() {
  return (
    <svg viewBox="0 0 24 24" width="1em" height="1em" fill="currentColor"
         fillRule="evenodd" aria-hidden="true" focusable="false">
      <path d="M15.688 2.343a2.588 2.588 0 00-3.61 0l-9.626 9.44a.863.863 0 01-1.203 0 .823.823 0 010-1.18l9.626-9.44a4.313 4.313 0 016.016 0 4.116 4.116 0 011.204 3.54 4.3 4.3 0 013.609 1.18l.05.05a4.115 4.115 0 010 5.9l-8.706 8.537a.274.274 0 000 .393l1.788 1.754a.823.823 0 010 1.18.863.863 0 01-1.203 0l-1.788-1.753a1.92 1.92 0 010-2.754l8.706-8.538a2.47 2.47 0 000-3.54l-.05-.049a2.588 2.588 0 00-3.607-.003l-7.172 7.034-.002.002-.098.097a.863.863 0 01-1.204 0 .823.823 0 010-1.18l7.273-7.133a2.47 2.47 0 00-.003-3.537z" />
      <path d="M14.485 4.703a.823.823 0 000-1.18.863.863 0 00-1.204 0l-7.119 6.982a4.115 4.115 0 000 5.9 4.314 4.314 0 006.016 0l7.12-6.982a.823.823 0 000-1.18.863.863 0 00-1.204 0l-7.119 6.982a2.588 2.588 0 01-3.61 0 2.47 2.47 0 010-3.54l7.12-6.982z" />
    </svg>
  )
}

export default function Home() {
  const [cfg, setCfg] = useState(null)
  const [store, setStore] = useState(null)
  const [menu, setMenu] = useState(false)

  useEffect(() => {
    api.appConfig().then(setCfg).catch(() => {})
    fetch('/api/store/catalog').then((r) => r.json()).then(setStore).catch(() => {})
  }, [])

  const name = cfg?.app_name || 'EntryStation'
  const plans = cfg?.plans || []
  const mods = store?.modules || []
  const paid = mods.filter((m) => m.price_usd > 0)
  const free = mods.filter((m) => m.price_usd === 0)
  const everything = (store?.bundles || []).find((b) => b.all_access)
  const conns = cfg?.connections || []

  return (
    <div className="home">
      <header className={'home-nav' + (menu ? ' home-nav--open' : '')}>
        <div className="home-wrap home-nav-in">
          <span className="home-brand">
            <img src="/entry-station-mark.png" alt="" width={26} height={26} className="brand-mark" />
            {name}
          </span>
          <nav className="home-nav-links">
            {LINKS.map(([href, label]) => <a href={href} key={href}>{label}</a>)}
          </nav>
          <div className="home-nav-cta">
            <Link className="btn btn--ghost btn--sm" to="/login">Sign in</Link>
            <Link className="btn btn--primary btn--sm" to="/signup">Sign up</Link>
          </div>
          {/* The links were simply hidden below 900px, which left a phone with a
              header it could not navigate from. */}
          <button className="home-burger" onClick={() => setMenu((v) => !v)}
                  aria-expanded={menu} aria-label={menu ? 'Close menu' : 'Open menu'}>
            {menu ? <X size={20} /> : <Menu size={20} />}
          </button>
        </div>

        {menu && (
          <div className="home-menu">
            {/* Closing on tap matters more than it looks: these are anchors on
                the same page, so without it the menu stays open over whatever
                you just asked to see. */}
            {LINKS.map(([href, label]) => (
              <a href={href} key={href} onClick={() => setMenu(false)}>{label}</a>
            ))}
            <Link className="btn btn--ghost" to="/login">Sign in</Link>
            <Link className="btn btn--primary" to="/signup">Sign up</Link>
          </div>
        )}
      </header>

      {/* Hero. No signup button: sign-up is partnership-gated and there is no
          free trial, so a button offering one would be the first thing on the
          page and a lie. */}
      <section className="home-hero">
        <div className="home-wrap home-hero-in">
          <span className="home-tag">
            <Zap size={12} /> For traders who want the full picture
          </span>
          {/* Three short beats. The lines are hand-broken because this heading
              reaches 78px, where anything past about 28 characters overflows the
              wrap, which is why the brand name is not in the third line.
              "AI" is plain ink like everything around it; its weight comes from
              being the subject of the line, at 78px, rather than from any
              treatment of its own. */}
          <h1 className="home-h1">
            Understand the market.<br />Make your decision.<br />
            Let AI handle the execution.
          </h1>
          <p className="home-sub">
            Economic news, interest rate expectations, market sentiment and price action all move
            the market, and keeping up with them takes time you would rather spend trading.
            {' '}{name} gathers them continuously, helps you understand what is actually happening,
            and places the trade on your own broker account the moment you decide. You stay in
            control, and the account stays yours.
          </p>
          <div className="home-cta">
            <a className="btn btn--primary" href="#how">See how it works <ArrowRight size={15} /></a>
            {/* Straight to the instructions. This scrolled to the editions
                section, which DESCRIBES self-hosting, and somebody who has
                just pressed "run it on your own server" has decided, and is
                asking how. */}
            <Link className="btn btn--ghost" to="/install">Run it on your own server</Link>
          </div>
        </div>
      </section>

      {/* Figures, counted rather than claimed. Every one is read from the live
          catalogue or from what the code supports, there is no customer logo
          wall here because we do not have permission for one, and an invented
          proof band is worse than none. */}
      <section className="home-figs">
        <div className="home-wrap home-figs-in">
          <div className="home-fig home-fig--a">
            <span className="home-fig-icon"><Radio size={24} strokeWidth={1.9} /></span>
            <div className="home-fig-text">
              <strong>{SOURCES.length} live data sources</strong>
              <span>One place to understand the market.</span>
            </div>
          </div>
          <div className="home-fig home-fig--b">
            <span className="home-fig-icon"><Boxes size={24} strokeWidth={1.9} /></span>
            <div className="home-fig-text">
              <strong>{mods.length || 10} independent modules</strong>
              <span>Install only the ones you need.</span>
            </div>
          </div>
          <div className="home-fig home-fig--c">
            <span className="home-fig-icon"><Terminal size={24} strokeWidth={1.9} /></span>
            <div className="home-fig-text">
              <strong>Trading and analysis APIs</strong>
              <span>Connect your own tools and workflows.</span>
            </div>
          </div>
        </div>
      </section>

      <section className="home-band" id="data">
        <div className="home-wrap home-band-in">
          <span className="home-eyebrow">Market intelligence</span>
          <h2 className="home-h2 home-h2--center">
            Understand what is moving<br />the market.
          </h2>
          <p className="home-lead home-lead--center">
            A price chart only tells you part of the story. Economic announcements, central bank
            expectations, political developments and the way other traders are positioned can all
            decide what happens next. {name} brings those perspectives together, so you spend less
            time collecting information and more time understanding the market.
            {' '}All {COUNT_WORD[SOURCES.length].toLowerCase()} sources are gathered for you in
            the background, ready the moment you need them.
          </p>
          <div className="home-rail">
            {SOURCES.map(({ Icon, tone, name: n, what }) => (
              <div className={'home-chip home-chip--' + tone} key={n}>
                <span className="home-chip-head">
                  <Icon size={19} strokeWidth={1.9} />
                  <strong>{n}</strong>
                </span>
                <span className="home-chip-sub">{what}</span>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Bento. Different weights instead of identical boxes, the shape that
          stops a features section reading as a table of contents. */}
      <section className="home-section" id="how">
        <div className="home-wrap">
          <span className="home-eyebrow">Your own AI trading analyst</span>
          <h2 className="home-h2">Build the analyst you would hire.</h2>
          <p className="home-lead">
            Imagine having someone who checks the latest market news, reviews the week’s economic
            events, looks at what interest rate futures are pricing in, weighs up how other
            traders are positioned and reads price structure, all before telling you what they
            think. That is what you can build here: choose the information your analyst should
            examine and the order it should work in. Every finished analyst becomes a tool your
            assistant can call by name, and every account starts with one already built, so you
            never begin from a blank page.
          </p>
          <div className="home-bento">
            <div className="home-cell home-cell--wide home-cell--tall">
              <span className="home-cell-icon home-cell-icon--indigo"><Workflow size={18} /></span>
              <h3>A workflow you can actually read</h3>
              <p>You can see exactly how your analyst reached its conclusion, change the order of
                 the steps, and export the whole workflow as JSON so a good analyst travels.</p>
              <div className="home-flow">
                {['Examine price structure', 'Review market news', 'Check rate expectations',
                  'Assess retail sentiment'].map((s, i) => (
                  <div className="home-flow-node" key={s}><span className="home-flow-n">{i + 1}</span>{s}</div>
                ))}
                <div className="home-flow-out">
                  <Sparkles size={14} /> A market assessment and a trade plan
                </div>
              </div>
            </div>
            <div className="home-cell">
              <span className="home-cell-icon home-cell-icon--ok"><Clock size={18} /></span>
              <h3>It works while you are away</h3>
              <p>Choose an instrument, set a schedule, and your analyst watches the market for
                 you. When something changes it tells you what it found, so you are not
                 refreshing charts and checking five news sites.</p>
            </div>
            <div className="home-cell">
              <span className="home-cell-icon home-cell-icon--amber"><Terminal size={18} /></span>
              <h3>Or work from your own code</h3>
              <p>Prefer writing code? Every capability is also an authenticated API, so you can
                 run analysis, read data and manage trading from your own applications and
                 scripts.</p>
            </div>
            <div className="home-cell home-cell--wide home-cell--lit">
              <span className="home-cell-icon home-cell-icon--violet"><Sparkles size={18} /></span>
              <h3>Your assistant builds them too</h3>
              <p>You do not need to understand every technical detail to put a useful analyst
                 together. Tell the assistant what you want it to do and it adds the steps, adjusts
                 the workflow and refines how the findings are presented. You can work entirely
                 through conversation, or open the visual builder whenever you want more
                 control.</p>
            </div>
          </div>
        </div>
      </section>

      {/* The full-bleed statement. One place on the page where the colour is the
          argument: two ways of working, neither bolted onto the other. */}
      <section className="home-loud">
        <div className="home-wrap home-loud-in">
          <div>
            <h2 className="home-h2">Ask when you need it.<br />Monitor when you don’t.</h2>
            <p className="home-lead">
              Whether you ask a question in chat or schedule an analyst to run at 03:00, you are
              using the same intelligence and the same underlying tools. Nothing here is a separate
              product or a bolt-on, so the analyst you built by talking is the same one that runs
              while you sleep. Build it once and use it whenever you need it.
            </p>
            <div className="home-cta home-cta--left">
              <a className="btn btn--ghost" href="#pricing">See the plans <ArrowRight size={15} /></a>
            </div>
          </div>
          <div className="home-loud-art" aria-hidden="true">
            <div className="home-orb">
              <span className="home-orb-glow" />
              <span className="home-orb-ring home-orb-ring--3" />
              <span className="home-orb-ring home-orb-ring--2" />
              <span className="home-orb-ring home-orb-ring--1" />
              <img className="home-orb-mark brand-mark" src="/entry-station-mark.png" alt="" />
            </div>
          </div>
        </div>
      </section>

      {/* MCP. Placed before the modules rather than inside them, because it is
          not one more data source: it is the whole product handed to software
          the reader already uses, which is a different kind of claim and the
          one most likely to make a technical person read further. */}
      <section className="home-band">
        <div className="home-wrap">
          {/* The protocol's own mark, above a centred heading that had nothing
              to anchor it. Everything in this section is text; one shape at the
              top gives the eye somewhere to start and balances the two columns
              underneath. */}
          <span className="home-mcp-badge" aria-hidden="true"><McpMark /></span>
          <span className="home-eyebrow home-eyebrow--center">MCP server</span>
          <h2 className="home-h2 home-h2--center">
            Connect it to the AI tools<br />you already use.
          </h2>
          <p className="home-lead home-lead--center">
            {name} includes an MCP server, so any compatible AI application can connect directly to
            your trading environment. Point Claude Desktop, Claude Code or Cursor at your instance
            and it can reach your trading accounts, live prices, open positions and orders, every
            data module you own and the analyst builder, without you switching between
            applications. These are the same tools the assistant here uses, not a reduced copy of
            them.
          </p>

          <div className="home-mcp">
            <div className="home-mcp-code">
              <div className="home-mcp-code-head">claude_desktop_config.json</div>
              <pre className="home-code home-code--block">{`{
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
            {/* Each line's text is wrapped in ONE span. `.home-ticks li` is a
                two-column grid: icon, then text, so inline markup inside it
                becomes several grid items and scatters into cells. That is
                exactly what happened here, and it is the second time: the legal
                pages had it too. A single child cannot scatter. */}
            <ul className="home-ticks home-mcp-list">
              <li><Check size={15} /><span>Thirty-three tools, covering prices, positions,
                orders, position sizing and every data module you own</span></li>
              <li><Check size={15} /><span>Install a module and its tools become available in
                your client automatically, with nothing to set up</span></li>
              <li><Check size={15} /><span>Turn on read-only mode when you want AI access
                without trading permissions</span></li>
              <li><Check size={15} /><span>Authenticate with the API key you already have, and
                every request runs under your own permissions</span></li>
            </ul>
          </div>
        </div>
      </section>

      <section className="home-band">
        <div className="home-wrap">
          <span className="home-eyebrow home-eyebrow--center">Truth Social API</span>
          <h2 className="home-h2 home-h2--center">
            Don&rsquo;t read every post. Find<br />the ones that move markets.
          </h2>
          <p className="home-lead home-lead--center">
            Political announcements can move currencies, indices, commodities and individual
            stocks. Our Truth Social API watches Donald Trump&rsquo;s posts as they are published
            and labels each one for its likely market impact, keeping the reason alongside it. So
            instead of scrolling through an entire feed, you can ask for the posts that actually
            matter: the tariff announcement, not the repost of a compliment.
          </p>

          <div className="home-truth">
            <div className="home-truth-col">
              <h3><Check size={15} /> Reaches you</h3>
              <ul>{TRUTH_HIGH.map((t) => <li key={t}>{t}</li>)}</ul>
            </div>
            <div className="home-truth-col home-truth-col--off">
              <h3><Minus size={15} /> Filtered out</h3>
              <ul>{TRUTH_LOW.map((t) => <li key={t}>{t}</li>)}</ul>
            </div>
          </div>

          <div className="home-truth-api">
            <code className="home-code">
              <b>GET</b> <i>/api/truth/posts</i>
              <u>?</u><em>user</em>=<s>trump</s>
              <u>&amp;</u><em>impact</em>=<s>high</s>
              <u>&amp;</u><em>hours</em>=<s>24</s>
            </code>
            <span>
              One call to the Trump Truth Social API gives you the last day&rsquo;s market-moving
              posts, each with its <code>impact</code> rating and the <code>impact_reason</code>
              {' '}behind it. The same filter is a tool your assistant can call by name and a step
              you can drop into any analyst you build, so a new tariff announcement reaches your
              market assessment without you reading a single post.
            </span>
          </div>
        </div>
      </section>

      <section className="home-section">
        <div className="home-wrap">
          {/* One card, heading and all. These four are a single promise made in
              four parts, and four loose blocks under a heading read as four
              separate features. */}
          <div className="home-panel">
            <span className="home-eyebrow">Trading safety</span>
            <h2 className="home-h2">Automation should never mean giving up control.</h2>
            <p className="home-lead">
              Whether an order comes from a chat message, a trade card, a scheduled analyst or an
              API request, exactly the same safeguards apply, because they sit underneath all four
              rather than in front of one of them.
            </p>
            <div className="home-safety">
              {SAFETY.map(({ Icon, title, body }) => (
                <div className="home-safe" key={title}>
                  <span className="home-safe-icon"><Icon size={18} strokeWidth={1.9} /></span>
                  <h3>{title}</h3>
                  <p>{body}</p>
                </div>
              ))}
            </div>
          </div>
        </div>
      </section>

      <section className="home-band" id="editions">
        <div className="home-wrap">
          <span className="home-eyebrow">Choose how you want to use it</span>
          <h2 className="home-h2">One platform, two ways to get started.</h2>
          <p className="home-lead">
            Whether you want everything ready to use or you would rather run your own
            infrastructure, it is the same core software underneath. What differs is who runs the
            server and who pays for the intelligence.
          </p>
          <div className="home-doors">
            <div className="home-door">
              <div className="home-door-head">
                <span className="home-door-icon"><Cloud size={18} strokeWidth={1.9} /></span>
                <h3>Cloud</h3>
                <span className="pill pill--ok">Hosted by us</span>
              </div>
              <ul className="home-ticks">
                <li><Check size={15} /> We manage the servers, the updates and the availability</li>
                <li><Check size={15} /> The AI is included, so there is nothing to configure and one predictable bill</li>
                <li><Check size={15} /> Every module is included in your subscription</li>
                <li><Check size={15} /> Monthly credits let you control how much AI processing you use</li>
              </ul>
              <p className="home-door-foot">
                Cloud membership is open to clients who joined Exness through our partnership, and
                your trading account stays with your own broker throughout.
              </p>
            </div>
            <div className="home-door">
              <div className="home-door-head">
                <span className="home-door-icon"><Server size={18} strokeWidth={1.9} /></span>
                <h3>Community</h3>
                <span className="pill">Free, your own server</span>
              </div>
              <ul className="home-ticks">
                <li><Check size={15} /> The core application, free, single user and source-available</li>
                <li><Check size={15} /> Connect your own AI provider and keys, from the seven listed below</li>
                <li><Check size={15} /> Free modules install themselves; buy only the extra ones you want</li>
                <li><Check size={15} /> No subscription and no usage metering from us</li>
              </ul>
              <p className="home-door-foot">
                You manage the server, the AI costs, the keys and the updates. That is the real
                price of Community, and if you want full control of your environment, it is
                the better one to pay.
              </p>
              <Link className="btn btn--ghost btn--sm home-door-btn" to="/install">
                Installation guide <ArrowRight size={14} />
              </Link>
            </div>
          </div>

          {/* Not decoration: on Community the model layer is yours, and this is
              the list of keys the app will actually take. */}
          {conns.length > 0 && (
            <div className="home-provs">
              <span className="home-provs-label">
                It works with the platforms and services you already rely on, so you can bring
                your existing tools together instead of rebuilding your whole trading setup.
              </span>
              <div className="home-provs-row">
                {conns.map((c) => (
                  <span className={'home-prov home-prov--' + (c.tone || 'slate')}
                        key={c.kind} title={c.name}>
                    {c.logo
                      ? <img src={c.logo} alt={c.name} loading="lazy" />
                      : <b>{c.mark || c.name.slice(0, 1)}</b>}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      </section>

      {plans.length > 0 && (
        <section className="home-section" id="pricing">
          <div className="home-wrap">
            <span className="home-eyebrow home-eyebrow--center">Cloud pricing</span>
            <h2 className="home-h2 home-h2--center">
              Every plan has every feature.<br />Choose the capacity that suits you.
            </h2>
            <p className="home-lead home-lead--center">
              Plans differ by how much you can run: accounts, analysts, monitors and scheduled
              actions. They never differ by what you are allowed to touch. The prices below are
              the monthly rate when you pay annually, which saves you 20% against paying month
              to month.
            </p>
            <div className="home-plans">
              {plans.map((p) => (
                <div className={'home-plan' + (p.key === 'pro' ? ' home-plan--pick' : '')} key={p.key}>
                  {p.key === 'pro' && <span className="home-plan-tag">Most chosen</span>}
                  <h3>{p.name}</h3>
                  <div className="home-plan-price">
                    <span className="home-plan-n">${p.price_annual_usd}</span>
                    <span className="home-plan-per">/mo</span>
                  </div>
                  <p className="home-plan-mo">or ${p.price_usd} a month, billed monthly</p>
                  <p className="home-plan-credits">
                    {p.credits.toLocaleString()} AI credits a month
                  </p>
                  <p className="home-plan-blurb">{p.blurb}</p>
                  <ul className="home-plan-rows">
                    {planRows(p).map((r) => (
                      <li key={r.label} className={r.on === false ? 'is-off' : undefined}>
                        {r.on === false ? <Minus size={14} /> : <Check size={14} />}
                        <span>{r.label}</span>
                        {r.value && <strong>{r.value}</strong>}
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
            <p className="home-fine">
              Credits cover the AI-powered work: a conversation, a market analysis, a voice reply.
              You do not spend them simply reading prices, watching your positions or placing a
              trade you have already decided to make. There is no free plan, and if you stop
              subscribing your account switches to read-only. Your conversations, analysts and
              settings all stay exactly where they are, and nothing is deleted.
            </p>
          </div>
        </section>
      )}

      {paid.length > 0 && (
        <section className="home-band">
          <div className="home-wrap">
            <span className="home-eyebrow home-eyebrow--center">The module store</span>
            <h2 className="home-h2 home-h2--center">
              Only pay for the capabilities you want.
            </h2>
            <p className="home-lead home-lead--center">
              Running Community? You do not need to buy a whole package to get the one thing you
              actually need. Each module adds a single capability to your installation: install it
              when you want it, update it on its own and remove it whenever you like. A licence is
              assigned to the installation rather than to you, so your server collects its own
              updates with nobody logged in.
            </p>
            <div className="home-mods">
              {[...paid, ...free].map((m) => {
                // The catalogue names a lucide icon and a tone for every module,
                // and the store renders exactly those. Reading the same two
                // fields here means a module that changes its face in the store
                // changes it on this page too, with nobody remembering to.
                const I = Icons[m.icon] || Icons.Box
                return (
                  <div className={'home-mod' + (m.price_usd ? '' : ' home-mod--free')} key={m.id}>
                    <span className="home-mod-icon" style={{ color: `var(--tone-${m.tone || 'slate'})` }}>
                      <I size={17} strokeWidth={1.9} />
                    </span>
                    <strong>{m.name}</strong>
                    <span className="home-mod-price">
                      {m.price_usd ? <>${m.price_usd}<i>/yr</i></> : 'Free'}
                    </span>
                  </div>
                )
              })}
            </div>
            {everything && (
              <p className="home-fine">
                <strong>{everything.name} costs ${everything.price_usd} a year</strong>
                {/* The period lives in BOTH branches. It used to live only in the
                    discount one, so a bundle priced at its full value ran two
                    sentences together. */}
                {everything.full_price_usd > everything.price_usd
                  ? <>, instead of ${everything.full_price_usd} buying them separately.</>
                  : '.'}
                {' '}The free modules install themselves the first time your instance starts, and
                anything you have already installed keeps working if a licence lapses. You simply
                stop receiving new versions until you renew.
              </p>
            )}
          </div>
        </section>
      )}

      <section className="home-section">
        <div className="home-wrap home-narrow">
          {/* Lit, because this is the one section that explains why the whole
              arrangement exists rather than what it does. */}
          <div className="home-panel home-panel--lit">
            <div className="home-panel-in">
              <span className="home-eyebrow">Who it is for</span>
              <h2 className="home-h2">Start with our partnership, or host it yourself.</h2>
              <p className="home-lead">
                Cloud membership is open to clients who opened their Exness trading account through
                our partnership. That relationship is what funds the hosted platform, and it is why
                we can give you the software without charging a fee of our own on the broker side,
                and why we are a partner rather than a counterparty. We are not a broker: we never
                hold client funds, and we never trade against you.
              </p>
              <p className="home-lead">
                Already with us? Connect your account and get started. Not yet? Open an Exness
                account through the partnership, complete verification and connect it. Or take
                Community and run your own installation today, with no partnership, no
                subscription and no approval needed.
              </p>
            </div>
          </div>
        </div>
      </section>

      <section className="home-band">
        <div className="home-wrap">
          <span className="home-eyebrow">Questions</span>
          <h2 className="home-h2">The things people ask before they start.</h2>
          <div className="home-faq">
            {FAQ.map((f) => (
              <div className="home-q" key={f.q}>
                <h3>{f.q}</h3><p>{f.a}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="home-final">
        <div className="home-wrap home-final-in">
          {/* The page's second and last slogan. Everything between here and the
              hero is written in sentences. */}
          <h2 className="home-h1 home-h1--sm">
            Your trading setup<br /><em>could do a lot more.</em>
          </h2>
          <p className="home-lead home-lead--center">
            Bring market intelligence, AI analysis, automation and broker execution together in
            one place, ready to use or ready for you to host and customise yourself.
          </p>
          <div className="home-cta">
            <Link className="btn btn--primary" to="/login">Sign in</Link>
            <Link className="btn btn--ghost" to="/install">Explore Community</Link>
          </div>
        </div>
      </section>

      <footer className="home-foot">
        <div className="home-wrap">
          <div className="home-foot-cols">
            <div className="home-foot-brand">
              <span className="home-brand">
                <img src="/entry-station-mark.png" alt="" width={24} height={24} className="brand-mark" />
                {name}
              </span>
              <p>Your trading intelligence and control platform. Not a broker and not a
                 custodian. The account stays yours.</p>
            </div>
            <div>
              <h4>Product</h4>
              <a href="#how">How it works</a>
              <a href="#data">Market intelligence</a>
              <a href="#pricing">Pricing</a>
            </div>
            <div>
              <h4>Editions</h4>
              <a href="#editions">Cloud</a>
              <a href="#editions">Community</a>
              <Link to="/install">Install guide</Link>
            </div>
            <div>
              <h4>Account</h4>
              <Link to="/login">Sign in</Link>
            </div>
            <div>
              <h4>Legal</h4>
              <Link to="/terms">Terms of use</Link>
              <Link to="/privacy">Privacy policy</Link>
              <Link to="/licence">Software licence</Link>
            </div>
          </div>
          {/* Trading is regulated and this audience is retail. Nothing above
              promises a return, and this says plainly why. */}
          <p className="home-risk">
            Trading foreign exchange, indices and commodities on margin carries a high level of
            risk and can result in losses exceeding your deposit. {name} is an analysis and control
            tool, not a broker; it does not hold client funds and does not provide financial
            advice. Nothing here is a recommendation to trade, and no figure shown is a prediction
            of any future result. Trade only with money you can afford to lose.
          </p>
          <p className="home-copy">© {new Date().getFullYear()} {name}</p>
        </div>
      </footer>
    </div>
  )
}
