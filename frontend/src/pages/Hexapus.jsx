import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { CalendarClock, Check, MessageSquare, Mic, Plug, Send, Target } from 'lucide-react'
import { useAppConfig } from '../services/appConfig.js'
import EntryBot, { AURORA } from '../components/EntryBot.jsx'
import InstrumentFlag from '../components/InstrumentFlag.jsx'
import { SiteHeader, SiteFooter } from '../components/SiteChrome.jsx'
import './Hexapus.css'

// The page about the assistant itself. Its one idea comes from the name: six arms and one
// brain, with each arm doing one real part of the job, so the logo explains the product.
//
// The rules from the home page hold here too. Nothing is invented: every arm below is what
// the agent's tools actually do, and the reads are real ones, shortened. Nothing implies a
// result, and it says plainly what it cannot do. The words are our own.

// Index matches the bot's arms, clockwise from the top, so each one is the arm it describes.
const ARMS = [
  { title: 'Reads the market',
    body: 'Price structure, news scored for impact, the economic calendar, what rate futures are pricing, retail positioning, bond yields and Truth Social, gathered around the clock.' },
  { title: 'Forms a view',
    body: 'Runs your analysts and comes back with a read: long, short or neutral, a conviction out of five, and what would prove it wrong.' },
  { title: 'Sizes the risk',
    body: 'Works out the stop, the target and the lot size from market structure and the risk you set, and shows what each outcome is worth in money before anything goes out.' },
  { title: 'Places the trade',
    body: 'Market, limit and stop orders on your own broker account, right now or scheduled for later.' },
  { title: 'Manages it',
    body: 'Moves stops and targets, takes a trade to break even, locks in profit, closes what you ask it to, and watches your levels between looks.' },
  { title: 'Learns',
    body: 'Remembers how you like to trade, and on a goal writes lessons from what it closes, each with its evidence. You can edit or retire any of it.' },
]

const READS = [
  { mood: 'up', word: 'Long', symbol: 'USDJPY', color: '#10c98f',
    why: 'Trading just above the 20-bar high in M15, showing mild uptrend momentum supported by strong US data and hawkish Fed rate hike odds.',
    wrong: 'USDJPY closes decisively below 158.00.' },
  { mood: 'flat', word: 'Neutral', symbol: 'US30', color: '#8b3dff',
    why: 'Sideways price action with a slight bearish bias after recent strength on US jobs data. Waiting for breakout confirmation for trade entry.',
    wrong: 'US30 closes decisively below 50,815.6.' },
  { mood: 'down', word: 'Short', symbol: 'XAUUSD', color: '#ff2fa8',
    why: 'A mild downtrend on M15 and H1, pressured by elevated Fed rate hike odds and a strong USD after strong US jobs data.',
    wrong: 'XAUUSD closes decisively above 4118.' },
]

const WAYS = [
  { Icon: MessageSquare, title: 'In chat',
    body: 'Ask in plain words. It can see your account, pull the data, draw the chart and write out the trade.' },
  { Icon: Mic, title: 'Out loud',
    body: 'Press the mic and say it instead of typing it.' },
  { Icon: Send, title: 'On Telegram',
    body: 'Connect a bot and ask from your phone: how are my positions, analyse gold, close EURUSD.' },
  { Icon: Target, title: 'With a goal',
    body: 'Give Autopilot a target, a time limit and the most you can lose, approve the plan, and it sits at the desk for you.' },
  { Icon: CalendarClock, title: 'For later',
    body: 'Tell it when: close gold in 30 minutes, buy 0.1 gold at 15:30, break even on everything in five minutes.' },
  { Icon: Plug, title: 'From your own tools',
    body: 'Claude Desktop, Cursor or anything else that speaks MCP can use the same tools, read-only if you prefer.' },
]

const ROPE = ['Trade on its own', 'Confirm every trade', 'Confirm anything above a size']

const LIMITS = ['A target and an end time', 'The most it may lose', 'The risk on each trade',
                'How many positions at once', 'Whether it holds over the weekend',
                'Which instruments it may touch']

const CANNOT = [
  { title: 'Promise a result', body: 'A read is an opinion and it can be wrong. Trading on margin can lose more than you deposit.' },
  { title: 'Beat a gap', body: 'A stop protects you at its price. A market that gaps straight through it can cost more than you planned.' },
  { title: 'Touch your money', body: 'Your deposits stay with your broker, and we never hold them.' },
]

const DOING = ['Reading the economic calendar', 'Checking what rate futures are pricing in',
               'Scoring the latest headlines', 'Weighing how retail traders are positioned',
               'Watching 4,040 on gold', 'Sizing the next position',
               'Refusing a stop on the wrong side', 'Writing up the trade plan']

function useTurns(count, ms) {
  const [i, setI] = useState(0)
  const [auto, setAuto] = useState(true)
  useEffect(() => {
    if (!auto || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return undefined
    const t = setInterval(() => setI((v) => (v + 1) % count), ms)
    return () => clearInterval(t)
  }, [auto, count, ms])
  // Choosing one stops the walk and leaves them to read it.
  return [i, (n) => { setI(n); setAuto(false) }]
}

function Arm({ index, on, choose }) {
  const arm = ARMS[index]
  return (
    <button type="button" className={'hx-arm' + (on ? ' is-on' : '')} aria-pressed={on}
            style={{ '--c': AURORA[index] }} onMouseEnter={() => choose(index)}
            onFocus={() => choose(index)} onClick={() => choose(index)}>
      <span className="hx-arm-n">{index + 1}</span>
      <strong>{arm.title}</strong>
      <p>{arm.body}</p>
    </button>
  )
}

export default function Hexapus() {
  const cfg = useAppConfig()
  const name = cfg?.app_name || 'EntryStation'
  const [doing] = useTurns(DOING.length, 2800)
  const [arm, chooseArm] = useTurns(ARMS.length, 4600)

  return (
    <div className="home hp hx">
      <SiteHeader name={name} />

      <section className="hx-hero">
        <div className="hp-wrap">
          <EntryBot track className="hx-hero-bot" label="Hexapus, the EntryStation agent" />
          <p className="hx-now"><i /><strong>Hexapus</strong><span key={doing}>{DOING[doing]}</span></p>
          <h1 className="hx-h1">Hexapus</h1>
          <p className="hp-sub">
            Six arms and one brain, all working on your trading. It reads the market, tells you what
            it thinks and places the trade on your own broker account, when you say so or inside
            limits you set.
          </p>
          <div className="hp-cta">
            <Link className="btn btn--primary" to="/signup">Sign up</Link>
            <Link className="btn btn--ghost" to="/install">Run it on your own server</Link>
          </div>
        </div>
      </section>

      <section className="hp-sec">
        <div className="hp-wrap">
          <h2 className="hp-h2 hp-center">Six arms, one brain</h2>
          <p className="hp-lead hp-center">
            Each arm does one part of the job a trader does at a desk, and they all answer to the same
            head. Pick one to see what it does.
          </p>
          <div className="hx-arms">
            <div className="hx-col">
              {[0, 1, 2].map((i) => <Arm key={i} index={i} on={arm === i} choose={chooseArm} />)}
            </div>
            <div className="hx-body"><EntryBot track focus={arm} /></div>
            <div className="hx-col hx-col--back">
              {[3, 4, 5].map((i) => <Arm key={i} index={i} on={arm === i} choose={chooseArm} />)}
            </div>
          </div>
        </div>
      </section>

      <section className="hp-sec">
        <div className="hp-wrap">
          <h2 className="hp-h2 hp-center">It takes a side, or says it does not know</h2>
          <p className="hp-lead hp-center">
            Ask for a read and you get a direction, a conviction out of five, the reasoning, and what
            would prove it wrong. You can see which way it leans in its eyes.
          </p>
          <div className="hx-reads">
            {READS.map((r) => (
              <article className="hx-read" key={r.symbol} style={{ '--c': r.color }}>
                <header>
                  <EntryBot size={46} color={r.color} headOnly mood={r.mood} />
                  <div><strong><InstrumentFlag symbol={r.symbol} /> {r.symbol}</strong><span>{r.word}, conviction 3 of 5</span></div>
                </header>
                <p>{r.why}</p>
                <footer><b>Wrong if</b> {r.wrong}</footer>
              </article>
            ))}
          </div>
          <p className="hp-caption">
            Real reads from a demo account on 6 November 2026, shortened. A read is an opinion and it
            can be wrong, which is why each one says how it would know.
          </p>
        </div>
      </section>

      <section className="hp-sec">
        <div className="hp-wrap">
          <h2 className="hp-h2 hp-center">Work with it however suits you</h2>
          <div className="hx-ways">
            {WAYS.map(({ Icon, title, body }) => (
              <div key={title}>
                <Icon size={20} strokeWidth={1.8} />
                <h3>{title}</h3>
                <p>{body}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="hp-sec">
        <div className="hp-wrap">
          <h2 className="hp-h2 hp-center">You decide how much rope it gets</h2>
          <p className="hp-lead hp-center">
            On a goal, your limits are enforced in code before any order goes out, not by asking the
            model to behave. It tells you when it refuses, and why.
          </p>
          <div className="hx-rope">
            <div className="hx-panel">
              <h3>How much it can do alone</h3>
              <div className="hx-pills">{ROPE.map((r) => <span key={r}>{r}</span>)}</div>
              <h3>What you set</h3>
              <ul>
                {LIMITS.map((l) => <li key={l}><Check size={15} strokeWidth={3} /><span>{l}</span></li>)}
              </ul>
              <div className="hx-refused">
                <span className="hp-tag hp-tag--no">refused</span>
                <p>Buy 0.3 USDJPY. The market closes for the weekend within the hour and this goal does
                   not hold over it.</p>
              </div>
            </div>
            <div className="hx-panel">
              <h3>What it cannot do</h3>
              {CANNOT.map((c) => (
                <div className="hx-cannot" key={c.title}><strong>{c.title}</strong><p>{c.body}</p></div>
              ))}
            </div>
          </div>
        </div>
      </section>

      <section className="hp-final">
        <div className="hp-wrap">
          <h2 className="hp-h1 hp-h1--sm">Put Hexapus on your desk</h2>
          <div className="hp-cta">
            <Link className="btn btn--primary" to="/signup">Sign up</Link>
            <Link className="btn btn--ghost" to="/#pricing">See the plans</Link>
          </div>
        </div>
        <EntryBot track className="hp-final-bot" />
      </section>

      <SiteFooter name={name} />
    </div>
  )
}
