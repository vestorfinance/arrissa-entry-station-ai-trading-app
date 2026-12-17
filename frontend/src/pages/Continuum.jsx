import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Infinity as InfinityIcon, Power, RefreshCw, Play, Target, HelpCircle, ListChecks, SlidersHorizontal, Clock, Plus, X } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import Dropdown from '../components/Dropdown.jsx'
import { confirmDialog, choiceDialog } from '../components/AppDialog.jsx'
import * as api from '../services/api.js'

// The Continuum Transfunctioner: the CEO of Autopilot. It sets the account's objective, hands goals to
// Autopilot, watches them, ends them and sets the next, so the account keeps working. The owner fixes
// each goal's parameters and the safety limits; switching it on is their press for every goal it makes.
const STYLES = [{ value: 'scalp', label: 'Scalping' }, { value: 'intraday', label: 'Intraday' },
                { value: 'swing', label: 'Swing' }, { value: 'position', label: 'Position' }]
const KIND = { decision: 'Decided', goal: 'Goal', stop: 'Stopped', result: 'Result', objective: 'Objective',
               limit: 'Limit', suspend: 'Suspended', stuck: 'Stalling', note: 'Note', error: 'Problem', switch: 'You',
               hours: 'Hours' }
const RUNNING = ['draft', 'proposed', 'scheduled', 'live', 'thinking', 'needs_user', 'paused']
const money = (n) => (n == null ? '-' : `${n >= 0 ? '+' : ''}${Number(n).toLocaleString(undefined, { maximumFractionDigits: 2 })}`)
const when = (iso) => new Date(iso).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })
// When it works: the owner's own wall-clock times, in the zone this browser is in.
const TZ = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' } catch { return 'UTC' } })()
const DAYS = [['mon', 'Mon'], ['tue', 'Tue'], ['wed', 'Wed'], ['thu', 'Thu'], ['fri', 'Fri'], ['sat', 'Sat'], ['sun', 'Sun']]
const SCHEDULE = [{ value: 'always', label: 'All the time' }, { value: 'weekly', label: 'At set times each week' },
                  { value: 'stretch', label: 'One stretch, from and to' }]
const AT_END = [{ value: 'finish', label: 'Let its running goals finish' },
                { value: 'stop', label: 'Stop its goals, positions stay open with their stops' },
                { value: 'close', label: 'Stop its goals and close their positions' }]
const NEW_TIME = { days: ['mon', 'tue', 'wed', 'thu', 'fri'], from: '08:00', to: '12:00' }
const stretchText = (v) => (v ? new Date(v).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '')

export default function Continuum() {
  const [d, setD] = useState(null)
  const [f, setF] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')
  const [saved, setSaved] = useState(false)
  const timer = useRef(null)

  // With no account chosen yet, the first one is filled in for the owner to save or change.
  const load = () => api.getContinuum().then((r) => {
    setD(r)
    setF((x) => x || (!r.settings.account && r.accounts?.length ? { ...r.settings, account: r.accounts[0].account } : r.settings))
  }).catch((e) => setErr(e.message))
  useEffect(() => {
    load()
    timer.current = setInterval(() => api.getContinuum().then(setD).catch(() => {}), 20000)
    return () => clearInterval(timer.current)
  }, [])

  const run = async (key, fn) => {
    setBusy(key); setErr('')
    try { const r = await fn(); setD(r); return r } catch (e) { setErr(e.message); return null } finally { setBusy('') }
  }
  const set = (k) => (v) => { setF((x) => ({ ...x, [k]: v?.target ? v.target.value : v })); setSaved(false) }
  const dirty = d && f && JSON.stringify(f) !== JSON.stringify(d.settings)
  const withZone = (x) => (x.schedule_mode === 'always' ? x : { ...x, schedule_tz: TZ })
  const save = async () => { const r = await run('save', () => api.saveContinuum(withZone(f))); if (r) { setF(r.settings); setSaved(true) } }
  const times = f?.schedule_windows || []
  const setTimes = (rows) => { setF((x) => ({ ...x, schedule_windows: rows })); setSaved(false) }
  const editTime = (i, patch) => setTimes(times.map((w, k) => (k === i ? { ...w, ...patch } : w)))
  const toggleDay = (i, day) => editTime(i, { days: times[i].days.includes(day) ? times[i].days.filter((x) => x !== day)
    : DAYS.map(([v]) => v).filter((v) => v === day || times[i].days.includes(v)) })

  const acct = d?.accounts?.find((a) => a.account === (f?.account || d?.settings.account))
  const switchOn = async () => {
    if (!(f || d.settings).account) { setErr('Choose the account it runs first, under Its mandate.'); return }
    if (dirty) { const r = await run('save', () => api.saveContinuum(withZone(f))); if (!r) return; setF(r.settings) }
    const s = f || d.settings
    const real = acct?.real && s.goal_mode === 'live'
    const ok = await confirmDialog({
      title: 'Switch the Continuum on?',
      message: `It will ${s.start_goals === 'auto' ? 'set up and start' : 'set up'} Autopilot goals on account ${s.account} `
        + `(${real ? 'real money' : acct?.real ? 'real account, on paper' : 'demo'}) on its own, one after another: each aims for `
        + `${s.target_pct}% and can lose at most ${s.max_loss_pct}%, ${STYLES.find((x) => x.value === s.style)?.label.toLowerCase()}, `
        + `${s.period} each, up to ${s.max_goals} at once, ${s.goal_mode === 'live' ? 'trading the account' : 'on paper'}. `
        + `It stops new goals for the day after a ${s.daily_loss_pct}% loss, and stops everything at ${s.drawdown_pct}% below its peak.`
        + (s.schedule_mode === 'weekly' ? ` It works only at the ${(s.schedule_windows || []).length === 1 ? 'time' : 'times'} you set each week, and is off duty in between.`
          : s.schedule_mode === 'stretch' ? ` It works only from ${stretchText(s.schedule_from)} to ${stretchText(s.schedule_to)}.` : '')
        + (s.schedule_mode !== 'always' ? ` When its time ends: ${AT_END.find((x) => x.value === s.schedule_end)?.label.toLowerCase()}.` : '')
        + (s.start_goals === 'ask' ? ' Each goal waits for your Accept and activate.' : ' Switching it on is your yes to every goal it starts.'),
      confirm: 'Switch it on', danger: !!real,
    })
    if (ok) run('on', () => api.continuumOn())
  }
  const switchOff = async () => {
    const running = (d.goals || []).filter((g) => RUNNING.includes(g.status)).length
    const choice = running
      ? await choiceDialog({ title: 'Switch the Continuum off?', message: `${running} of its goals ${running === 1 ? 'is' : 'are'} still running.`,
          choices: [{ value: 'leave', label: 'Leave them running', ghost: true }, { value: 'stop', label: 'Stop them too', danger: true }] })
      : (await confirmDialog({ title: 'Switch the Continuum off?', message: 'It stops setting goals.', confirm: 'Switch it off' })) && 'leave'
    if (choice) run('off', () => api.continuumOff({ stop_goals: choice === 'stop' }))
  }

  const st = d?.status
  const p = d?.progress || {}
  const qa = (d?.log || []).filter((l) => l.kind === 'answer').slice(0, 8)
  const activity = (d?.log || []).filter((l) => !['answer', 'question'].includes(l.kind)).slice(0, 30)
  const belowPeak = p.peak && p.equity ? ((p.peak - p.equity) / p.peak) * 100 : null
  const today = p.day_start && p.equity ? p.equity - p.day_start : null

  return (
    <DashboardLayout title="Continuum">
      <div className="settings-stack settings-stack--wide ct-page">
        <header className="card ct-hero">
          <div className="ct-hero-icon"><InfinityIcon size={30} strokeWidth={1.75} /></div>
          <div className="ct-hero-text">
            <h1>Continuum Transfunctioner</h1>
            <p>The CEO of your Autopilot. It sets the account&apos;s objective, hands goals to Autopilot, watches them,
              ends them and sets the next, so the account keeps working.</p>
            {st && <span className={'pill ct-status ct-status--' + st.key}>{st.words}</span>}
          </div>
          <div className="ct-hero-actions">
            {d && !d.enabled && <button className="btn btn--primary" disabled={!!busy} onClick={switchOn}><Power size={15} /> Switch on</button>}
            {d?.enabled && st?.key === 'suspended' && <button className="btn btn--primary" disabled={!!busy} onClick={() => run('resume', api.continuumResume)}><Play size={15} /> Resume</button>}
            {d?.enabled && st?.key !== 'suspended' && <button className="btn btn--ghost" disabled={!!busy} onClick={() => run('check', api.continuumCheck)}><RefreshCw size={14} className={busy === 'check' ? 'rk-spin' : ''} /> Check now</button>}
            {d?.enabled && <button className="btn btn--ghost" disabled={!!busy} onClick={switchOff}><Power size={15} /> Switch off</button>}
          </div>
        </header>
        {err && <div className="alert alert--danger">{err}</div>}

        {d?.enabled && (
          <section className="card ct-card">
            <div className="card-head"><Target size={18} strokeWidth={1.75} /><div><h2 className="card-title">Where it stands</h2>
              <p className="card-sub">{p.objective ? `Objective: ${p.objective}` : d.settings.objective_mode === 'user' ? 'Working to your objectives.' : 'It sets the objective on its next check.'}</p></div></div>
            <div className="card-body">
              <div className="ct-kpis">
                <div><span>Since switched on</span><b className={p.since_on > 0 ? 'pnl-up' : p.since_on < 0 ? 'pnl-down' : ''}>{money(p.since_on)}</b></div>
                <div><span>Today</span><b className={today > 0 ? 'pnl-up' : today < 0 ? 'pnl-down' : ''}>{money(today)}</b></div>
                <div><span>Below its peak</span><b>{belowPeak == null ? '-' : `${belowPeak.toFixed(1)}%`}</b></div>
                {d.working_time && !d.working_time.inside
                  ? <div><span>Works again</span><b>{d.working_time.next_at ? when(d.working_time.next_at) : '-'}</b></div>
                  : <div><span>Next check</span><b>{p.next_decision_at ? when(p.next_decision_at * 1000) : '-'}</b></div>}
              </div>
              <div className="ct-goals">
                {(d.goals || []).slice(0, 8).map((g) => (
                  <Link key={g.id} to={`/goals/${g.id}`} className="ct-goal">
                    <span className={'pill ' + (RUNNING.includes(g.status) ? 'pill--ok' : 'pill--muted')}>{g.status}</span>
                    <strong>{g.title}</strong>
                    <span className={g.realised > 0 ? 'pnl-up' : g.realised < 0 ? 'pnl-down' : 'muted'}>{money(g.realised)}</span>
                  </Link>
                ))}
                {!(d.goals || []).length && <p className="muted">No goals yet. It sets one up on its next check.</p>}
              </div>
            </div>
          </section>
        )}

        <section className="card ct-card">
          <div className="card-head"><HelpCircle size={18} strokeWidth={1.75} /><div><h2 className="card-title">The board&apos;s questions</h2>
            <p className="card-sub">So it never settles into doing nothing, it is asked about running the whole account: on a schedule,
              and whenever it sits idle, a goal ends, losses run or the drawdown grows. Its answers drive what it does next.</p></div></div>
          <div className="card-body">
            {qa.length ? qa.map((x, i) => (
              <div key={i} className="ct-qa"><p className="ct-q">{x.detail?.q}</p><p className="ct-a">{x.note}</p><span className="muted">{when(x.at)}</span></div>
            )) : <p className="muted">No questions yet. It is asked its first ones when it is switched on.</p>}
          </div>
        </section>

        {f && (
          <section className="card ct-card">
            <div className="card-head"><Clock size={18} strokeWidth={1.75} /><div><h2 className="card-title">When it works</h2>
              <p className="card-sub">All the time, only at the times you set each week, or one stretch from and to. Outside its time it
                starts no goals and makes no decisions; it still keeps watch on its limits. Times are your local time ({TZ}).</p></div></div>
            <div className="card-body">
              <div className="ct-grid">
                <Field label="It works"><Dropdown value={f.schedule_mode || 'always'} onChange={(v) => {
                  setF((x) => ({ ...x, schedule_mode: v, schedule_windows: v === 'weekly' && !(x.schedule_windows || []).length ? [NEW_TIME] : x.schedule_windows }))
                  setSaved(false)
                }} options={SCHEDULE} /></Field>
                {f.schedule_mode && f.schedule_mode !== 'always' && (
                  <Field label="When its time ends"><Dropdown value={f.schedule_end || 'finish'} onChange={set('schedule_end')} options={AT_END} /></Field>
                )}
                {f.schedule_mode === 'stretch' && (
                  <>
                    <Field label="From"><input className="input" type="datetime-local" value={f.schedule_from || ''} onChange={set('schedule_from')} /></Field>
                    <Field label="To"><input className="input" type="datetime-local" value={f.schedule_to || ''} onChange={set('schedule_to')} /></Field>
                  </>
                )}
              </div>
              {f.schedule_mode === 'weekly' && (
                <div className="ct-hours">
                  {times.map((w, i) => (
                    <div key={i} className="ct-hours-row">
                      <div className="ct-hours-days">
                        {DAYS.map(([v, label]) => (
                          <button key={v} type="button" className={'pill pill-opt' + (w.days.includes(v) ? ' pill-opt--on' : '')}
                                  onClick={() => toggleDay(i, v)}>{label}</button>
                        ))}
                      </div>
                      <div className="ct-hours-span">
                        <input className="input ct-hours-time" type="time" value={w.from} aria-label="From" onChange={(e) => editTime(i, { from: e.target.value })} />
                        <span className="muted">to</span>
                        <input className="input ct-hours-time" type="time" value={w.to} aria-label="To" onChange={(e) => editTime(i, { to: e.target.value })} />
                        {w.to && w.from && w.to <= w.from && <span className="muted ct-hours-note">{w.to === w.from ? 'all day' : 'past midnight'}</span>}
                        <button type="button" className="btn btn--ghost btn--sm ct-hours-remove" aria-label="Remove this time"
                                onClick={() => setTimes(times.filter((_x, k) => k !== i))}><X size={14} /></button>
                      </div>
                    </div>
                  ))}
                  <button type="button" className="btn btn--ghost btn--sm ct-hours-add" onClick={() => setTimes([...times, { ...NEW_TIME }])}>
                    <Plus size={14} /> Add a time
                  </button>
                </div>
              )}
              {d.working_time?.now && !dirty && <p className="muted ct-hours-now">{d.working_time.now}</p>}
              <div className="ct-save">
                <button className="btn btn--primary btn--sm" disabled={!dirty || !!busy} onClick={save}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
                {saved && !dirty && <span className="muted">Saved</span>}
              </div>
            </div>
          </section>
        )}

        {f && (
          <section className="card ct-card">
            <div className="card-head"><SlidersHorizontal size={18} strokeWidth={1.75} /><div><h2 className="card-title">Its mandate</h2>
              <p className="card-sub">What every goal it creates must use, and the limits it works inside. It decides when goals start, what they
                focus on and when to end them. Changes apply on its next check.</p></div></div>
            <div className="card-body">
              <div className="ct-grid">
                <Field label="Account it runs"><Dropdown value={f.account} onChange={set('account')} placeholder="Choose an account"
                  options={(d.accounts || []).map((a) => ({ value: a.account, label: `${a.account} · ${a.real ? 'Real' : 'Demo'}` }))} /></Field>
                <Field label="Who sets the objectives"><Dropdown value={f.objective_mode} onChange={set('objective_mode')}
                  options={[{ value: 'own', label: 'It finds its own' }, { value: 'user', label: 'It waits for mine' }]} /></Field>
                {f.objective_mode === 'user' && (
                  <Field label="Your objectives, one per line" wide>
                    <textarea className="input ct-objectives" rows={3} value={f.objectives} onChange={set('objectives')}
                              placeholder={'Grow the account 5% by Friday\nOnly trade gold during London'} />
                  </Field>
                )}
                <Field label="Target per goal (%)"><input className="input" value={f.target_pct} inputMode="decimal" onChange={set('target_pct')} /></Field>
                <Field label="Most each goal can lose (%)"><input className="input" value={f.max_loss_pct} inputMode="decimal" onChange={set('max_loss_pct')} /></Field>
                <Field label="Trading style"><Dropdown value={f.style} onChange={set('style')} options={STYLES} /></Field>
                <Field label="Each goal runs for"><input className="input" value={f.period} onChange={set('period')} placeholder="4 hours, today, 3 days" /></Field>
                <Field label="Goals at once"><input className="input" value={f.max_goals} inputMode="numeric" onChange={set('max_goals')} /></Field>
                <Field label="What it may trade"><input className="input" value={f.instruments} onChange={set('instruments')} placeholder="all, or gold, EURUSD, no crypto" /></Field>
                <Field label="Trades inside each goal"><Dropdown value={f.approval_mode} onChange={set('approval_mode')}
                  options={[{ value: 'full autonomy', label: 'Full autonomy' }, { value: 'approve each trade', label: 'Approve each trade' }]} /></Field>
                <Field label="Goals trade"><Dropdown value={f.goal_mode} onChange={set('goal_mode')}
                  options={[{ value: 'live', label: 'On the account' }, { value: 'shadow', label: 'On paper' }]} /></Field>
                <Field label="How goals start"><Dropdown value={f.start_goals} onChange={set('start_goals')}
                  options={[{ value: 'auto', label: 'It starts them itself' }, { value: 'ask', label: 'I accept each one' }]} /></Field>
                {d.telegram?.connected && <Field label="Updates"><Dropdown value={f.updates} onChange={set('updates')}
                  options={[{ value: 'telegram', label: 'Telegram and here' }, { value: 'app', label: 'Only here' }]} /></Field>}
                <Field label="Daily loss limit (%)"><input className="input" value={f.daily_loss_pct} inputMode="decimal" onChange={set('daily_loss_pct')} /></Field>
                <Field label="Stop everything at, below its peak (%)"><input className="input" value={f.drawdown_pct} inputMode="decimal" onChange={set('drawdown_pct')} /></Field>
                <Field label="Ask it questions every (hours)"><input className="input" value={f.questions_every_h} inputMode="decimal" onChange={set('questions_every_h')} /></Field>
              </div>
              <div className="ct-save">
                <button className="btn btn--primary btn--sm" disabled={!dirty || !!busy} onClick={save}>{busy === 'save' ? 'Saving…' : 'Save mandate'}</button>
                {saved && !dirty && <span className="muted">Saved</span>}
              </div>
            </div>
          </section>
        )}

        <section className="card ct-card">
          <div className="card-head"><ListChecks size={18} strokeWidth={1.75} /><div><h2 className="card-title">What it did</h2>
            <p className="card-sub">Every decision, goal, result and limit, newest first.</p></div></div>
          <div className="card-body">
            {activity.length ? activity.map((l, i) => (
              <div key={i} className={'ct-log ct-log--' + l.kind}><span className="ct-log-kind">{KIND[l.kind] || l.kind}</span><span className="ct-log-note">{l.note}</span><span className="muted ct-log-at">{when(l.at)}</span></div>
            )) : <p className="muted">Nothing yet.</p>}
          </div>
        </section>
      </div>
    </DashboardLayout>
  )
}

function Field({ label, wide, children }) {
  return <label className={'ct-field' + (wide ? ' ct-field--wide' : '')}><span>{label}</span>{children}</label>
}
