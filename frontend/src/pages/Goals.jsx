import { useEffect, useState } from 'react'
import { confirmDialog } from '../components/AppDialog.jsx'
import { Link } from 'react-router-dom'
import { X, Bot, Plus, Pause, Square, Clock, AlertTriangle, Check,
         Eye, Zap, HelpCircle, Activity, Trash2 } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import EntryBot from '../components/EntryBot.jsx'
import GoalActivateModal from '../components/GoalActivation.jsx'
import Dropdown from '../components/Dropdown.jsx'
import InstrumentFlag from '../components/InstrumentFlag.jsx'
import FlaggedText from '../components/FlaggedText.jsx'
import { detectSymbol } from '../data/flags.js'
import * as api from '../services/api.js'
import { Skeleton } from '../components/Loader.jsx'
import { useMetered } from '../services/appConfig.js'

// Every status that holds a place on the plan. The same list the server counts
// (autopilot_api.OPEN); a goal that has finished frees its place.
const OPEN = ['draft', 'proposed', 'scheduled', 'live', 'thinking', 'needs_user', 'paused']
// Accepted and not finished: the only time "Live" or "Paper" means anything.
export const STARTED = ['scheduled', 'live', 'thinking', 'needs_user', 'paused']

// The Goals list, and the intake that creates one.
//
// The intake is a CONVERSATION, not a form, and that is the whole design. The
// server reads the account first and hands back what it found; this page STATES
// that ("you already have a 1% rule, I'll work inside it") and then asks only
// the five things that genuinely cannot be read. A wizard with eleven fields
// would be asking for numbers the database already holds.
//
// Two rules the UI keeps:
//   The stop button is always reachable, not behind a menu, not a page away.
//   What is approved is shown in sentences, because nobody can consent to JSON.

export const STATE = {
  draft:      { label: 'Being set up', tone: 'pill--muted', Icon: Plus },
  proposed:   { label: 'Waiting for you', tone: 'pill--warn', Icon: HelpCircle },
  scheduled:  { label: 'Scheduled', tone: 'pill--muted', Icon: Clock },
  live:       { label: 'Running', tone: 'pill--ok', Icon: Activity },
  thinking:   { label: 'Working', tone: 'pill--ok', Icon: Activity },
  needs_user: { label: 'Needs you', tone: 'pill--warn', Icon: HelpCircle },
  paused:     { label: 'Paused', tone: 'pill--muted', Icon: Pause },
  succeeded:  { label: 'Done', tone: 'pill--ok', Icon: Check },
  failed:     { label: 'Failed', tone: 'pill--warn', Icon: AlertTriangle },
  aborted:    { label: 'Stopped', tone: 'pill--warn', Icon: Square },
  expired:    { label: 'Time up', tone: 'pill--muted', Icon: Clock },
}

export function when(iso) {
  if (!iso) return '-'
  const d = new Date(iso)
  const mins = Math.round((d - Date.now()) / 60000)
  if (mins > 2880) return `in ${Math.round(mins / 1440)} days`
  if (mins > 1440) return 'tomorrow'
  if (mins > 90) return `in ${Math.round(mins / 60)}h`
  if (mins > 0) return `in ${mins}m`
  if (mins > -60) return `${-mins}m ago`
  if (mins > -1440) return `${Math.round(-mins / 60)}h ago`
  return d.toLocaleDateString()
}

export function timeLeft(mins) {
  if (mins == null) return '-'
  if (mins <= 0) return 'Ended'
  if (mins < 90) return `${mins}m`
  if (mins < 2880) return `${(mins / 60).toFixed(1)}h`
  return `${Math.round(mins / 1440)}d`
}

export function money(v) {
  if (v == null) return '-'
  return (v > 0 ? '+' : '') + Number(v).toFixed(2)
}

// The plan prose uses **bold** and blank lines only, so this is all the markdown
// worth supporting. Escaped FIRST, because the objective is the user's own text.
export function prose(s) {
  const esc = String(s || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return esc.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\n\n/g, '<br/><br/>')
}

export default function Goals() {
  const metered = useMetered()
  // Drawn at once from what this page showed last time; the fresh list replaces it.
  const [goals, setGoals] = useState(() => api.peekGoals()?.goals ?? null)
  const [limit, setLimit] = useState(() => api.peekGoals()?.limit ?? null)
  const [err, setErr] = useState('')
  const [making, setMaking] = useState(false)

  const load = () => api.listGoals()
    .then((r) => { setGoals(r.goals || []); setLimit(r.limit ?? 0); setErr('') })
    .catch((e) => { setErr(e.message); setGoals([]) })

  // Cancel and remove. A goal that has TRADED needs a second yes, because
  // deleting it throws away the record of what it did, the server refuses the
  // first attempt and says so, which is what `force` answers.
  const remove = async (g) => {
    if (!await confirmDialog({ title: 'Cancel this goal?', message: `"${g.title}" is cancelled and removed.`,
                               confirm: 'Cancel goal', cancel: 'Keep it', danger: true })) return
    try {
      await api.cancelGoal(g.id)
    } catch (e) {
      if (!/record of what it did/.test(e.message)) { setErr(e.message); return }
      if (!await confirmDialog({ title: 'Delete it and its history?', message: e.message,
                                 confirm: 'Delete it anyway', cancel: 'Keep it', danger: true })) return
      try { await api.cancelGoal(g.id, { force: true }) } catch (e2) { setErr(e2.message) }
    }
    load()
  }

  useEffect(() => {
    load()
    // A running goal changes on its own, that is the point of it, so the list
    // refreshes itself rather than waiting to be reloaded.
    const t = setInterval(load, 10000)
    return () => clearInterval(t)
  }, [])

  // The same statuses the server counts against the plan's limit.
  const inUse = (goals || []).filter((g) => OPEN.includes(g.status)).length
  const unlimited = limit != null && limit >= 99
  const room = limit == null ? 0 : unlimited ? 1 : Math.max(0, limit - inUse)
  const working = (goals || []).some((g) => ['live', 'thinking'].includes(g.status))

  return (
    <DashboardLayout title="Autopilot">
      <div className="goal-page">
        <header className="goal-page-head goal-hero">
          {/* Hexapus sits at the desk while a goal runs, and its body says so. */}
          <EntryBot size={92} busy={working} className="goal-hero-bot" />
          <div className="goal-hero-text">
            <h1 className="goal-page-title">Goals</h1>
            <p className="goal-page-sub">
              Give it a goal and it runs on its own: it reads your account, agrees a plan with
              you, then schedules itself, watches the market, trades inside the limits you set,
              and learns from what happens.
            </p>
          </div>
          <button className="btn btn--primary" onClick={() => setMaking(true)} disabled={limit === 0}>
            <Plus size={16} strokeWidth={2} /> New goal
          </button>
        </header>

        {/* How it is running, and what every new goal starts with: its own card, under the header. */}
        <section className="card goal-settings-card">
          <div className="goal-hero-facts">
            <EngineLine />
            {limit > 0 && (
              <span className="goal-hero-fact">
                {unlimited ? 'No limit on goals' : `${inUse} of ${limit} goal${limit === 1 ? '' : 's'} in use`}
              </span>
            )}
          </div>
          <ClearanceSetting />
        </section>

        {err && <div className="alert alert--danger">{err}</div>}
        {limit === 0 && (
          <div className="alert">
            Autopilot needs an active plan.{' '}
            <Link to="/billing">See plans</Link>
          </div>
        )}

        {making && <Intake onDone={() => { setMaking(false); load() }}
                           onCancel={() => setMaking(false)} />}

        {goals === null && <Skeleton cards />}
        {goals && goals.length === 0 && !making && (
          <section className="card">
            <div className="card-body">
              <div className="agents-empty">
                <Bot size={26} strokeWidth={1.5} />
                <div className="agents-empty-title">No goals yet</div>
                <p className="agents-empty-sub">
                  Try &ldquo;make 2% today&rdquo;. It asks what it needs to know, shows you the
                  plan, and only starts once you have accepted it.
                </p>
                <button className="btn btn--primary" onClick={() => setMaking(true)}
                        disabled={limit === 0}>
                  <Plus size={16} strokeWidth={2} /> New goal
                </button>
              </div>
            </div>
          </section>
        )}

        {goals && goals.length > 0 && (
          <div className="goal-grid">
            {goals.map((g) => {
              const st = STATE[g.status] || STATE.draft
              const target = Number(g.why?.limits?.target) || 0
              const realised = Number(g.realised) || 0
              // What is running on open trades counts toward the target too, and is what makes a
              // busy goal look busy: "0.00 realised" read as nothing happening while a trade ran.
              const running = g.running != null && g.open_positions ? Number(g.running) : null
              const made = realised + (running || 0)
              const prog = target ? Math.max(0, Math.min(100, (made / target) * 100)) : null
              const ofTarget = target ? ` of ${Number(target).toLocaleString(undefined, { maximumFractionDigits: 0 })} target` : ''
              const warn = (g.why?.notes || [])[0]
              return (
                <Link className="goal-card" to={`/goals/${g.id}`} key={g.id}>
                  <div className="goal-card-top">
                    <span className={`pill ${st.tone}`}>{st.label}</span>
                    {/* Where its orders go, only while it has orders to send. A goal
                        whose time is up is not live, whatever book it traded. */}
                    {STARTED.includes(g.status) && (g.mode === 'shadow'
                      ? <span className="pill pill--muted"
                              title="Trades go on a paper book at live prices, nothing reaches the broker">Paper</span>
                      : <span className="pill pill--ok">Live</span>)}
                    {g.origin === 'continuum' && <span className="pill" title="Set by the Continuum Transfunctioner">Continuum</span>}
                    {g.last?.at && <span className="goal-card-when">{when(g.last.at)}</span>}
                  </div>
                  <h3 className="goal-card-title"><InstrumentFlag symbol={detectSymbol(g.title)} /> {g.title}</h3>

                  <div className="goal-card-progress">
                    <div className="goal-card-progress-row">
                      <strong className={made < 0 ? 'is-down' : made > 0 ? 'is-up' : ''}>{money(made)}</strong>
                      <span>{running != null ? `now${ofTarget}` : `realised${ofTarget}`}</span>
                    </div>
                    {running != null && (
                      <div className="goal-card-running">
                        <span className="goal-card-live-dot" />
                        <span>
                          Running <b className={running < 0 ? 'is-down' : running > 0 ? 'is-up' : ''}>{money(running)}</b> on{' '}
                          {g.open_positions} open trade{g.open_positions === 1 ? '' : 's'}
                        </span>
                        <span className="goal-card-running-sep">Realised {money(realised)}</span>
                      </div>
                    )}
                    {prog != null && (
                      <span className="goal-meter goal-meter--ok"><span style={{ width: `${prog}%` }} /></span>
                    )}
                  </div>

                  {/* The card says WHY, not just what it last said. */}
                  <p className="goal-card-note">
                    <FlaggedText>{g.why?.summary || g.last?.note || 'Not started yet'}</FlaggedText>
                  </p>
                  {warn && <p className="goal-card-alert">{warn}</p>}
                  {g.errors > 0 && (
                    <p className="goal-card-alert goal-card-alert--bad">
                      {g.errors} error{g.errors > 1 ? 's' : ''} in a row
                    </p>
                  )}

                  <dl className="goal-card-facts">
                    <div><dt>Open</dt><dd>{g.open_positions ?? 0}</dd></div>
                    {g.status === 'scheduled' && g.starts_at
                      ? <div><dt>Starts in</dt><dd>{timeLeft(Math.round((new Date(g.starts_at) - Date.now()) / 60000))}</dd></div>
                      : <div><dt>Time left</dt><dd>{timeLeft(g.why?.clock?.minutes_left)}</dd></div>}
                    {metered && <div><dt>Credits</dt><dd>{g.credits_spent ?? 0}</dd></div>}
                  </dl>
                  {/* Cancel, on the card, for a goal that is not running.
                      A running one is stopped from its own page, where the
                      open-positions question can actually be asked. */}
                  {!['live', 'thinking', 'needs_user'].includes(g.status) && (
                    <button className="goal-card-x" title="Cancel and remove this goal"
                            onClick={(e) => { e.preventDefault(); e.stopPropagation()
                                              remove(g) }}>
                      <Trash2 size={14} />
                    </button>
                  )}
                </Link>
              )
            })}
            {/* The next slot on the plan, so a page with one goal on it shows
                what else it can do instead of a wide empty space. */}
            {!making && room > 0 && (
              <button type="button" className="goal-card goal-card--new" onClick={() => setMaking(true)}>
                <span className="goal-card-new-icon"><Plus size={20} strokeWidth={2} /></span>
                <strong>Give it another goal</strong>
                <span>
                  {unlimited
                    ? 'Trade a different account, or the same one with other limits.'
                    : `${room} more ${room === 1 ? 'slot' : 'slots'} on your plan. Trade a different account, or the same one with other limits.`}
                </span>
              </button>
            )}
          </div>
        )}
      </div>
    </DashboardLayout>
  )
}

// ── intake ────────────────────────────────────────────────────────────────────
function Intake({ onDone, onCancel }) {
  const [accounts, setAccounts] = useState(null)
  const [goal, setGoal] = useState(null)
  const [read, setRead] = useState(null)
  const [q, setQ] = useState(null)
  const [val, setVal] = useState('')
  const [plan, setPlan] = useState(null)
  const [heard, setHeard] = useState([])
  const [busy, setBusy] = useState(true)
  const [err, setErr] = useState('')

  // The account comes first and the user picks it, even when there is only one. Nothing
  // is created or read until they have.
  useEffect(() => {
    api.goalAccounts()
      .then((r) => setAccounts(r.accounts || []))
      .catch((e) => { setErr(e.message); setAccounts([]) })
      .finally(() => setBusy(false))
  }, [])

  const begin = async (account) => {
    setBusy(true); setErr('')
    try {
      const r = await api.createGoal({ account })
      setGoal(r.goal); setRead(r.read); setQ(r.question)
    } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }

  const send = async () => {
    setBusy(true); setErr('')
    try {
      // Sent exactly as typed. Stripping it down to digits here is what turned a 20% loss
      // limit into $20; the server reads it and says back what it understood.
      const r = await api.goalIntake(goal.id, q.key, val)
      setVal('')
      if (r.understood) setHeard((h) => [...h, r.understood])
      if (r.question) { setQ(r.question); if (r.question.default) setVal(r.question.default) }
      else { setQ(null); setPlan(r) }
    } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }

  // Starting is confirmed in the same dialog as everywhere else, like placing an order.
  const [ask, setAsk] = useState(null)
  const start = (mode) => setAsk({ goal_id: goal.id, kind: 'activate', mode, title: goal.title })

  // Cancelling has to DELETE the half-made goal, not just close the dialog.
  // A draft counts against the plan's goal limit, so an abandoned intake used
  // to sit there occupying a slot with no way to remove it, which on a plan
  // allowing one goal meant one misclick disabled the feature for good.
  const cancel = async () => {
    if (goal?.id) { try { await api.cancelGoal(goal.id) } catch { /* going anyway */ } }
    onCancel()
  }

  return (
    <div className="goal-intake">
      {err && <div className="alert alert--danger">{err}</div>}

      {!goal && accounts && (
        <div className="goal-q">
          <label>Which account should it trade?</label>
          {accounts.length === 0 && (
            <p className="muted">
              No trading account is connected yet. <Link to="/accounts">Connect one</Link> first.
            </p>
          )}
          <div className="goal-accounts">
            {accounts.map((a) => (
              <button className="goal-account" key={a.account} disabled={busy}
                      onClick={() => begin(a.account)}>
                <strong>{a.account}</strong>
                <span className={'pill ' + (a.real ? 'pill--warn' : 'pill--muted')}>
                  {a.real ? 'Real money' : 'Demo'}
                </span>
                <span className="goal-account-money">
                  {a.equity != null
                    ? `${a.currency || ''} ${Number(a.equity).toLocaleString(undefined, { maximumFractionDigits: 2 })}`
                    : 'Balance not available'}
                </span>
              </button>
            ))}
          </div>
          <button className="btn btn--ghost btn--sm" onClick={onCancel}>Cancel</button>
        </div>
      )}

      {/* What we already know, STATED rather than asked. */}
      {read && (
        <div className="goal-read">
          <h4>What I can see</h4>
          <ul>
            <li>Account <strong>{read.account}</strong>{read.is_demo ? ' (demo)' : ' (real money)'}, the one you chose.</li>
            <li>Equity <strong>{read.currency || ''} {read.equity ?? '-'}</strong>
                {read.open_positions
                  ? `, with ${read.open_positions} position(s) already open` : ''}.</li>
            {read.your_rules?.risk_per_trade_pct && (
              <li>Your own rules: <strong>{read.your_rules.risk_per_trade_pct}%</strong> a
                  trade, {read.your_rules.reward_rr}:1 target,
                  {' '}{read.your_rules.style} style. I will work inside them.</li>
            )}
            {read.can_trade_now === false && (
              <li>Your rules say you are <strong>not</strong> trading right now, so I will wait
                  for your window.</li>
            )}
            <li>{read.credits ?? 0} credits available.</li>
            {Object.keys(read.could_not_read || {}).length > 0 && (
              <li className="goal-card-warn">
                <AlertTriangle size={12} /> Could not read:
                {' '}{Object.keys(read.could_not_read).join(', ')}
              </li>
            )}
          </ul>
        </div>
      )}

      {heard.length > 0 && !plan && (
        <div className="goal-read">
          <h4>What you told me</h4>
          <ul>{heard.map((h) => <li key={h}>{h}</li>)}</ul>
        </div>
      )}

      {q && (
        <div className="goal-q">
          <label htmlFor="goal-answer">{q.ask}</label>
          {q.why && <p className="muted">{q.why}</p>}
          <div className="goal-q-row">
            {q.key === 'approval_mode' || q.choices ? (
              <select id="goal-answer" value={val} onChange={(e) => setVal(e.target.value)}>
                <option value="">Choose…</option>
                {(q.choices || [
                  { value: 'auto', label: 'Full autonomy' },
                  { value: 'confirm_all', label: 'Approve each trade' },
                  { value: 'auto_below_size', label: 'Ask me above 0.2 lots' },
                ]).map((c) => <option value={c.value} key={c.value}>{c.label}</option>)}
              </select>
            ) : (
              <input id="goal-answer" value={val} autoFocus
                     placeholder={q.key === 'max_loss_money' ? 'e.g. 1% or 100'
                       : q.key === 'horizon' ? 'today / 14 hours / this week / until I stop you'
                       : q.key === 'constraints' ? 'e.g. only gold and silver, no crypto, none'
                       : q.key === 'objective' ? 'e.g. make 2% trading gold, or $500' : ''}
                     onChange={(e) => setVal(e.target.value)}
                     onKeyDown={(e) => { if (e.key === 'Enter' && val && !busy) send() }} />
            )}
            <button className="btn btn--primary" onClick={send} disabled={busy || !val}>
              Next
            </button>
          </div>
          <button className="btn btn--ghost btn--sm" onClick={cancel}>Cancel</button>
        </div>
      )}

      {plan && (
        <div className="goal-plan">
          <h4>Here is the plan</h4>
          <div className="goal-prose" dangerouslySetInnerHTML={{ __html: prose(plan.prose) }} />
          <LimitsEditor key={plan.hash} goalId={goal.id} hard={plan.plan?.hard} soft={plan.plan?.soft}
                        onSaved={(r) => setPlan((p) => ({ ...p, ...r }))} />
          {(plan.reality || []).length > 0 && (
            <div className="goal-reality">
              <strong>Worth knowing before you start</strong>
              {plan.reality.map((r) => <p key={r}>{r}</p>)}
            </div>
          )}
          {/* No credit figure where there are no credits (Community): the server
              sends per_day null and says what it costs instead. */}
          <p className="muted">
            {plan.cost?.per_day != null
              ? <>About {plan.cost.per_day.toLocaleString()} credits a day. Watching the market is
                free; credits are spent when it sits down to decide.</>
              : (plan.cost?.note || '')}
          </p>
          {(plan.refusals || []).length > 0 && (
            <div className="alert alert--danger">
              <strong>Not yet:</strong>
              <ul>{plan.refusals.map((r) => <li key={r}>{r}</li>)}</ul>
            </div>
          )}
          {/* On a demo there is no money to protect, so trading it is the obvious
              way to start. On a real account the paper run comes first. */}
          <div className="goal-plan-cta">
            {plan.is_demo ? (
              <>
                <button className="btn btn--primary" onClick={() => start('live')}
                        disabled={busy || !plan.can_start}>
                  <Zap size={15} /> Start trading this demo
                </button>
                <button className="btn btn--ghost" onClick={() => start('shadow')}
                        disabled={busy || !plan.can_start}>
                  <Eye size={15} /> Start on paper
                </button>
              </>
            ) : (
              <button className="btn btn--primary" onClick={() => start('shadow')}
                      disabled={busy || !plan.can_start}>
                <Eye size={15} /> Start on paper
              </button>
            )}
            <button className="btn btn--ghost" onClick={cancel}>Cancel</button>
          </div>
          <p className="muted">
            {plan.is_demo
              ? 'On paper, its trades are tracked at live prices without reaching your broker. '
                + 'Trading the demo places real orders on the demo account.'
              : 'This is real money, so it starts on paper: every trade is tracked at live prices '
                + 'and managed as if real, without reaching your broker. Go live once you have '
                + 'seen how it does.'}
          </p>
        </div>
      )}
      {busy && !q && !plan && <p className="muted">{goal || !accounts ? 'Reading your account…' : 'One moment…'}</p>}
      {ask && <GoalActivateModal ask={ask} onClose={() => setAsk(null)} onDone={() => { setAsk(null); onDone() }}
                                 onChanged={(nd) => setPlan((p) => (p ? { ...p, prose: nd.prose, hash: nd.hash,
                                   plan: { ...p.plan, hard: { ...p.plan?.hard, ...nd.limits } } } : p))} />}
    </div>
  )
}

// Every limit it will work to, in the open and changeable. Amounts or percentages of the
// account. Nothing here should be a number the user first learns about from the journal.
const STYLE_OPTIONS = [{ value: 'scalp', label: 'Scalping' }, { value: 'intraday', label: 'Intraday' },
                       { value: 'swing', label: 'Swing' }, { value: 'position', label: 'Position' }]

// "all", "everything", "all instruments": no list, which is what an empty list already means.
// The server reads the same words (autopilot_plan._EVERYTHING); this only keeps the chips honest.
const EVERYTHING = /^(?:trade\s+)?(?:all|any|anything|everything|every)(?:\s+(?:of\s+them|instruments?|symbols?|markets?|assets?|available|tradable|tradeable))*$|^whatever(?:\s+is)?(?:\s+moving)?$/i
const isBan = (s) => /^(?:no|not|never|avoid|except|without)\s/i.test(s)

/** What a goal trades, one chip each. An empty list means whatever is moving. */
function InstrumentsField({ value, onChange }) {
  const items = String(value || '').split(',').map((s) => s.trim()).filter(Boolean)
  const [typed, setTyped] = useState('')
  const add = () => {
    const more = typed.split(',').map((s) => s.trim().replace(/[.!]+$/, '')).filter(Boolean)
    if (!more.length) return
    const all = more.some((s) => EVERYTHING.test(s))
    // Everything drops the list it had; a ban typed beside it ("all, no crypto") still stands.
    const kept = all ? items.filter(isBan) : items
    const added = more.filter((s) => !EVERYTHING.test(s) && (!all || isBan(s)))
    onChange([...new Set([...kept, ...added])].join(', '))
    setTyped('')
  }
  return (
    <div className="goal-instruments">
      {items.length
        ? items.map((i) => (
          <span className="goal-instrument" key={i}>
            <InstrumentFlag symbol={detectSymbol(i)} size="sm" /> {i}
            <button type="button" title={`Take ${i} off`} aria-label={`Take ${i} off`}
                    onClick={() => onChange(items.filter((x) => x !== i).join(', '))}><X size={12} strokeWidth={2.4} /></button>
          </span>
        ))
        : <span className="goal-instrument goal-instrument--any">Whatever is moving</span>}
      <span className="goal-instrument-add">
        <input value={typed} placeholder="Add: gold, EURUSD, forex, or all" aria-label="Add an instrument"
               onChange={(e) => setTyped(e.target.value)}
               onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add() } }} />
        <button type="button" className="btn btn--ghost btn--sm" disabled={!typed.trim()} onClick={add}>Add</button>
      </span>
    </div>
  )
}

export function LimitsEditor({ goalId, hard, soft, onSaved }) {
  const h = hard || {}
  const fmt = (money, pct) => (pct ? `${pct}%` : (money ?? ''))
  const initial = {
    target: fmt(h.target_money, h.target_pct),
    max_loss: fmt(h.max_loss_money, h.max_loss_pct),
    style: soft?.style || 'scalp',
    instruments: [...(h.instruments_allow || []), ...(h.allow_classes || []),
                  ...[...(h.instruments_deny || []), ...(h.deny_classes || [])].map((x) => `no ${x}`)].join(', '),
  }
  const [v, setV] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [saved, setSaved] = useState(false)
  const set = (k) => (e) => { setV({ ...v, [k]: e.target.value }); setSaved(false) }
  const dirty = Object.keys(v).some((k) => String(v[k]) !== String(initial[k]))
  // Limits set by the old defaults, or by hand earlier. They are judgement calls, so one press
  // hands them back to it; it then decides them as it trades, inside the overall limit.
  const presets = [
    h.max_risk_per_trade_pct != null && `${h.max_risk_per_trade_pct}% a trade`,
    h.max_concurrent_positions != null && `${h.max_concurrent_positions} positions at once`,
    h.daily_loss_stop_money != null && h.daily_loss_stop_money !== h.max_loss_money
      && `${Number(h.daily_loss_stop_money).toLocaleString()} a day`,
  ].filter(Boolean)
  const freeUp = async () => {
    setBusy(true); setErr('')
    try {
      const r = await api.setGoalLimits(goalId, { risk_per_trade_pct: '', max_positions: '', daily_loss: '' })
      setSaved(true)
      onSaved?.(r)
    } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }

  const save = async () => {
    setBusy(true); setErr('')
    try {
      const changes = {}
      Object.keys(v).forEach((k) => { if (String(v[k]) !== String(initial[k])) changes[k] = v[k] })
      const r = await api.setGoalLimits(goalId, changes)
      setSaved(true)
      onSaved?.(r)
    } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }

  return (
    <div className="goal-limits">
      <h4>Its terms</h4>
      <p className="muted">Change any of these. A running goal revisits its plan as soon as you save.</p>
      <div className="goal-limits-how">
        <div className="goal-limits-style">
          <span>Trading style</span>
          <Dropdown value={v.style} onChange={(next) => { setV({ ...v, style: next }); setSaved(false) }} options={STYLE_OPTIONS} />
        </div>
        <div className="goal-limits-trades">
          <span>What it trades</span>
          <InstrumentsField value={v.instruments} onChange={(next) => { setV({ ...v, instruments: next }); setSaved(false) }} />
        </div>
      </div>
      <p className="muted">Limits: an amount, or a percentage of the account.</p>
      <div className="goal-limits-grid">
        <label>Target<input value={v.target} onChange={set('target')} placeholder="e.g. 5%" /></label>
        <label>Most it can lose<input value={v.max_loss} onChange={set('max_loss')} placeholder="e.g. 5%" /></label>
      </div>
      {presets.length > 0 && (
        <div className="goal-presets">
          <span>Also fixed on this goal: {presets.join(', ')}.</span>
          <button className="btn btn--ghost btn--sm" disabled={busy} onClick={freeUp}>Leave these to its judgement</button>
        </div>
      )}
      {err && <div className="alert alert--danger">{err}</div>}
      <div className="goal-limits-cta">
        <button className="btn btn--ghost btn--sm" onClick={save} disabled={busy || !dirty}>
          {busy ? 'Saving…' : 'Save changes'}
        </button>
        {saved && !dirty && <span className="muted">Saved</span>}
      </div>
    </div>
  )
}

// How much freedom new goals get, for someone who does not want to be asked every time.
// It is the default for new goals only: a goal already set up keeps what it has, and is
// changed on its own page.
function ClearanceSetting() {
  const [v, setV] = useState(undefined)
  const [style, setStyle] = useState('scalp')
  useEffect(() => {
    api.goalClearance().then((r) => { setV(r.approval || 'ask'); setStyle(r.style || 'scalp') })
      .catch(() => setV('ask'))
  }, [])
  if (v === undefined) return null
  return (
    <div className="goal-clearance-setting">
      <span className="goal-settings-title">For new goals</span>
      <span>Approval</span>
      <Dropdown value={v} onChange={(next) => { setV(next); api.setGoalClearance(next).catch(() => {}) }}
                options={[{ value: 'ask', label: 'Ask me each time' },
                          { value: 'auto', label: 'Always fully autonomous' },
                          { value: 'confirm_all', label: 'Always approve each trade' }]} />
      <span>Trading style</span>
      <Dropdown className="goal-style-setting" value={style}
                onChange={(next) => { const was = style; setStyle(next); api.setGoalStyle(next).catch(() => setStyle(was)) }}
                options={STYLE_OPTIONS} />
    </div>
  )
}

// "Is my autopilot actually running" must be answerable without reading a server
// log, and in words a trader uses. It used to be three chips, "Desk up / Watches
// up / Watchdog up", which named our own processes rather than what they do.
function EngineLine() {
  const [w, setW] = useState(null)
  useEffect(() => { api.autopilotWorkers().then(setW).catch(() => {}) }, [])
  if (!w) return null
  const parts = [['making decisions', w.loop], ['watching prices', w.watch], ['safety checks', w.watchdog]]
  const off = parts.filter(([, s]) => !s?.running).map(([name]) => name)
  const text = !off.length
    ? 'Autopilot is running'
    : off.length === parts.length
      ? 'Autopilot is stopped right now. Goals wait until it is back.'
      : `Autopilot is partly stopped: ${off.join(' and ')} ${off.length === 1 ? 'is' : 'are'} off. Goals wait until it is back.`
  return (
    <span className={'goal-hero-fact goal-engine' + (off.length ? ' goal-engine--off' : '')}>
      <span className="goal-engine-dot" aria-hidden="true" />
      {text}
    </span>
  )
}
