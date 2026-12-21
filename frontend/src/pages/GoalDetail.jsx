import { useCallback, useEffect, useState } from 'react'
import AgentLife from '../components/AgentLife.jsx'
import { choiceDialog, confirmDialog } from '../components/AppDialog.jsx'
import { useParams, useSearchParams, Link } from 'react-router-dom'
import { Pause, Play, Square, Zap, RefreshCw, Trash2, Activity, GraduationCap,
         Radar, AlertTriangle, ChevronLeft, Check, X, Clock, Target, Shield,
         LayoutDashboard, Layers, LineChart, FileText, History, Circle,
         CircleDot } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import InstrumentFlag from '../components/InstrumentFlag.jsx'
import FlaggedText from '../components/FlaggedText.jsx'
import { detectSymbol } from '../data/flags.js'
import * as api from '../services/api.js'
import { useMetered } from '../services/appConfig.js'
import { STATE, STARTED, when, money, prose, timeLeft, LimitsEditor } from './Goals.jsx'
import GoalActivateModal, { TelegramLink } from '../components/GoalActivation.jsx'
import Dropdown from '../components/Dropdown.jsx'
import Loader, { Skeleton } from '../components/Loader.jsx'

// One goal, one page per part. The parts used to be six cards stacked in one
// column, and the thing you came to look at was always a long scroll away. Now a
// second sidebar lists them, with the goal's state and its stop button, so those
// are never more than one click from anywhere on the goal.
//
// The journal is the transparency story. An autonomous agent you cannot audit
// is one you cannot trust, so every wake is a row in Activity, including the
// free ones, because the ratio of free to paid wakes is the cost design working.

const PAGES = [
  { key: 'overview', label: 'Overview', Icon: LayoutDashboard,
    sub: 'Where it stands, and why it is or is not trading.' },
  { key: 'positions', label: 'Positions', Icon: Layers,
    sub: 'What it holds right now, priced live.' },
  { key: 'market', label: 'Market', Icon: LineChart,
    sub: 'Its read on each instrument, and the screens it scans.' },
  { key: 'plan', label: 'Plan', Icon: FileText,
    sub: 'What you approved. The limits are enforced in code before any order goes out, not by asking the model to behave.' },
  { key: 'activity', label: 'Activity', Icon: Activity,
    sub: 'Every time it looked, thought or acted, newest first.' },
  { key: 'lessons', label: 'Lessons', Icon: GraduationCap,
    sub: 'Counted from its closed trades, not recalled.' },
  { key: 'watches', label: 'Watches', Icon: Radar,
    sub: 'Levels that can wake it, checked every five seconds. A level can only wake it, never place a trade.' },
  { key: 'trades', label: 'Trades', Icon: History,
    sub: 'Every trade it has taken: open now, closed, and any order still resting.' },
]

const KIND = {
  noop: { label: 'quiet', tone: 'quiet' },
  glance: { label: 'quick look', tone: 'quiet' },
  assess: { label: 'sat down', tone: '' },
  view: { label: 'decided', tone: 'learn' },
  read: { label: 'read the market', tone: 'plan' },
  setup: { label: 'setup', tone: 'plan' },
  plan: { label: 'planned', tone: 'plan' },
  act: { label: 'traded', tone: 'act' },
  error: { label: 'problem', tone: 'err' },
  guard: { label: 'refused', tone: 'err' },
  report: { label: 'told you', tone: 'plan' },
  postmortem: { label: 'reviewed', tone: 'learn' },
  watchdog: { label: 'watchdog', tone: 'err' },
}

const toneOf = (v) => (v == null || !Number(v) ? '' : Number(v) < 0 ? 'is-down' : 'is-up')
const num = (v, d = 2) => (v == null || v === '' ? '-'
  : Number(v).toLocaleString(undefined, { maximumFractionDigits: d }))
const pct = (v) => Math.max(0, Math.min(100, Number(v) || 0))
const ago = (m) => (m == null ? '' : m < 1 ? 'just now' : `${timeLeft(m)} ago`)
const dirPill = (d) => (d === 'long' ? 'pill--up' : d === 'short' ? 'pill--down' : '')

// Prices arrive as floats, so 75611.18 can come through as 75611.18000000001.
const clean = (v) => Number(Number(v).toPrecision(10))
const places = (v) => (String(clean(v)).split('.')[1] || '').length
// A set of prices shown together, all to the same number of places so they line
// up: 75,611.18 beside 75,535.70, not beside 75535.7.
function priceFormat(values) {
  const real = values.filter((v) => v != null && v !== '' && Number(v))
  const d = Math.min(5, Math.max(0, ...real.map(places)))
  return (v) => (v == null || v === '' || !Number(v) ? null
    : Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }))
}

export default function GoalDetail() {
  const { id } = useParams()
  const [params, setParams] = useSearchParams()
  const [g, setG] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [answer, setAnswer] = useState('')

  // The page is in the address, so a reload or a shared link lands on it.
  const page = PAGES.find((p) => p.key === params.get('page')) || PAGES[0]
  const go = (key) => setParams(key === 'overview' ? {} : { page: key }, { replace: true })

  const [ask, setAsk] = useState(null)    // the Accept and activate dialog, when open

  const load = useCallback(() => api.getGoal(id)
    .then((r) => { setG(r); setErr('') })
    .catch((e) => setErr(e.message)), [id])

  useEffect(() => {
    load()
    // Five seconds: the open positions' running profit is on this page, and at fifteen it
    // looked stuck. The broker read behind it is an in-memory session, not a new login.
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [load])

  const act = async (fn) => {
    setBusy(true); setErr('')
    try { await fn(); await load(); window.dispatchEvent(new Event('goals-changed')) }
    catch (e) { setErr(e.message) } finally { setBusy(false) }
  }

  if (!g) {
    return (
      <DashboardLayout title="Autopilot">
        <div className="goal-page">
          {err ? <div className="alert alert--danger">{err}</div> : <Skeleton />}
        </div>
      </DashboardLayout>
    )
  }

  const goal = g.goal
  const live = ['live', 'thinking', 'needs_user'].includes(goal.status)
  const question = (g.questions || []).find((q) => !q.answered_at)
  const needsYou = !!question || !!g.proposed
  const counts = {
    positions: (g.desk?.open || []).length + (g.desk?.working || []).length,
    market: Object.keys(g.desk?.reads || {}).length,
    watches: (g.watches || []).filter((w) => w.enabled).length,
    trades: (g.positions || []).filter((p) => p.closed_at || p.intent?.kind !== 'pending').length,
  }

  const controls = <Controls g={g} id={id} live={live} busy={busy} act={act} setAsk={setAsk} setErr={setErr} />
  const nav = { g, page: page.key, go, counts, needsYou, controls }

  return (
    <DashboardLayout title="Autopilot" secondary={<GoalNav {...nav} />}>
      <div className="goal-page">
        <MobileBar {...nav} />

        <header className="goal-page-head">
          <div>
            <h1 className="goal-page-title">{page.label}</h1>
            <p className="goal-page-sub">{page.sub}</p>
          </div>
          {page.key === 'lessons' && (
            <button className="btn btn--ghost btn--sm goal-head-btn" disabled={busy}
                    onClick={() => act(() => api.reviewGoal(id))}>
              <GraduationCap size={14} /> Review now
            </button>
          )}
        </header>

        {err && <div className="alert alert--danger">{err}</div>}

        {/* Anything blocking on you is on every page: it is the one thing here
            that cannot wait for you to go and look for it. */}
        {question && (
          <section className="goal-ask">
            <span className="goal-eyebrow"><AlertTriangle size={13} /> It needs your answer</span>
            <h3>{question.question}</h3>
            <p className="muted">
              If you do not answer by {new Date(question.deadline).toLocaleTimeString()}, it
              will <strong>{question.default}</strong>, the safe choice.
            </p>
            <div className="goal-q-row">
              {(question.options || []).length > 0 ? (
                question.options.map((o) => (
                  <button className="btn btn--ghost goal-raised" key={o} disabled={busy}
                          onClick={() => act(() => api.answerGoal(id, o))}>{o}</button>
                ))
              ) : (
                <>
                  <input value={answer} onChange={(e) => setAnswer(e.target.value)}
                         placeholder="Your answer" />
                  <button className="btn btn--primary" disabled={busy || !answer}
                          onClick={() => act(() => api.answerGoal(id, answer))}>Send</button>
                </>
              )}
            </div>
          </section>
        )}
        {g.proposed && (
          <section className="goal-ask">
            <span className="goal-eyebrow"><Shield size={13} /> {g.proposed.changes ? 'A change waiting for your yes' : 'It wants to change its limits'}</span>
            <p>{g.proposed.why}</p>
            <ul>{(g.proposed.diff || []).map((d) => <li key={d}>{d}</li>)}</ul>
            <p className="muted">It keeps running under the plan you already approved until you decide.</p>
            <div className="goal-q-row">
              <button className="btn btn--primary" disabled={busy}
                      onClick={() => act(() => api.decideGoalProposal(id, true))}>
                <Check size={14} /> Approve
              </button>
              <button className="btn btn--ghost goal-raised" disabled={busy}
                      onClick={() => act(() => api.decideGoalProposal(id, false))}>
                <X size={14} /> Decline
              </button>
            </div>
          </section>
        )}

        {page.key === 'overview' && (
          <Overview g={g} busy={busy} canGoLive={goal.mode === 'shadow' && live}
                    onGoLive={() => setAsk({ goal_id: id, kind: 'go_live', mode: 'live', title: goal.title })} />
        )}
        {page.key === 'positions' && <Positions d={g.desk || {}} />}
        {page.key === 'market' && <Market d={g.desk || {}} />}
        {page.key === 'plan' && <Plan g={g} id={id} onSaved={load} />}
        {page.key === 'activity' && <Journal id={id} g={g} />}
        {page.key === 'lessons' && <Learned id={id} onChange={load} />}
        {ask && <GoalActivateModal ask={ask} onClose={() => setAsk(null)} onDone={() => { setAsk(null); load() }}
                                   onChanged={() => load()} />}
        {page.key === 'watches' && <Watching id={id} g={g} onChange={load} />}
        {page.key === 'trades' && <Trades g={g} />}
      </div>
    </DashboardLayout>
  )
}

// ── the frame ─────────────────────────────────────────────────────────────────
// Look now, pause, stop. Stop and Cancel are never both offered: stopping ends
// the work, cancelling throws away the record of it.
function Controls({ g, id, live, busy, act, setAsk, setErr }) {
  const goal = g.goal
  const cancel = async () => {
    if (!await confirmDialog({ title: 'Cancel this goal?', message: `"${goal.title}" is cancelled and removed.`,
                               confirm: 'Cancel goal', cancel: 'Keep it', danger: true })) return
    try {
      await api.cancelGoal(id)
    } catch (e) {
      if (!/record of what it did/.test(e.message)) { setErr(e.message); return }
      if (!await confirmDialog({ title: 'Delete it and its history?', message: e.message,
                                 confirm: 'Delete it anyway', cancel: 'Keep it', danger: true })) return
      try { await api.cancelGoal(id, { force: true }) } catch (e2) { setErr(e2.message); return }
    }
    window.location.href = '/goals'
  }
  const stop = async () => {
    let flat = false
    const open = goal.pl?.open || 0
    if (open > 0) {
      const n = open === 1 ? 'an open position' : `${open} open positions`
      const said = await choiceDialog({
        title: 'Stop this goal?',
        message: `It has ${n}. Left open, they keep their stops, but nothing manages them.`,
        cancel: 'Keep it running',
        choices: [{ value: 'leave', label: 'Stop, leave them open', ghost: true },
                  { value: 'close', label: 'Stop and close them', danger: true }],
      })
      if (!said) return
      flat = said === 'close'
    }
    act(() => api.stopGoal(id, flat))
  }
  const ended = ['succeeded', 'failed', 'aborted', 'expired'].includes(goal.status)
  return (
    <div className="goal-controls">
      {!ended && <GoalRights g={g} id={id} busy={busy} act={act} setAsk={setAsk} />}
      {goal.status === 'proposed' && (
        <button className="btn btn--primary btn--sm goal-controls-wide" disabled={busy}
                onClick={() => setAsk({ goal_id: id, kind: 'activate', title: goal.title })}>
          <Play size={14} /> Accept and activate
        </button>
      )}
      {live && (
        <button className="btn btn--ghost btn--sm" disabled={busy}
                onClick={() => act(() => api.nudgeGoal(id, 'look now'))}>
          <RefreshCw size={14} /> Look now
        </button>
      )}
      {live && (
        <button className="btn btn--ghost btn--sm" disabled={busy} onClick={() => act(() => api.pauseGoal(id))}>
          <Pause size={14} /> Pause
        </button>
      )}
      {goal.status === 'paused' && (
        <button className="btn btn--ghost btn--sm" disabled={busy} onClick={() => act(() => api.resumeGoal(id))}>
          <Play size={14} /> Resume
        </button>
      )}
      {goal.status === 'scheduled' && (
        <button className="btn btn--ghost btn--sm" disabled={busy}
                onClick={() => setAsk({ goal_id: id, kind: 'start_now', title: goal.title })}>
          <Play size={14} /> Start now
        </button>
      )}
      {!live && (
        <button className="btn btn--ghost btn--sm goal-controls-wide" disabled={busy} onClick={cancel}>
          <Trash2 size={14} /> Cancel goal
        </button>
      )}
      {live && (
        <button className="btn btn--danger btn--sm goal-controls-wide" disabled={busy} onClick={stop}>
          <Square size={14} /> Stop
        </button>
      )}
    </div>
  )
}

// What it may do without asking, and where it reports, changeable for as long as it runs.
// Making it more careful is immediate. More freedom goes through the same dialog as
// starting, because from then on trades go out without being seen first.
const RANK = { confirm_all: 0, auto_below_size: 1, auto: 2 }
function GoalRights({ g, id, busy, act, setAsk }) {
  const goal = g.goal
  const hard = goal.plan?.hard || {}
  const cur = hard.approval_mode || 'auto'
  const lots = hard.approval_threshold_lots ?? 0.2
  const value = (v) => (v === 'auto_below_size' ? `above ${lots}` : v)
  const change = (v) => {
    if (v === cur) return
    if (RANK[v] > RANK[cur] && goal.status !== 'proposed') {
      setAsk({ goal_id: id, kind: 'clearance', value: value(v), title: goal.title })
    } else {
      act(() => api.setGoalLimits(id, { approval_mode: value(v) }))
    }
  }
  const tg = g.telegram
  return (
    <div className="goal-rights">
      <label className="goal-rights-row">
        <span>Approval</span>
        <Dropdown value={cur} disabled={busy} onChange={change}
                  options={[{ value: 'auto', label: 'Fully autonomous' },
                            { value: 'confirm_all', label: 'Approve each trade' },
                            { value: 'auto_below_size', label: `Ask above ${lots} lots` }]} />
      </label>
      {tg?.connected && (
        <label className="goal-rights-row">
          <span>Updates</span>
          <Dropdown value={goal.plan?.updates === 'telegram' ? 'telegram' : 'app'} disabled={busy}
                    onChange={(v) => act(() => api.setGoalLimits(id, { updates: v }))}
                    options={[{ value: 'telegram', label: 'Telegram and here' },
                              { value: 'app', label: 'Only here' }]} />
        </label>
      )}
      {tg?.connected && !tg.linked && goal.plan?.updates === 'telegram' && (
        <TelegramLink>Your bot is locked. Enter its access code, or updates and approvals stay here.</TelegramLink>
      )}
    </div>
  )
}

function StatePills({ goal }) {
  const st = STATE[goal.status] || { label: goal.status, tone: 'pill--muted' }
  return (
    <>
      <span className={'pill ' + st.tone}>{st.label}</span>
      {STARTED.includes(goal.status) && (goal.mode === 'shadow'
        ? <span className="pill pill--muted">Paper</span>
        : <span className="pill pill--ok">Live</span>)}
    </>
  )
}

// The secondary sidebar: which goal, how it is doing, its pages, its controls.
function GoalNav({ g, page, go, counts, needsYou, controls }) {
  const goal = g.goal
  const p = g.desk?.pace || {}
  const c = g.desk?.clock || {}
  const prog = p.target ? Math.round(pct(p.progress_pct)) : null
  return (
    <div className="subnav-inner">
      <Link className="subnav-back" to="/goals"><ChevronLeft size={15} /> All goals</Link>

      <div className="subnav-goal">
        <div className="subnav-goal-pills"><StatePills goal={goal} /></div>
        <h2 className="subnav-goal-title"><InstrumentFlag symbol={detectSymbol(goal.title)} /> {goal.title}</h2>
        <div className="subnav-goal-figs">
          <div><span>Made</span><strong className={toneOf(p.made)}>{money(p.made)}</strong></div>
          {goal.status === 'scheduled' && goal.starts_at
            ? <div><span>Starts in</span><strong>{timeLeft(Math.round((new Date(goal.starts_at) - Date.now()) / 60000))}</strong></div>
            : <div><span>Time left</span><strong>{timeLeft(c.minutes_left)}</strong></div>}
        </div>
        {prog != null && (
          <>
            <span className="goal-meter goal-meter--ok"><span style={{ width: `${prog}%` }} /></span>
            <small>{p.reached ? 'Target reached' : `${prog}% of the ${num(p.target, 0)} target`}</small>
          </>
        )}
      </div>

      <nav className="subnav-list">
        {PAGES.map(({ key, label, Icon }) => (
          <button key={key} onClick={() => go(key)}
                  className={'nav-item subnav-item' + (page === key ? ' nav-item--active' : '')}>
            <Icon size={16} strokeWidth={1.9} />
            <span className="subnav-label">{label}</span>
            {key === 'overview' && needsYou && <span className="subnav-dot" title="It needs your answer" />}
            {counts[key] ? <span className="subnav-count">{counts[key]}</span> : null}
          </button>
        ))}
      </nav>

      <div className="subnav-foot">{controls}</div>
    </div>
  )
}

// On a phone there is no room beside the main sidebar, so the same parts are a
// strip of pills across the top of the page.
function MobileBar({ g, page, go, counts, needsYou, controls }) {
  return (
    <div className="goal-mobile">
      <div className="goal-mobile-top">
        <Link className="subnav-back" to="/goals"><ChevronLeft size={15} /> All goals</Link>
        <div className="subnav-goal-pills"><StatePills goal={g.goal} /></div>
      </div>
      <h2 className="goal-mobile-title"><InstrumentFlag symbol={detectSymbol(g.goal.title)} /> {g.goal.title}</h2>
      {controls}
      <div className="goal-mobile-nav">
        {PAGES.map(({ key, label, Icon }) => (
          <button key={key} onClick={() => go(key)}
                  className={'goal-mobile-tab' + (page === key ? ' is-active' : '')}>
            <Icon size={14} /> {label}
            {key === 'overview' && needsYou && <span className="subnav-dot" />}
            {counts[key] ? <span className="subnav-count">{counts[key]}</span> : null}
          </button>
        ))}
      </div>
    </div>
  )
}

function Kpi({ label, value, tone, hint }) {
  return (
    <div className="goal-kpi">
      <span>{label}</span>
      <strong className={toneOf(tone)}>{value}</strong>
      {hint && <small>{hint}</small>}
    </div>
  )
}

function Card({ title, sub, right, children, className = '' }) {
  return (
    <section className={'card goal-card2 ' + className}>
      {(title || right) && (
        <div className="goal-card2-head">
          <div>
            {title && <h2 className="card-title">{title}</h2>}
            {sub && <p className="card-sub">{sub}</p>}
          </div>
          {right}
        </div>
      )}
      <div className="goal-card2-body">{children}</div>
    </section>
  )
}

function Empty({ Icon, title, text }) {
  return (
    <section className="goal-empty">
      <span className="goal-empty-icon"><Icon size={20} /></span>
      <strong>{title}</strong>
      {text && <p>{text}</p>}
    </section>
  )
}

// ── overview ──────────────────────────────────────────────────────────────────
function Overview({ g, busy, canGoLive, onGoLive }) {
  const metered = useMetered()
  const d = g.desk || {}
  const goal = g.goal
  const why = goal.why
  const pl = goal.pl || {}
  // Lists, though a goal saved before 1.4.202 may hold one sentence: that drew nothing but a crash.
  const asList = (v) => (Array.isArray(v) ? v : v ? [String(v)] : []).filter(Boolean)
  const waiting = asList(why?.waiting_for)
  const passed = asList(why?.passed)
  return (
    <>
      {d.paper && (
        <div className="goal-paper">
          <div>
            <strong>Paper trading: nothing here is on your account.</strong>
            <p>These trades use live prices but are never sent to your broker, so they will not
              appear in your balance or live panel. Go live to trade the account for real.</p>
          </div>
          {canGoLive && (
            <button className="btn btn--primary btn--sm" disabled={busy} onClick={onGoLive}>
              <Zap size={14} /> Go live
            </button>
          )}
        </div>
      )}
      {pl.ok === false && (
        <div className="alert alert--danger">
          Could not read the account to work out this goal&rsquo;s P/L, so nothing will be
          traded until it can. {pl.error}
        </div>
      )}

      <DeskTiles d={d} />

      {/* Autopilot's life on this goal's account, where Life Tokens counts there. */}
      <AgentLife account={String((goal.plan?.hard?.accounts || [])[0] || '')} agents={['autopilot']} title="Autopilot's life on this account" />

      {/* WHY IT IS OR IS NOT DOING ANYTHING, said plainly. A status and a
          next-wake time prove the machinery works; they do not tell you the
          goal is flat, blind or waiting on you. */}
      {why && (
        <section className="goal-now">
          <span className="goal-eyebrow">Right now</span>
          <p className="goal-now-lead"><FlaggedText>{why.summary}</FlaggedText></p>
          {why.bias && <p className="goal-now-sub">{why.bias}</p>}
          {why.last_glance?.why && !why.last_glance.sit_down && (
            <p className="goal-now-sub">Last quick look: {why.last_glance.why}</p>
          )}
          {(why.notes || []).map((n) => (
            <p className="goal-now-warn" key={n}><AlertTriangle size={13} /> {n}</p>
          ))}
          {(waiting.length > 0 || passed.length > 0) && (
            <div className="goal-now-lists">
              {waiting.length > 0 && (
                <div className="goal-now-list">
                  <h4><Clock size={13} /> Waiting for</h4>
                  <ul>{waiting.map((w) => <li key={w}>{w}</li>)}</ul>
                </div>
              )}
              {passed.length > 0 && (
                <div className="goal-now-list">
                  <h4><X size={13} /> Passed on</h4>
                  <ul>{passed.map((w) => <li key={w}>{w}</li>)}</ul>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      <Card title="The numbers">
        <div className="goal-kpis">
          <Kpi label="Realised" value={money(pl.realised)} tone={pl.realised} />
          <Kpi label="Floating" value={money(pl.floating)} tone={pl.floating} />
          <Kpi label="Open positions" value={pl.open ?? 0} />
          {metered && (
            <Kpi label="Credits used"
                 value={`${goal.credits_spent ?? 0}${goal.credit_budget ? ` / ${goal.credit_budget}` : ''}`} />
          )}
        </div>
        {why && (
          <div className="goal-counts">
            <span><strong>{why.scanning ?? 0}</strong> instruments on screen</span>
            <span><strong>{why.watching ?? 0}</strong> levels watched</span>
            <span><strong>{why.trades ?? 0}</strong> trades so far</span>
            <span><strong>{why.sittings || 0}</strong> sittings</span>
            <span><strong>{why.glances || 0}</strong> quick looks</span>
          </div>
        )}
      </Card>
    </>
  )
}

// Time, target and risk room: the three numbers a trader with a deadline watches.
function DeskTiles({ d }) {
  const c = d.clock || {}
  const p = d.pace || {}
  const r = d.risk_room || {}
  const used = pct(c.time_used_pct)
  const prog = p.target ? pct(p.progress_pct) : null
  const roomUsed = r.loss_limit ? pct((1 - (r.room ?? r.loss_limit) / r.loss_limit) * 100) : 0
  return (
    <div className="goal-tiles">
      <div className="goal-tile">
        <span className="goal-tile-label"><Clock size={14} /> Time left</span>
        <strong>{timeLeft(c.minutes_left)}</strong>
        <span className="goal-meter"><span style={{ width: `${used}%` }} /></span>
        <small>{c.phase}{c.next_session ? `. ${c.next_session.name} opens in ${timeLeft(c.next_session.in_minutes)}` : ''}</small>
      </div>
      <div className="goal-tile">
        <span className="goal-tile-label"><Target size={14} /> Target</span>
        <strong className={toneOf(p.made)}>
          {money(p.made)}{p.target ? <em> of {num(p.target, 0)}</em> : null}
        </strong>
        {prog != null && <span className="goal-meter goal-meter--ok"><span style={{ width: `${prog}%` }} /></span>}
        <small>{p.target
          ? (p.reached ? 'Reached' : p.needed_per_hour ? `Needs ${num(p.needed_per_hour)} an hour from here` : '')
          : 'No target set: trading for the period'}</small>
      </div>
      <div className="goal-tile">
        <span className="goal-tile-label"><Shield size={14} /> Risk room</span>
        <strong>{num(r.max_next_trade_risk)}</strong>
        <span className="goal-meter goal-meter--warn"><span style={{ width: `${roomUsed}%` }} /></span>
        <small>The most the next trade may risk at its stop{r.loss_limit ? `, out of a ${num(r.loss_limit)} limit` : ''}
          {r.per_trade_limit != null ? `. One trade: at most ${num(r.per_trade_limit)}` : ''}</small>
      </div>
    </div>
  )
}

// ── positions ─────────────────────────────────────────────────────────────────
// Where the price sits between the stop (left) and the target (right), and
// where it came in. Only drawn with both levels: half a scale misleads.
function track(o) {
  const sl = Number(o.sl); const tp = Number(o.tp)
  if (!sl || !tp || sl === tp || o.price == null || o.entry == null) return null
  const f = (x) => Math.max(0, Math.min(1, (Number(x) - sl) / (tp - sl)))
  return { entry: f(o.entry), price: f(o.price) }
}

function Positions({ d }) {
  const open = d.open || []
  const working = d.working || []
  // The broker could not be read this time. Saying "Nothing open" then was wrong whenever
  // something was: what follows is its own record of what it holds, without live prices.
  const readNote = d.read_error && (
    <div className="alert alert--warn goal-read-note">
      Could not read the account just now ({d.read_error}).
      {open.length ? ' These are the trades it holds by its own record, without live prices until the next read.' : ' Its record shows nothing open.'}
    </div>
  )
  if (!open.length && !working.length) {
    return readNote || <Empty Icon={Layers} title="Nothing open"
                  text="When it takes a trade, the position shows here with its stop, its target and its running profit." />
  }
  const floating = open.reduce((s, o) => s + (Number(o.profit) || 0), 0)
  return (
    <>
      {readNote}
      <div className="goal-kpis goal-kpis--bare">
        <Kpi label={d.paper ? 'Open on paper' : 'Open on your account'} value={open.length} />
        <Kpi label="Running profit" value={d.read_error ? '-' : money(floating)} tone={d.read_error ? 0 : floating} />
        <Kpi label="Resting orders" value={working.length} />
      </div>
      <div className="goal-positions">
        {open.map((o) => {
          const buy = o.side === 'buy'
          const t = track(o)
          const lo = t ? Math.min(t.entry, t.price) : 0
          const px = priceFormat([o.entry, o.price, o.sl, o.tp])
          return (
            <article className="goal-pos" key={o.id}>
              {/* Two columns of two lines each: what it is on the left, what it
                  is making on the right. */}
              <div className="goal-pos-head">
                <div className="goal-pos-side">
                  <div className="goal-pos-name">
                    <InstrumentFlag symbol={o.symbol} />
                    <strong>{o.symbol}</strong>
                    <span className={'pill ' + (buy ? 'pill--up' : 'pill--down')}>{buy ? 'Buy' : 'Sell'} {o.volume}</span>
                  </div>
                  <span className="goal-pos-meta">{o.unpriced ? 'From its record' : o.age_hours != null ? `Open ${o.age_hours}h` : 'Just opened'}</span>
                </div>
                <div className="goal-pos-pl">
                  <strong className={toneOf(o.profit)}>{money(o.profit)}</strong>
                  <span className="goal-pos-meta">{o.r != null ? `${o.r > 0 ? '+' : ''}${o.r}R` : ' '}</span>
                </div>
              </div>
              {(o.no_stop || o.stop_past_entry) && (
                <div className="goal-pos-flags">
                  {o.no_stop && <span className="pill pill--warn">No stop</span>}
                  {o.stop_past_entry && <span className="pill pill--ok">Stop in profit</span>}
                </div>
              )}
              {/* Always the same height, scale or not, so cards side by side line up. */}
              <div className="goal-track">
                {t ? (
                  <>
                    <div className="goal-track-bar">
                      <span className={'goal-track-fill ' + (t.price >= t.entry ? 'is-up' : 'is-down')}
                            style={{ left: `${lo * 100}%`, width: `${Math.abs(t.price - t.entry) * 100}%` }} />
                      <span className="goal-track-entry" style={{ left: `${t.entry * 100}%` }} title={`Entry ${px(o.entry)}`} />
                      <span className="goal-track-now" style={{ left: `${t.price * 100}%` }} title={`Now ${px(o.price)}`} />
                    </div>
                    <div className="goal-track-ends">
                      <span>Stop</span>
                      {o.way_to_target != null && <span>{Math.round(o.way_to_target * 100)}% of the way</span>}
                      <span>Target</span>
                    </div>
                  </>
                ) : (
                  <p className="goal-track-none">{o.unpriced ? 'No live price this read' : o.tp ? 'No stop to measure from' : 'No target set'}</p>
                )}
              </div>
              <dl className="goal-pos-levels">
                <div><dt>Entry</dt><dd>{px(o.entry) ?? '-'}</dd></div>
                <div><dt>Now</dt><dd>{px(o.price) ?? '-'}</dd></div>
                <div><dt>Stop</dt><dd className={o.sl ? '' : 'is-warn'}>{px(o.sl) ?? 'None'}</dd></div>
                <div><dt>Target</dt><dd>{px(o.tp) ?? 'None'}</dd></div>
              </dl>
            </article>
          )
        })}
      </div>
      {working.length > 0 && (
        <Card title="Resting orders" sub="Waiting at a price. Not positions until they fill.">
          <div className="goal-rows">
            {working.map((w, i) => {
              const at = w.price ?? w.open_price
              const px = priceFormat([at, w.sl, w.tp])
              return (
                <div className="goal-row" key={w.ticket || w.id || i}>
                  <strong><InstrumentFlag symbol={w.instrument || w.symbol} size="sm" /> {w.instrument || w.symbol}</strong>
                  <span>{String(w.type ?? w.side ?? '').replace(/_/g, ' ')}</span>
                  <span>{w.volume}</span>
                  <span className="muted">at {px(at) ?? '-'}</span>
                  <span className="muted">stop {px(w.sl) ?? 'none'}{w.tp ? ` · target ${px(w.tp)}` : ''}</span>
                </div>
              )
            })}
          </div>
        </Card>
      )}
    </>
  )
}

// ── market ────────────────────────────────────────────────────────────────────
const CLASS_WORD = { fx: 'Currencies', metals: 'Metals', indices: 'Indices', energy: 'Energy', crypto: 'Crypto' }

// What it watches and what it left out, with the reason for each. "Why only currency
// pairs?" was a fair question with no answer anywhere on the page.
function Universe({ d }) {
  const u = d.universe
  if (!u) return null
  const watching = u.watching || []
  const shut = new Set(d.not_trading || [])
  const groups = {}
  for (const w of watching) (groups[w.class || 'other'] ||= []).push(w.symbol)
  const why = {}
  for (const x of u.left_out || []) (why[x.why] ||= []).push(x.name)
  return (
    <Card title="What it watches, and why"
          sub="Every instrument it may trade, as your broker names it. Which one it trades is its call, from its reads below.">
      <div className="goal-universe">
        {Object.entries(groups).map(([cls, syms]) => (
          <div className="goal-universe-row" key={cls}>
            <span className="goal-universe-label">{CLASS_WORD[cls] || 'Other'}</span>
            <span className="goal-universe-syms">
              {syms.map((s) => (
                <span key={s} className={'goal-universe-sym' + (shut.has(s) ? ' is-shut' : '')}
                      title={shut.has(s) ? 'Its market is shut right now' : undefined}>
                  <InstrumentFlag symbol={s} size="sm" /> {s}{shut.has(s) ? ' (shut now)' : ''}
                </span>
              ))}
            </span>
          </div>
        ))}
        {Object.entries(why).map(([reason, names]) => (
          <p className="goal-universe-out" key={reason}>
            <strong>Left out, {reason}:</strong> {names.join(', ')}
          </p>
        ))}
      </div>
    </Card>
  )
}

const GROUP_WORD = { majors: 'Major pair', minors: 'Minor pair', crypto: 'Crypto', indices: 'Index' }
const SIDE_WORD = { buy: 'buy', sell: 'sell', none: 'no trade' }

// Today's top 10: every major, minor, BTC, ETH and index on the account run through the
// Full Market Analysis agent, ranked, then cut to what this goal may trade. New trades come
// from these. Ranked again every four hours.
function TopTen({ d }) {
  const t = d.top_10
  if (!t) return null
  const rows = t.top || []
  const sub = rows.length
    ? `Ranked ${when(t.ranked_at)} from a full analysis of ${t.considered} instruments. New trades come from these. Next ranking after ${when(t.next_ranking_after)}.`
    : t.status === 'running' ? 'The full analysis of every instrument is running now. Until it finishes it screens everything it may trade.'
      : t.status === 'failed' ? `The last ranking did not finish${t.note ? `: ${t.note}` : ''}. It tries again shortly; until then it screens everything it may trade.`
        : 'The first ranking starts a few minutes after the goal does. Until then it screens everything it may trade.'
  return (
    <Card title="Today's top 10" sub={sub}>
      {!!rows.length && (
        <div className="goal-reads-grid">
          {rows.map((r, i) => (
            <article className="goal-readcard" key={r.symbol}>
              <div className="goal-readcard-top">
                <span className="goal-top-rank">{i + 1}</span>
                <InstrumentFlag symbol={r.symbol} />
                <strong>{r.symbol}</strong>
                <span className={'pill ' + dirPill(r.direction === 'buy' ? 'long' : r.direction === 'sell' ? 'short' : 'neutral')}>
                  {SIDE_WORD[r.direction] || r.direction}
                </span>
                {r.confidence != null && (
                  <span className="goal-dots" title={`Confidence ${r.confidence} of 5`}>
                    {[1, 2, 3, 4, 5].map((k) => <i key={k} className={k <= r.confidence ? 'on' : ''} />)}
                  </span>
                )}
                <span className="goal-readcard-age">{GROUP_WORD[r.group] || r.group}</span>
              </div>
              {r.setup && <p>{r.setup}</p>}
            </article>
          ))}
        </div>
      )}
    </Card>
  )
}

function Market({ d }) {
  const reads = Object.entries(d.reads || {}).sort((a, b) => a[1].minutes_old - b[1].minutes_old)
  const board = d.board || []
  const sources = d.sources || []
  const agents = [...new Set((d.analysis_runs || []).map((a) => a.agent))]
  return (
    <>
      <Card title="Its reads" sub="A trade needs a current read in its direction. Expired reads are dimmed.">
        {!reads.length ? (
          <p className="muted">No reads yet. It writes one after running an analysis agent on an instrument.</p>
        ) : (
          <div className="goal-reads-grid">
            {reads.map(([sym, r]) => (
              <article className={'goal-readcard' + (r.valid_for_trading ? '' : ' is-old')} key={sym}>
                <div className="goal-readcard-top">
                  <InstrumentFlag symbol={sym} />
                  <strong>{sym}</strong>
                  <span className={'pill ' + dirPill(r.direction)}>{r.direction}</span>
                  <span className="goal-dots" title={`Conviction ${r.conviction} of 5`}>
                    {[1, 2, 3, 4, 5].map((i) => <i key={i} className={i <= r.conviction ? 'on' : ''} />)}
                  </span>
                  <span className="goal-readcard-age">{ago(r.minutes_old)}</span>
                </div>
                <p>{r.why}</p>
                {r.invalidated_if && (
                  <p className="goal-readcard-wrong"><strong>Wrong if</strong>{r.invalidated_if}</p>
                )}
              </article>
            ))}
          </div>
        )}
      </Card>

      <TopTen d={d} />

      <Universe d={d} />

      <Card title={`On screen${d.tf ? ` (${d.tf})` : ''}`}
            sub={d.scanned_at ? `Scanned ${when(d.scanned_at)}` : 'What it scans, every pass.'}>
        {!board.length ? <p className="muted">Nothing scanned yet.</p> : (
          <div className="goal-table goal-table--board">
            <div className="goal-table-head">
              <span>Instrument</span><span>Price</span><span>Today</span><span>Its read</span>
              <span className="goal-hide-sm">ATR</span><span className="goal-hide-sm">20-bar range</span>
            </div>
            {board.map((b) => {
              const read = (d.reads || {})[b.symbol]
              const pos = b.where_in_range != null ? pct(b.where_in_range * 100) : null
              return (
                <div className="goal-table-row" key={b.symbol}>
                  <strong><InstrumentFlag symbol={b.symbol} size="sm" /> {b.symbol}</strong>
                  <span className="goal-num">{b.bid}</span>
                  <span className={'goal-num ' + toneOf(b.day_change_pct)}>
                    {b.day_change_pct != null ? `${b.day_change_pct > 0 ? '+' : ''}${b.day_change_pct}%` : '-'}
                  </span>
                  <span>{read
                    ? <span className={'pill ' + dirPill(read.direction)}>{read.direction}</span>
                    : <span className="muted">none yet</span>}</span>
                  <span className="goal-num muted goal-hide-sm">{b.atr}</span>
                  <span className="goal-hide-sm">
                    {pos != null && (
                      <span className="goal-range" title={`${Math.round(pos)}% of the way from the 20-bar low to the high`}>
                        <i style={{ left: `${pos}%` }} />
                      </span>
                    )}
                  </span>
                </div>
              )
            })}
          </div>
        )}
      </Card>

      {(sources.length > 0 || agents.length > 0) && (
        <Card title="What it reads" sub="Its sources, and the analysis agents it has run. A source that failed says why.">
          <div className="goal-sources">
            {sources.map((src) => (
              <span key={src.name} title={src.note || ''} className={'pill ' + (src.ok ? 'pill--ok' : 'pill--warn')}>
                {src.name}{src.ok ? '' : `: ${src.note}`}
              </span>
            ))}
            {agents.map((a) => (
              <span key={a} className="pill">{String(a).replace(/^analysis_/, '').replace(/_/g, ' ')}</span>
            ))}
          </div>
        </Card>
      )}
    </>
  )
}

// ── plan ──────────────────────────────────────────────────────────────────────
function Plan({ g, id, onSaved }) {
  const goal = g.goal
  const [note, setNote] = useState('')
  const ended = ['succeeded', 'failed', 'aborted', 'expired'].includes(goal.status)
  const steps = goal.plan?.steps || []
  return (
    <>
      <Card title="The agreement" sub="In sentences, because nobody can consent to a settings file.">
        <div className="goal-prose" dangerouslySetInnerHTML={{ __html: prose(g.prose) }} />
      </Card>
      {!ended && (
        <Card className="goal-card2--limits">
          {note && <div className="alert alert--ok">{note}</div>}
          <LimitsEditor key={goal.plan_version} goalId={id} hard={goal.plan?.hard} soft={goal.plan?.soft}
                        onSaved={(r) => {
                          const cost = r?.credits_per_day != null && (r.changed || []).some((c) => c.startsWith('style'))
                            ? ` At this style, about ${Number(r.credits_per_day).toLocaleString()} credits a day.` : ''
                          setNote((r?.revisiting ? 'Saved. It is revisiting its plan under these terms now.' : 'Saved.') + cost)
                          onSaved()
                        }} />
        </Card>
      )}
      {steps.length > 0 && (
        <Card title="Its steps" sub={goal.why?.revisiting
          ? 'You changed its terms, and it is rewriting these now.'
          : 'How it means to get there. It can change these; it cannot change the limits.'}>
          <ol className="goal-checklist">
            {steps.map((s, i) => {
              const state = s.state || 'pending'
              const Icon = state === 'done' ? Check : state === 'active' ? CircleDot : Circle
              return (
                <li key={s.id ?? i} className={'is-' + state}>
                  <span className="goal-checklist-mark"><Icon size={14} /></span>
                  <span className="goal-checklist-text">{s.what}</span>
                  <span className="pill">{state}</span>
                </li>
              )
            })}
          </ol>
        </Card>
      )}
    </>
  )
}

// ── activity ──────────────────────────────────────────────────────────────────
// "a, a, a, b" -> "a ×3, b", in the order first called.
function tools(list) {
  const n = new Map()
  for (const t of list) n.set(t, (n.get(t) || 0) + 1)
  return [...n].map(([t, c]) => (c > 1 ? `${t} ×${c}` : t)).join(', ')
}

const FILTERS = [
  ['all', 'All'], ['acts', 'Trades'], ['thinking', 'Thinking'], ['problems', 'Problems'], ['reviews', 'Reviews'],
]
const GROUP = {
  act: 'acts', guard: 'problems', error: 'problems', watchdog: 'problems',
  view: 'thinking', read: 'thinking', assess: 'thinking', plan: 'thinking', setup: 'thinking', glance: 'thinking',
  postmortem: 'reviews', report: 'reviews',
}

// What a sitting did, said plainly. "Sat down" with a list of tools read as a goal that
// had stalled: the log has to say what it decided, why, what it now waits for and when
// it looks again.
const TRADE_TOOLS = {
  place_order: ['placed a trade', 'placed {n} trades'], pending_order: ['placed an order', 'placed {n} orders'],
  close: ['closed a position', 'closed {n} positions'], modify_position: ['moved a stop or target', 'moved {n} stops or targets'],
  cancel_orders: ['cancelled an order', 'cancelled {n} orders'],
}
const listOf = (v) => (Array.isArray(v) ? v : v ? [String(v)] : []).filter(Boolean)
const clockTime = (iso) => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

function outcomeOf(r, rows) {
  const tools = r.detail?.tools || []
  const did = Object.entries(TRADE_TOOLS).map(([t, [one, many]]) => {
    const n = tools.filter((x) => x === t).length
    return n === 0 ? null : n === 1 ? one : many.replace('{n}', n)
  }).filter(Boolean)
  const alarms = tools.filter((x) => x === 'watch').length
  const t0 = new Date(r.created_at).getTime()
  const view = rows.find((x) => x.kind === 'view' && Math.abs(new Date(x.created_at).getTime() - t0) <= 4 * 60000)
  return { did, alarms, view }
}

function Outcome({ r, rows }) {
  const { did, alarms, view } = outcomeOf(r, rows)
  const passed = listOf(view?.detail?.passed)
  const waiting = listOf(view?.detail?.waiting_for)
  return (
    <div className="goal-outcome">
      <p><strong>Outcome:</strong> {did.length ? `it ${did.join(', ')}.` : 'no trade.'}
        {alarms ? ` Set ${alarms} price alarm${alarms > 1 ? 's' : ''} to wake it.` : ''}</p>
      {!did.length && passed.length > 0 && <p><span>Why not:</span> <FlaggedText>{passed.join('; ')}</FlaggedText></p>}
      {waiting.length > 0 && <p><span>Waiting for:</span> <FlaggedText>{waiting.join('; ')}</FlaggedText></p>}
      {view?.detail?.next_look_at && <p><span>Next full look:</span> {clockTime(view.detail.next_look_at)}</p>}
      {!view && !did.length && <p><span>It wrote no decision this sitting.</span></p>}
    </div>
  )
}

// The top of the log: what it is doing now, what it is waiting for, and when it looks
// next, so a quiet stretch reads as waiting on purpose, not as stalled.
function JournalNow({ g }) {
  const goal = g?.goal || {}
  const why = goal.why || {}
  if (!['live', 'thinking', 'needs_user', 'paused', 'scheduled'].includes(goal.status)) return null
  const waiting = listOf(why.waiting_for)
  const next = goal.next_review_at ? new Date(goal.next_review_at) : null
  const mins = next ? Math.round((next - Date.now()) / 60000) : null
  return (
    <section className="goal-now goal-now--log">
      <span className="goal-eyebrow">Right now</span>
      {why.summary && <p className="goal-now-sub goal-now-sub--strong"><FlaggedText>{why.summary}</FlaggedText></p>}
      {waiting.length > 0 && <p className="goal-now-sub"><strong>Waiting for:</strong> <FlaggedText>{waiting.join('; ')}</FlaggedText></p>}
      <p className="goal-now-sub">
        {next ? (mins > 0 ? `Next full look in ${timeLeft(mins)}, at ${clockTime(next)}.` : 'Its next full look is due now.') : ''}
        {why.watching ? ` ${why.watching} price alarm${why.watching > 1 ? 's' : ''} can wake it sooner.` : ''}
        {why.last_glance?.why ? ` Last quick look: ${why.last_glance.why}` : ''}
      </p>
    </section>
  )
}

function Journal({ id, g }) {
  const [rows, setRows] = useState(null)
  const [owner, setOwner] = useState(false)
  const [totals, setTotals] = useState({})
  const [filter, setFilter] = useState('all')
  useEffect(() => {
    const load = () => api.goalJournal(id, 150).then((r) => {
      setRows(r.journal || [])
      setOwner(!!r.owner)
      setTotals(r.totals || {})
    })
    load().catch(() => setRows([]))
    const t = setInterval(() => load().catch(() => {}), 15000)
    return () => clearInterval(t)
  }, [id])
  if (!rows) return <Loader />
  if (!rows.length) return <Empty Icon={Activity} title="Nothing yet" text="Its first look at the market will show here." />

  const shown = rows.filter((r) => r.kind !== 'noop' && (filter === 'all' || GROUP[r.kind] === filter))
  const turns = totals.sittings || 0
  const glances = totals.glances || 0
  const days = []
  for (const r of shown) {
    const day = new Date(r.created_at).toLocaleDateString([], { weekday: 'long', month: 'short', day: 'numeric' })
    if (!days.length || days[days.length - 1].day !== day) days.push({ day, rows: [] })
    days[days.length - 1].rows.push(r)
  }

  return (
    <>
      <JournalNow g={g} />
      <div className="goal-kpis goal-kpis--bare">
        <Kpi label="Times at the desk" value={turns} />
        <Kpi label="Quick looks" value={glances} />
        {owner && <Kpi label="Model time" value={`$${(totals.usd || 0).toFixed(4)}`} />}
      </div>
      <div className="goal-filters">
        {FILTERS.map(([k, label]) => (
          <button key={k} onClick={() => setFilter(k)}
                  className={'goal-filter' + (filter === k ? ' is-active' : '')}>{label}</button>
        ))}
      </div>
      {!shown.length && <p className="muted">Nothing of that kind in the last {rows.length} entries.</p>}
      {days.map(({ day, rows: list }) => (
        <section className="goal-day" key={day}>
          <h3 className="goal-day-head">{day}</h3>
          <ul className="goal-timeline">
            {list.map((r) => {
              const k = KIND[r.kind] || { label: r.kind, tone: '' }
              return (
                <li key={r.id} className={k.tone ? `is-${k.tone}` : ''}>
                  <span className="goal-timeline-when">
                    {new Date(r.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                  </span>
                  <span className={'goal-kind' + (k.tone ? ` goal-kind--${k.tone}` : '')}>{k.label}</span>
                  <div className="goal-timeline-body">
                    <p><FlaggedText>{r.note}</FlaggedText></p>
                    {(r.kind === 'assess' || (r.kind === 'plan' && (r.detail?.tools || []).length > 0)) && (
                      <Outcome r={r} rows={rows} />
                    )}
                    {r.kind === 'glance' && (
                      <p className="goal-timeline-meta">
                        {r.detail?.because && <span>Woken by: <FlaggedText>{r.detail.because}</FlaggedText></span>}
                        <span>{r.detail?.sit_down ? 'so it sat down' : 'nothing worth sitting down for'}</span>
                      </p>
                    )}
                    {r.kind === 'view' && r.detail?.bias && (
                      <p className="goal-timeline-meta"><span>Its read: <FlaggedText>{r.detail.bias}</FlaggedText></span></p>
                    )}
                    {((r.detail?.tools || []).length > 0 || r.detail?.shadow || r.cost_usd) && (
                      <p className="goal-timeline-meta">
                        {/* Collapsed: a turn that called list_symbols six times buried
                            the one tool that mattered and hid the repetition itself. */}
                        {(r.detail?.tools || []).length > 0 && <span>{tools(r.detail.tools)}</span>}
                        {r.detail?.shadow && <span>paper</span>}
                        {r.cost_usd ? <span>${Number(r.cost_usd).toFixed(4)}</span> : null}
                      </p>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        </section>
      ))}
    </>
  )
}

// ── lessons ───────────────────────────────────────────────────────────────────
function Learned({ id, onChange }) {
  const [d, setD] = useState(null)
  const [all, setAll] = useState(false)
  const load = useCallback(() => api.goalLessons(id, all).then(setD).catch(() => setD({})), [id, all])
  useEffect(() => { load() }, [load])
  if (!d) return <Loader />
  const rec = d.record || {}
  const op = d.operation || {}
  const cost = typeof op.cost_usd === 'number' ? op.cost_usd.toFixed(4) : (op.cost_usd ?? 0)

  return (
    <>
      {/* Counted, not recalled. These come from the broker's own deal history,
          which is also the only place "the stop did it" is knowable. */}
      <Card title="Its record">
        <div className="goal-kpis goal-kpis--6">
          <Kpi label="Trades" value={rec.trades ?? 0} />
          <Kpi label="Win rate" value={rec.win_rate != null ? `${rec.win_rate}%` : '-'} />
          <Kpi label="Profit factor" value={rec.profit_factor ?? '-'} />
          <Kpi label="Hit the stop" value={rec.stop_hit_rate != null ? `${rec.stop_hit_rate}%` : '-'} />
          <Kpi label="Hit the target" value={rec.target_hit_rate != null ? `${rec.target_hit_rate}%` : '-'} />
          <Kpi label="Net" value={money(rec.net)} tone={rec.net} />
        </div>
        <p className="goal-note">
          It woke {op.wakes ?? 0} times, {op.free_wake_ratio ?? 0}% of which cost nothing, and
          spent ${cost} on thinking{op.cost_per_action ? `, about $${op.cost_per_action.toFixed(4)} per action` : ''}.
          {(op.watches_never_fired || []).length > 0 && (
            <> {op.watches_never_fired.length} of its conditions have never fired.</>
          )}
        </p>
      </Card>

      <Card title="Lessons" sub="Each one carries its evidence. Overrule any you disagree with."
            right={(
              <button className="btn btn--ghost btn--sm goal-raised" onClick={() => setAll((v) => !v)}>
                {all ? 'Hide retired' : 'Show retired'}
              </button>
            )}>
        {!(d.lessons || []).length ? (
          <p className="muted">
            Nothing learned yet. Lessons are written from closed trades, so they appear once it has some.
          </p>
        ) : (
          <ul className="goal-lessons">
            {d.lessons.map((L) => (
              <li key={L.id} className={L.active ? '' : 'is-retired'}>
                <p className="goal-lesson-text">{L.lesson}</p>
                <div className="goal-lesson-top">
                  <span className="pill">{L.topic}</span>
                  {L.subject && <span className="pill">{L.subject}</span>}
                  {L.scope === 'user' && (
                    <span className="pill pill--ok" title="Durable enough to carry to your next goal">about you</span>
                  )}
                  {L.promoted && <span className="pill pill--ok">in memory</span>}
                  {/* Confidence is evidence, not a vibe: it grows on agreement and
                      is cut on contradiction, and below a floor the lesson retires. */}
                  <span className="goal-conf" title={`${L.samples} observation(s)`}>
                    <span style={{ width: `${Math.round(L.confidence * 100)}%` }} />
                  </span>
                  <span className="muted">{L.from}</span>
                  {L.active && (
                    <button className="btn btn--ghost btn--icon btn--sm goal-lesson-x" title="Overrule this"
                            onClick={() => api.retireGoalLesson(id, L.id).then(load).then(onChange)}>
                      <Trash2 size={13} />
                    </button>
                  )}
                </div>
                {!L.active && <p className="muted">Retired: {L.retired_why}</p>}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  )
}

// ── watches ───────────────────────────────────────────────────────────────────
function Watching({ id, g, onChange }) {
  const [tested, setTested] = useState({})
  const test = (wid) => api.testGoalWatch(id, wid)
    .then((r) => setTested((t) => ({ ...t, [wid]: r })))
    .catch((e) => setTested((t) => ({ ...t, [wid]: { error: e.message } })))
  const watches = g.watches || []

  return (
    <>
      {!watches.length ? (
        <Empty Icon={Radar} title="Not watching anything yet"
               text="When it wants to be woken at a price, the condition shows here. You can read, test and delete any of them. Until it sets one, only its regular looks and market-move alerts bring it back." />
      ) : (
        <div className="goal-watchlist">
          {watches.map((w) => (
            <article key={w.id} className={'goal-watch' + (w.enabled ? '' : ' is-retired')}>
              <p className="goal-watch-note">
                {w.auto ? `Bell: ${(w.note || '').split(':').slice(2).join(':').trim()}` : (w.note || 'No note')}
              </p>
              <code className="goal-watch-code">{w.source}</code>
              <div className="goal-watch-foot">
                <span className={'pill ' + (w.last_fired ? 'pill--ok' : '')}>
                  {w.last_fired ? `Fired ${when(w.last_fired)}` : 'Not reached yet'}
                </span>
                {!w.enabled && <span className="pill">off</span>}
                {w.errors > 0 && <span className="pill pill--warn">{w.errors} error{w.errors === 1 ? '' : 's'}</span>}
                {tested[w.id] && (
                  <span className="goal-watch-now">
                    Right now: <strong>{String(tested[w.id].value)}</strong>
                    {tested[w.id].error ? `. ${tested[w.id].error}` : ''}
                  </span>
                )}
                <span className="goal-watch-actions">
                  <button className="btn btn--ghost btn--sm goal-raised" onClick={() => test(w.id)}>Test</button>
                  <button className="btn btn--ghost btn--icon btn--sm" title="Delete"
                          onClick={() => api.deleteGoalWatch(id, w.id).then(onChange)}>
                    <Trash2 size={13} />
                  </button>
                </span>
              </div>
              {w.last_error && <p className="goal-card-warn"><AlertTriangle size={12} /> {w.last_error}</p>}
            </article>
          ))}
        </div>
      )}

      {(g.probes || []).length > 0 && (
        <Card title="Its own numbers" sub="Values it defined for itself, used inside its watches.">
          <div className="goal-rows">
            {g.probes.map((p) => (
              <div className="goal-row goal-row--probe" key={p.name}>
                <strong>{p.name}</strong>
                <code>{p.source}</code>
              </div>
            ))}
          </div>
        </Card>
      )}
    </>
  )
}

// ── trades ────────────────────────────────────────────────────────────────────
const CLOSED_BY = { sl: 'Stop', tp: 'Target', agent: 'Closed by the goal', other: 'Closed', cancelled: 'Cancelled', expired: 'Expired' }

function Trades({ g }) {
  // Open trades are listed too. With only closed ones here, a goal holding three trades
  // showed this page empty, and it looked as though nothing was running.
  const live = Object.fromEntries((g.desk?.open || []).map((o) => [String(o.id), o]))
  const all = g.positions || []
  const pending = (p) => p.intent?.kind === 'pending'
  const opened = all.filter((p) => !p.closed_at && !pending(p))
  const resting = all.filter((p) => !p.closed_at && pending(p))
  const ended = all.filter((p) => p.closed_at)
  const rows = [...opened, ...resting, ...ended]
  if (!rows.length) {
    return <Empty Icon={History} title="No trades yet"
                  text="Each trade it takes shows here the moment it opens, with its running profit, and stays with its result once it closes." />
  }
  // A trade is something that filled. An order cancelled or expired before it did is listed, but
  // it is not a trade, and counting it made the record say 5 lost on a goal that had lost once.
  const never = (p) => p.closed_by === 'cancelled' || p.closed_by === 'expired'
  const filled = ended.filter((p) => !never(p))
  const closed = filled.filter((p) => p.realised != null)
  const waiting = filled.length - closed.length
  const unfilled = ended.filter(never).length
  const net = closed.reduce((s, p) => s + Number(p.realised), 0)
  const wins = closed.filter((p) => Number(p.realised) > 0).length
  const losses = closed.filter((p) => Number(p.realised) < 0).length
  const running = opened.reduce((s, p) => s + (Number(live[String(p.position_id)]?.profit) || 0), 0)
  const dt = (iso) => new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
  return (
    <>
      <div className="goal-kpis goal-kpis--bare">
        {opened.length > 0 && <Kpi label="Open now" value={opened.length} />}
        {opened.length > 0 && <Kpi label="Running profit" value={money(running)} tone={running} />}
        <Kpi label="Closed" value={filled.length} />
        <Kpi label="Won" value={wins} />
        <Kpi label="Lost" value={losses} />
        <Kpi label="Net" value={money(net)} tone={net} />
        {unfilled > 0 && <Kpi label="Orders not filled" value={unfilled} />}
      </div>
      {waiting > 0 && (
        <p className="goal-note">
          {waiting === 1 ? 'One closed trade is' : `${waiting} closed trades are`} waiting for the broker to give
          what {waiting === 1 ? 'it' : 'they'} came to. It keeps asking, and {waiting === 1 ? 'it is' : 'they are'} counted
          in Won, Lost and Net as soon as the figure arrives.
        </p>
      )}
      <Card>
        <div className="goal-table goal-table--trades">
          <div className="goal-table-head">
            <span>Instrument</span><span>Side</span><span className="goal-hide-sm">Opened</span>
            <span>Status</span><span className="goal-right">Result</span>
          </div>
          {rows.map((p) => {
            const it = p.intent || {}
            const now = live[String(p.position_id)]
            const isOpen = !p.closed_at && !pending(p)
            let status = p.closed_at ? (CLOSED_BY[p.closed_by] || 'Closed') : isOpen ? 'Open now' : 'Resting order'
            if (p.paper) status += ' · paper'
            let result = <span className="muted">-</span>
            if (p.closed_at && p.realised != null) result = money(p.realised)
            else if (p.closed_at && !never(p)) result = <span className="muted goal-wait">Waiting for the broker</span>
            else if (isOpen && now?.profit != null) result = money(now.profit)
            else if (isOpen) result = <span className="muted">Priced on Positions</span>
            const tone = p.closed_at ? toneOf(p.realised) : isOpen ? toneOf(now?.profit) : ''
            return (
              <div className={'goal-table-row' + (isOpen ? ' goal-row--open' : '')} key={p.position_id}>
                <strong>{it.symbol && <InstrumentFlag symbol={it.symbol} size="sm" />} {it.symbol || '-'}</strong>
                <span>
                  <span className={'pill ' + (it.side === 'buy' ? 'pill--up' : it.side === 'sell' ? 'pill--down' : '')}>
                    {it.side || '-'} {it.volume}
                  </span>
                </span>
                <span className="muted goal-hide-sm">{dt(p.opened_at)}</span>
                <span className={isOpen ? 'goal-open-word' : 'muted'}>{status}</span>
                <span className={'goal-num goal-right ' + tone}>{result}</span>
              </div>
            )
          })}
        </div>
      </Card>
    </>
  )
}
