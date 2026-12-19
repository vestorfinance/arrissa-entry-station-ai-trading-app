import { useEffect, useRef, useState } from 'react'
import AgentLife from '../components/AgentLife.jsx'
import { Link, useSearchParams } from 'react-router-dom'
import { Infinity as InfinityIcon, Power, RefreshCw, Play, Target, HelpCircle, ListChecks, SlidersHorizontal, Clock, Plus, X, Check, Trash2, ScrollText } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import Dropdown from '../components/Dropdown.jsx'
import BrokerLogo from '../components/BrokerLogo.jsx'
import { confirmDialog, choiceDialog } from '../components/AppDialog.jsx'
import * as api from '../services/api.js'

// The Continuum Transfunctioner: the CEO of Autopilot. It sets the account's objective, hands goals to
// Autopilot, watches them, ends them and sets the next, so the account keeps working. The owner fixes
// each goal's parameters and the safety limits; switching it on is their press for every goal it makes.
// One per account, each with its own mandate, switch, limits and record: the chips at the top pick which.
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
const WEEKENDS = [{ value: 'trade', label: 'Trade on weekends' },
                  { value: 'block', label: 'Block trading on weekends' }]
const NEW_TIME = { days: ['mon', 'tue', 'wed', 'thu', 'fri'], from: '08:00', to: '12:00' }
// What each account in the row is doing, in a word: the running ones have to read as running.
const STATE_WORD = { on: 'Running', resting: 'Off duty', paused: 'Paused', waiting: 'Waiting', suspended: 'Suspended', off: 'Off' }
// "What it may trade" stays words (the server reads them), and these chips write the class
// words into it, so the common choices are a press and the next goal is held to them.
const KINDS = [['forex', 'Currencies'], ['metals', 'Metals'], ['indices', 'Indices'], ['energy', 'Energy'], ['crypto', 'Crypto']]
const KIND_WORDS = { forex: ['forex', 'fx', 'currencies', 'pairs'], metals: ['metals', 'metal'], indices: ['indices', 'index'],
                     energy: ['energy'], crypto: ['crypto', 'cryptos', 'coins'] }
const CLASS_LABEL = { fx: 'Currencies', metals: 'Metals', indices: 'Indices', energy: 'Energy', crypto: 'Crypto', other: 'Other' }
const EVERYTHING = /^(all|everything|anything|any)$/i
const partsOf = (text) => String(text || '').split(',').map((x) => x.trim()).filter(Boolean)
const kindOn = (text, k) => partsOf(text).some((p) => KIND_WORDS[k].includes(p.toLowerCase()))
const everythingOn = (text) => !KINDS.some(([k]) => kindOn(text, k))
  && !partsOf(text).some((p) => !EVERYTHING.test(p) && !/^(no|not|never|avoid|except)\b/i.test(p))
const toggleKind = (text, k) => {
  const on = kindOn(text, k)
  let parts = partsOf(text).filter((p) => !EVERYTHING.test(p))
  parts = on ? parts.filter((p) => !KIND_WORDS[k].includes(p.toLowerCase())) : [...parts, k]
  const allow = parts.filter((p) => !/^(no|not|never|avoid|except)\b/i.test(p))
  return (allow.length ? parts : ['all', ...parts]).join(', ')
}
// Everything keeps the bans ("no crypto") and drops every other choice.
const setEverything = (text) => ['all', ...partsOf(text).filter((p) => /^(no|not|never|avoid|except)\b/i.test(p))].join(', ')
const stretchText = (v) => (v ? new Date(v).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '')

export default function Continuum() {
  const [d, setD] = useState(null)
  const [f, setF] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')
  const [saved, setSaved] = useState(false)
  const [params, setParams] = useSearchParams()
  const desk = useRef(params.get('desk') || '')
  const timer = useRef(null)

  // With no account chosen yet, the first free one is filled in for the owner to save or change.
  const fill = (r) => {
    if (r.settings.account || !r.accounts?.length) return r.settings
    return { ...r.settings, account: (r.accounts.find((a) => !a.desk) || {}).account || '' }
  }
  // A whole account's view: its settings replace the form, since each account has its own.
  const show = (r) => {
    desk.current = r.id
    setD(r); setF(fill(r)); setSaved(false)
    if (params.get('desk') !== r.id) setParams({ desk: r.id }, { replace: true })
    return r
  }
  const load = (id) => api.getContinuum(id).then(show)
    .catch((e) => (id ? api.getContinuum().then(show) : Promise.reject(e))).catch((e) => setErr(e.message))
  useEffect(() => {
    load(desk.current)
    // A late answer for the account just left is dropped, never drawn over the one now shown.
    timer.current = setInterval(() => api.getContinuum(desk.current).then((r) => { if (r.id === desk.current) setD(r) }).catch(() => {}), 20000)
    return () => clearInterval(timer.current)
  }, [])

  const run = async (key, fn) => {
    setBusy(key); setErr('')
    try { const r = await fn(); setD(r); return r } catch (e) { setErr(e.message); return null } finally { setBusy('') }
  }
  const set = (k) => (v) => { setF((x) => ({ ...x, [k]: v?.target ? v.target.value : v })); setSaved(false) }
  const dirty = d && f && JSON.stringify(f) !== JSON.stringify(d.settings)
  const withZone = (x) => (x.schedule_mode === 'always' ? x : { ...x, schedule_tz: TZ })
  const save = async () => { const r = await run('save', () => api.saveContinuum(withZone(f), d.id)); if (r) { setF(r.settings); setSaved(true) } }
  const leaveUnsaved = async () => !dirty || confirmDialog({ title: 'Leave without saving?',
    message: `Your changes to the settings for ${d.settings.account || 'this account'} are not saved.`, confirm: 'Leave' })
  const pick = async (id) => {
    if (id === d?.id || busy || !(await leaveUnsaved())) return
    setErr(''); desk.current = id
    setBusy('pick'); await load(id); setBusy('')
  }
  // Every account as the chat shows it, with its broker's mark (the remembered list first, then fresh).
  // One with its own Continuum opens it; one without gets one at a press: switched off, on the default
  // mandate. A Continuum with no account yet takes the account pressed, with what is in its form.
  const [pool, setPool] = useState(() => api.peekTradableAccounts()?.accounts || [])
  useEffect(() => { api.getTradableAccounts().then((r) => setPool(r.accounts || [])).catch(() => {}) }, [])
  const mark = (n) => pool.find((a) => String(a.account_number) === String(n))
  // The row shows only the accounts it already runs; Add an account opens the list of every other.
  const accountOf = (n) => (d?.accounts || []).find((a) => a.account === String(n))
  const chips = (d?.desks || []).filter((x) => x.account).map((x) => {
    const a = accountOf(x.account) || {}
    return { account: String(x.account), real: a.real ?? x.real, broker: a.broker, logo: a.logo, desk: x }
  })
  const free = (d?.accounts || []).filter((a) => !a.desk)
  const [picking, setPicking] = useState(false)
  const addDesk = async (account) => {
    setPicking(false)
    if (busy) return
    if (!d.settings.account) {
      const r = await run('add', () => api.saveContinuum(withZone({ ...f, account }), d.id))
      if (r) show(r)
      return
    }
    if (!(await leaveUnsaved())) return
    const r = await run('add', () => api.addContinuum(account))
    if (r) show(r)
  }
  const removeDesk = async () => {
    const ok = await confirmDialog({ title: `Remove the Continuum on ${d.settings.account}?`,
      message: 'Its mandate and its record go. The goals it set stay on the Goals page.', confirm: 'Remove', danger: true })
    if (!ok) return
    const r = await run('remove', () => api.removeContinuum(d.id))
    if (r) show(r)
  }
  const times = f?.schedule_windows || []
  const setTimes = (rows) => { setF((x) => ({ ...x, schedule_windows: rows })); setSaved(false) }
  const editTime = (i, patch) => setTimes(times.map((w, k) => (k === i ? { ...w, ...patch } : w)))
  const toggleDay = (i, day) => editTime(i, { days: times[i].days.includes(day) ? times[i].days.filter((x) => x !== day)
    : DAYS.map(([v]) => v).filter((v) => v === day || times[i].days.includes(v)) })

  const acct = d?.accounts?.find((a) => a.account === (f?.account || d?.settings.account))
  const switchOn = async () => {
    if (!(f || d.settings).account) { setErr('Choose the account it runs first, under Its mandate.'); return }
    if (dirty) { const r = await run('save', () => api.saveContinuum(withZone(f), d.id)); if (!r) return; setF(r.settings) }
    const s = f || d.settings
    const real = acct?.real && s.goal_mode === 'live'
    const ok = await confirmDialog({
      title: `Switch the Continuum on for ${s.account}?`,
      message: `It will ${s.start_goals === 'auto' ? 'set up and start' : 'set up'} Autopilot goals on account ${s.account} `
        + `(${real ? 'real money' : acct?.real ? 'real account, on paper' : 'demo'}) on its own, one after another: each aims for `
        + `${s.target_pct}% and can lose at most ${s.max_loss_pct}%, ${STYLES.find((x) => x.value === s.style)?.label.toLowerCase()}, `
        + `${s.period} each, up to ${s.max_goals} at once, ${s.goal_mode === 'live' ? 'trading the account' : 'on paper'}. `
        + `It stops new goals for the day after a ${s.daily_loss_pct}% loss, and stops everything at ${s.drawdown_pct}% below its peak.`
        + (s.schedule_mode === 'weekly' ? ` It works only at the ${(s.schedule_windows || []).length === 1 ? 'time' : 'times'} you set each week, and is off duty in between.`
          : s.schedule_mode === 'stretch' ? ` It works only from ${stretchText(s.schedule_from)} to ${stretchText(s.schedule_to)}.` : '')
        + (s.schedule_mode !== 'always' ? ` When its time ends: ${AT_END.find((x) => x.value === s.schedule_end)?.label.toLowerCase()}.` : '')
        + (s.no_weekends ? ' Weekends are blocked: from Friday\'s close to Sunday\'s reopening it starts no goals and pauses the running ones.' : '')
        + (s.start_goals === 'ask' ? ' Each goal waits for your Accept and activate.' : ' Switching it on is your yes to every goal it starts.'),
      confirm: 'Switch it on', danger: !!real,
    })
    if (ok) run('on', () => api.continuumOn(d.id))
  }
  const switchOff = async () => {
    const running = (d.goals || []).filter((g) => RUNNING.includes(g.status)).length
    const choice = running
      ? await choiceDialog({ title: `Switch the Continuum on ${d.settings.account} off?`, message: `${running} of its goals ${running === 1 ? 'is' : 'are'} still running.`,
          choices: [{ value: 'leave', label: 'Leave them running', ghost: true }, { value: 'stop', label: 'Stop them too', danger: true }] })
      : (await confirmDialog({ title: `Switch the Continuum on ${d.settings.account} off?`, message: 'It stops setting goals on this account. Any others carry on.', confirm: 'Switch it off' })) && 'leave'
    if (choice) run('off', () => api.continuumOff({ stop_goals: choice === 'stop' }, d.id))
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
            {d?.enabled && st?.key === 'suspended' && <button className="btn btn--primary" disabled={!!busy} onClick={() => run('resume', () => api.continuumResume(d.id))}><Play size={15} /> Resume</button>}
            {d?.enabled && st?.key !== 'suspended' && <button className="btn btn--ghost" disabled={!!busy} onClick={() => run('check', () => api.continuumCheck(d.id))}><RefreshCw size={14} className={busy === 'check' ? 'rk-spin' : ''} /> Check now</button>}
            {d?.enabled && <button className="btn btn--ghost" disabled={!!busy} onClick={switchOff}><Power size={15} /> Switch off</button>}
            {d && <Link className="btn btn--ghost" to={`/continuum/prompt?desk=${encodeURIComponent(d.id)}`}
                        title="What this Continuum is told, and your instructions to it"><ScrollText size={14} /> Prompt</Link>}
          </div>
        </header>
        {d && (chips.length > 0 || (d.accounts || []).length > 0) && (
          <div className="ct-desks" role="tablist" aria-label="The accounts it runs">
            {chips.map((c) => {
              const on = c.desk.id === d.id
              const m = c.broker ? c : mark(c.account)
              const key = c.desk.status.key
              return (
                <button key={c.account} type="button" role="tab" aria-selected={on} disabled={!!busy && !on}
                        title={c.desk.status.words}
                        className={'acct-chip ct-desk' + (on ? ' acct-chip--on' : '') + (key === 'on' ? ' ct-desk--running' : '')}
                        onClick={() => pick(c.desk.id)}>
                  {on && <Check size={12} strokeWidth={2.5} />}
                  {m && <BrokerLogo size={16} broker={m.broker} src={m.logo} />}
                  {c.account}
                  {c.real != null && <span className="acct-chip-tag">{c.real ? 'Real' : 'Demo'}</span>}
                  <span className={'ct-desk-state ct-desk-state--' + key}>{STATE_WORD[key] || 'Off'}</span>
                </button>
              )
            })}
            <button type="button" className="acct-chip ct-desk ct-desk-add" disabled={!!busy} onClick={() => setPicking(true)}>
              <Plus size={13} strokeWidth={2.5} /> Add an account
            </button>
          </div>
        )}
        {picking && (
          <AccountPicker accounts={free} mark={mark} onPick={addDesk} onClose={() => setPicking(false)} />
        )}
        {err && <div className="alert alert--danger">{err}</div>}

        {/* Its own life on this desk's account, where Life Tokens counts there; shown when it is off too,
            because a Continuum that died is switched off. */}
        {d?.settings?.account && <AgentLife account={d.settings.account} agents={['continuum']} title="The Continuum's life on this account" />}

        {d?.enabled && (
          <section className="card ct-card">
            <div className="card-head"><Target size={18} strokeWidth={1.75} /><div><h2 className="card-title">Where it stands</h2>
              <p className="card-sub">{p.objective ? `Objective: ${p.objective}` : d.settings.objective_mode === 'user' ? 'Working to your objectives.' : 'It sets the objective on its next check.'}</p></div></div>
            <div className="card-body">
              {/* What it decided last and why, so a quiet stretch reads as a choice it made,
                  not as something stalled. */}
              {(() => {
                const last = (d.log || []).find((l) => l.kind === 'decision')
                return last ? (
                  <p className="ct-now"><span>Right now</span>{last.note} <small className="muted">{when(last.created_at)}</small></p>
                ) : null
              })()}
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
                    <span className="ct-goal-name"><strong>{g.title}</strong>{g.trades && <small className="muted">Trades {g.trades}</small>}
                      {RUNNING.includes(g.status) && g.doing && <small className="ct-goal-doing">{g.doing}</small>}</span>
                    <span className={g.realised > 0 ? 'pnl-up' : g.realised < 0 ? 'pnl-down' : 'muted'}>{money(g.realised)}</span>
                  </Link>
                ))}
                {!(d.goals || []).length && <p className="muted">No goals yet. It sets one up on its next check.</p>}
              </div>
              {d.instruments?.by_class && (
                <div className="ct-offer">
                  <span className="ct-offer-title">What it can trade on {d.settings.account}, inside your mandate</span>
                  {Object.entries(d.instruments.by_class).map(([cls, syms]) => (
                    <p key={cls}><strong>{CLASS_LABEL[cls] || cls}:</strong> {syms.join(', ')}</p>
                  ))}
                  {!Object.keys(d.instruments.by_class).length && <p>Nothing this account offers fits the mandate. Widen What it may trade.</p>}
                  {(d.instruments.not_on_this_broker || []).length > 0 && (
                    <p className="muted">Not offered by this broker: {d.instruments.not_on_this_broker.join(', ')}</p>
                  )}
                </div>
              )}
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
                starts no goals and makes no decisions; it still keeps watch on its limits. Times are your local time ({TZ}).
                With weekends blocked, from Friday's close to Sunday's reopening it starts no goals and pauses the ones running:
                no new trades, open positions keep their stops. They resume when the market reopens.</p></div></div>
            <div className="card-body">
              <div className="ct-grid">
                <Field label="It works"><Dropdown value={f.schedule_mode || 'always'} onChange={(v) => {
                  setF((x) => ({ ...x, schedule_mode: v, schedule_windows: v === 'weekly' && !(x.schedule_windows || []).length ? [NEW_TIME] : x.schedule_windows }))
                  setSaved(false)
                }} options={SCHEDULE} /></Field>
                <Field label="Weekends"><Dropdown value={f.no_weekends ? 'block' : 'trade'}
                  onChange={(v) => { setF((x) => ({ ...x, no_weekends: v === 'block' })); setSaved(false) }} options={WEEKENDS} /></Field>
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
                focus on and when to end them. Changes apply on its next check. Each account it runs has its own.</p></div></div>
            <div className="card-body">
              <div className="ct-grid">
                <Field label={d.enabled ? 'Account it runs (switch it off to change)' : 'Account it runs'}>
                  <Dropdown value={f.account} onChange={set('account')} placeholder="Choose an account" disabled={d.enabled}
                    options={(d.accounts || []).filter((a) => !a.desk || a.desk === d.id)
                      .map((a) => ({ value: a.account, label: `${a.account} · ${a.real ? 'Real' : 'Demo'}` }))} /></Field>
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
                {/* Not a <label>: a click on its text would press the first chip inside it. */}
                <div className="ct-field ct-field--wide"><span>What it may trade</span>
                  <div className="ct-kinds">
                    <button type="button" className={'pill pill-opt' + (everythingOn(f.instruments) ? ' pill-opt--on' : '')}
                            onClick={() => set('instruments')(setEverything(f.instruments))}>Everything</button>
                    {KINDS.map(([k, label]) => (
                      <button key={k} type="button" className={'pill pill-opt' + (kindOn(f.instruments, k) ? ' pill-opt--on' : '')}
                              onClick={() => set('instruments')(toggleKind(f.instruments, k))}>{label}</button>
                    ))}
                  </div>
                  <input className="input" value={f.instruments} onChange={set('instruments')} placeholder="all, or gold, EURUSD, no crypto" />
                  <p className="muted ct-kinds-note">Every goal it starts is held to this. Pick groups above, or name instruments and bans in words.</p>
                </div>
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
                {d.desks?.length > 1 && !d.enabled && (
                  <button type="button" className="btn btn--ghost btn--sm ct-remove" disabled={!!busy} onClick={removeDesk}>
                    <Trash2 size={14} /> Remove this account
                  </button>
                )}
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

// Every account the Continuum could run too, with its broker's mark. Pressing one gives it its own,
// switched off, on the default mandate.
function AccountPicker({ accounts, mark, onPick, onClose }) {
  useEffect(() => {
    const esc = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', esc)
    return () => window.removeEventListener('keydown', esc)
  }, [onClose])
  return (
    <div className="modal-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="modal ct-picker" role="dialog" aria-modal="true" aria-labelledby="ct-picker-title">
        <div className="modal-head">
          <h2 className="modal-title" id="ct-picker-title">Add an account</h2>
          <button type="button" className="btn btn--ghost btn--sm ct-picker-close" aria-label="Close" onClick={onClose}><X size={16} /></button>
        </div>
        <p className="modal-body ct-picker-sub">It gets its own mandate, limits, working time and record, and starts switched off.</p>
        {accounts.length ? (
          <div className="ct-picker-list">
            {accounts.map((a) => {
              const m = a.broker ? a : mark(a.account)
              return (
                <button key={a.account} type="button" className="ct-picker-row" onClick={() => onPick(a.account)}>
                  {m ? <BrokerLogo size={26} broker={m.broker} src={m.logo} /> : <span className="ct-picker-blank" />}
                  <span className="ct-picker-num">{a.account}</span>
                  <span className="acct-chip-tag">{a.real ? 'Real' : 'Demo'}</span>
                  <Plus size={15} className="ct-picker-plus" />
                </button>
              )
            })}
          </div>
        ) : (
          <p className="muted">Every account you have already has its own Continuum. Connect another on the{' '}
            <Link to="/accounts" onClick={onClose}>Accounts page</Link>.</p>
        )}
      </div>
    </div>
  )
}

function Field({ label, wide, children }) {
  return <label className={'ct-field' + (wide ? ' ct-field--wide' : '')}><span>{label}</span>{children}</label>
}
