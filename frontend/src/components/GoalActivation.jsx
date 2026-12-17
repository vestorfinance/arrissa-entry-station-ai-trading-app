import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Check, ChevronDown, ChevronRight, ExternalLink, Loader2, ShieldAlert, ShieldCheck, X } from 'lucide-react'
import InstrumentFlag from './InstrumentFlag.jsx'
import Dropdown from './Dropdown.jsx'
import { detectSymbol } from '../data/flags.js'
import * as api from '../services/api.js'

// Starting a goal puts trades on an account, so it is the user's own act, like placing an
// order: they read what they are accepting here and press the button. The assistant can
// only ask for this dialog (autopilot_chat); it has no way to press it. What is accepted is
// exactly what is shown, because the plan version sent back is the one fetched for it.
const KINDS = {
  activate: { title: 'Accept and activate', press: 'Accept and activate', when: ['proposed'] },
  go_live: { title: 'Go live', press: 'Accept and go live', when: ['live', 'thinking', 'needs_user'] },
  start_now: { title: 'Start it now', press: 'Accept and start now', when: ['scheduled'] },
  resume: { title: 'Resume this goal', press: 'Accept and resume', when: ['paused'] },
  clearance: { title: 'Give it more freedom', press: 'Accept', when: ['scheduled', 'live', 'thinking', 'needs_user', 'paused'] },
  terms: { title: 'Change this goal', press: 'Accept the change', when: ['scheduled', 'live', 'thinking', 'needs_user', 'paused'] },
}

/** The access code for a Telegram bot. A bot is public, so it is locked until the code from
 *  here is entered in Telegram; only that chat can then use it. `auto` gets a code at once,
 *  for straight after connecting one. */
export function TelegramLink({ onLinked, children, auto = false }) {
  const [s, setS] = useState(null)
  const [got, setGot] = useState(null)    // {code, url, bot, minutes}
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  async function getCode() {
    setBusy(true); setErr('')
    try { setGot(await api.telegramLinkStart()) } catch (e) { setErr(e.message) } finally { setBusy(false) }
  }
  useEffect(() => {
    let live = true
    api.telegramLinkStatus().then((r) => {
      if (!live) return
      setS(r)
      if (auto && r.connected && !r.linked) getCode()
    }).catch(() => { if (live) setS(null) })
    return () => { live = false }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(() => {
    if (!got) return undefined
    const t = setInterval(() => {
      api.telegramLinkStatus().then((r) => {
        if (r.linked) { setS(r); setGot(null); onLinked?.() }
      }).catch(() => {})
    }, 2000)
    const stop = setTimeout(() => setGot(null), (got.minutes || 15) * 60 * 1000)
    return () => { clearInterval(t); clearTimeout(stop) }
  }, [got, onLinked])

  if (!s?.connected) return null
  if (s.linked) {
    return <div className="tg-link tg-link--ok"><Check size={14} strokeWidth={2.4} /> Access granted to your Telegram chat. Nobody else can use this bot.</div>
  }
  if (got) {
    return (
      <div className="tg-link tg-link--code">
        <span className="tg-link-label">Your access code</span>
        <code className="tg-link-value">{got.code}</code>
        <span>Send it to {got.bot ? `@${got.bot}` : 'your bot'} in Telegram, or open the bot and it is entered for you. It works for {got.minutes || 15} minutes, once.</span>
        <div className="tg-link-actions">
          <a className="btn btn--sm btn--primary" href={got.url} target="_blank" rel="noreferrer">
            <ExternalLink size={13} strokeWidth={2} /> Open in Telegram
          </a>
          <button type="button" className="btn btn--sm btn--ghost"
                  onClick={() => navigator.clipboard?.writeText(got.code)}>Copy code</button>
          <span className="tg-link-hint"><Loader2 size={13} className="rk-spin" strokeWidth={2} /> Waiting for it…</span>
        </div>
      </div>
    )
  }
  return (
    <div className="tg-link">
      <span>{children || 'This bot is locked. Get an access code and send it to your bot, and only your chat can use it.'}</span>
      <button type="button" className="btn btn--sm btn--primary" disabled={busy} onClick={getCode}>
        {busy ? 'Getting it…' : 'Get access code'}
      </button>
      {err && <span className="tg-link-err">{err}</span>}
    </div>
  )
}

const approvalWords = (mode, lots) => (mode === 'auto' ? 'Full autonomy, inside these limits'
  : mode === 'confirm_all' ? 'It asks you before every trade'
    : `On its own up to ${lots ?? 0.2} lots, and it asks above that`)

const STATUS = {
  proposed: 'Waiting for you', draft: 'Being set up', scheduled: 'Scheduled', live: 'Running',
  thinking: 'Running', needs_user: 'Needs you', paused: 'Paused', succeeded: 'Done',
  failed: 'Failed', aborted: 'Stopped', expired: 'Time up',
}

const money = (ccy, n, pct) => (n == null ? null
  : `${ccy || ''} ${Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`.trim()
    + (pct ? ` (${pct}%)` : ''))

const whenText = (iso) => {
  if (!iso) return 'Until you stop it'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? String(iso)
    : d.toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

// Escaped first: the objective inside it is the user's own text.
const proseHtml = (s) => String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/\n\n/g, '<br/><br/>')

function whereOrdersGo(d, mode) {
  if (mode === 'live') {
    return d.is_demo
      ? `Real orders on your demo account ${d.account}.`
      : `Real money. Real orders on account ${d.account}.`
  }
  return `On paper. Tracked at live prices, and nothing reaches your broker.${d.is_demo ? '' : ' A real-money account starts on paper.'}`
}

function instruments(l) {
  const allow = [...(l?.instruments_allow || []), ...(l?.allow_classes || [])]
  const deny = [...(l?.instruments_deny || []), ...(l?.deny_classes || [])]
  return (allow.length ? allow.join(', ') : 'Whatever is moving on the account')
    + (deny.length ? `. Never ${deny.join(', ')}` : '')
}

const amountOf = (money, pct) => (pct ? `${pct}%` : money != null ? String(money) : '')

/** What the fields start from: the plan as it stands, in the words it can be edited in. */
function formOf(d) {
  const l = d.limits || {}
  const deny = [...(l.instruments_deny || []), ...(l.deny_classes || [])]
  return {
    target: amountOf(l.target_money, l.target_pct),
    max_loss: amountOf(l.max_loss_money, l.max_loss_pct),
    // Nothing named means everything the account offers: said as All, not left blank.
    instruments: [...(l.instruments_allow || []), ...(l.allow_classes || []), ...deny.map((x) => `no ${x}`)].join(', ') || 'All',
    horizon: d.horizon_text || '',
    style: d.style || 'scalp',
    approval_mode: d.approval_mode === 'auto_below_size' ? `above ${d.approval_threshold_lots ?? 0.2}` : (d.approval_mode || 'auto'),
    updates: d.updates === 'telegram' ? 'telegram' : 'app',
  }
}

/** The money an amount comes to, to show beside what was typed. Undefined if unreadable. */
function moneyOf(raw, equity) {
  const s = String(raw ?? '').trim().replace(/[,\s]/g, '').toLowerCase()
  if (!s) return undefined
  const pct = /^(\d+(?:\.\d+)?)(?:%|percent|pct)$/.exec(s)
  if (pct) return equity ? (equity * Number(pct[1])) / 100 : null
  const amt = /^[$£€r]?(\d+(?:\.\d+)?)(k?)$/.exec(s)
  return amt ? Number(amt[1]) * (amt[2] ? 1000 : 1) : undefined
}

function MoneyHint({ value, d }) {
  const m = moneyOf(value, d?.equity)
  if (m === undefined) return <em className="goal-hint-bad">{String(value ?? '').trim() ? 'Try 500 or 2%' : 'Required'}</em>
  if (m === null) return <em>A percentage of the account</em>
  return <em>{money(d?.limits?.currency, m)}{d?.equity ? ` · ${((m / d.equity) * 100).toFixed(2).replace(/\.?0+$/, '')}% of the account` : ''}</em>
}

/** The dialog. `ask` is {goal_id, kind, mode}; `onDone` gets what happened, in words. For a goal
 *  about to start, what was suggested can be changed right here: each field saves as you leave it,
 *  and Accept saves anything still being typed first, so what starts is what is on screen. */
export default function GoalActivateModal({ ask, onClose, onDone, onChanged }) {
  const kind = KINDS[ask.kind] ? ask.kind : 'activate'
  const k = KINDS[kind]
  const editable = kind === 'activate'
  const [d, setD] = useState(null)
  const [f, setF] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [saving, setSaving] = useState(false)
  const [note, setNote] = useState('')
  const [full, setFull] = useState(false)
  const saved = useRef(null)           // the form as the server last has it
  const latest = useRef(null)          // the form right now, for saves that run later
  const queue = useRef(Promise.resolve(null))
  const current = useRef(null)         // the newest activation data

  const adopt = useCallback((nd) => {
    current.current = nd
    setD(nd)
    const fresh = formOf(nd)
    saved.current = fresh
    // What they are still typing stays; everything else takes the server's figure, so a
    // daily limit that moved with the overall limit shows where it went.
    const was = latest.current
    const next = was ? Object.fromEntries(Object.keys(fresh).map((key) => [key, was[key] !== was.__sent?.[key] ? was[key] : fresh[key]])) : fresh
    latest.current = next
    setF(next)
  }, [])

  useEffect(() => {
    let live = true
    api.goalActivation(ask.goal_id).then((r) => { if (live) adopt(r) })
      .catch((e) => { if (live) setErr(e.message) })
    return () => { live = false }
  }, [ask.goal_id, adopt])

  const set = (key, value) => {
    latest.current = { ...latest.current, [key]: value }
    setF(latest.current)
  }

  // One save at a time, in order, sending only what changed. Resolves the newest data, or null
  // if the server refused something, whose reason is then on screen.
  const save = useCallback(() => {
    queue.current = queue.current.then(async () => {
      const now = latest.current
      const sent = saved.current
      if (!now || !sent) return current.current
      const changes = {}
      for (const key of Object.keys(sent)) if (String(now[key]) !== String(sent[key])) changes[key] = now[key]
      if (!Object.keys(changes).length) { setErr(''); return current.current }
      setSaving(true)
      try {
        const saved_ = await api.setGoalLimits(ask.goal_id, changes)
        setNote((saved_?.adjusted || []).join(' '))
        const nd = await api.goalActivation(ask.goal_id)
        latest.current = { ...latest.current, __sent: now }
        adopt(nd)
        setErr('')
        onChanged?.(nd)
        return nd
      } catch (e) {
        setErr(e.message)
        return null
      } finally {
        setSaving(false)
      }
    })
    return queue.current
  }, [ask.goal_id, adopt, onChanged])

  const dirty = !!(f && saved.current && Object.keys(saved.current).some((key) => String(f[key]) !== String(saved.current[key])))
  const mode = kind === 'go_live' ? 'live' : (ask.mode || d?.recommended_mode)
  const blocking = (kind === 'activate' && d?.refusals?.[mode]) || []
  const canPress = d && k.when.includes(d.status) && (!blocking.length || dirty) && !(editable && err && !dirty)
    && (kind !== 'terms' || !!d.proposed)
  const press = d?.starts_at && kind === 'activate' ? 'Accept and schedule' : k.press
  const freedom = kind === 'clearance' && (String(ask.value) === 'auto'
    ? 'From now on it places trades by itself, without asking you first, inside these limits.'
    : `From now on it trades by itself up to ${String(ask.value).replace(/[^\d.]/g, '')} lots, and asks you above that.`)

  async function accept() {
    setBusy(true); setErr('')
    try {
      let now = d
      if (editable) {
        now = await save()
        if (!now) { setBusy(false); return }          // refused: the reason is on screen
        if ((now.refusals?.[mode] || []).length) { setBusy(false); return }
      }
      let r = {}
      if (kind === 'activate') r = await api.approveGoal(now.id, now.hash, { mode })
      else if (kind === 'go_live') r = await api.setGoalMode(now.id, 'live')
      else if (kind === 'start_now') r = await api.startGoalNow(now.id)
      else if (kind === 'clearance') r = await api.setGoalLimits(now.id, { approval_mode: ask.value })
      else if (kind === 'terms') r = await api.decideGoalProposal(now.id, true)
      else r = await api.resumeGoal(now.id)
      window.dispatchEvent(new Event('goals-changed'))
      const scheduled = r?.status === 'scheduled'
      onDone?.({
        kind, id: now.id, title: now.title,
        note: kind === 'terms'
          ? `**${now.title}** has its new terms, and it is revisiting its plan now. What it decides shows in its activity.`
          : kind === 'clearance'
          ? `**${now.title}** has more freedom from its next trade. ${freedom} You can change it back any time.`
          : scheduled
          ? `**${now.title}** is accepted and starts by itself ${whenText(r.starts_at || now.starts_at)}. ${whereOrdersGo(now, mode)} You can stop it from here or on its page.`
          : `**${now.title}** is running. ${whereOrdersGo(now, mode)} You can stop it from here or on its page.`,
      })
    } catch (e) {
      setErr(e.message); setBusy(false)
    }
  }

  const l = d?.limits
  const field = (key, label, extra = {}) => (
    <label className={'goal-field' + (extra.wide ? ' goal-field--wide' : '')}>
      <span>{label}</span>
      <input className="input" value={f[key]} placeholder={extra.placeholder} inputMode={extra.inputMode}
             disabled={busy} aria-label={label}
             onChange={(e) => set(key, e.target.value)} onBlur={save} />
      {extra.hint}
    </label>
  )
  const lots = String(f?.approval_mode || '').startsWith('above') ? String(f.approval_mode).replace(/[^\d.]/g, '') : null
  const pick = (key, value) => { set(key, value); save() }

  return (
    <div className="rk-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose() }}>
      <div className="rk-modal goal-activate" role="dialog" aria-modal="true" aria-label={k.title}>
        <div className="rk-head">
          {blocking.length ? <ShieldAlert size={17} strokeWidth={1.9} /> : <ShieldCheck size={17} strokeWidth={1.9} />}
          <div className="rk-head-main">
            <h3 className="rk-title">{k.title}</h3>
            <p className="rk-sub">
              <InstrumentFlag symbol={detectSymbol(d?.title || ask.title)} size="sm" />
              {d?.title || ask.title || 'This goal'}
            </p>
          </div>
          <button className="rk-x" onClick={onClose} disabled={busy} title="Cancel"><X size={16} strokeWidth={2} /></button>
        </div>

        <div className="rk-body">
          {err && <div className="rk-issue"><b>Check this</b><span>{err}</span></div>}
          {!d && !err && (
            <p className="rk-msg rk-msg--wait"><Loader2 size={13} className="rk-spin" strokeWidth={2} /> Reading the plan…</p>
          )}
          {d && !k.when.includes(d.status) && (
            <div className="rk-issue rk-issue--warn">
              <b>Nothing to accept</b><span>This goal is {(STATUS[d.status] || d.status).toLowerCase()}.</span>
            </div>
          )}
          {blocking.filter(() => !dirty).map((t) => <div key={t} className="rk-issue"><b>It cannot start yet</b><span>{t}</span></div>)}
          {d && (
            <>
              <div className={'goal-where' + (mode === 'live' && !d.is_demo ? ' goal-where--real' : '')}>
                {kind === 'terms' ? 'This gives it more room, so it is yours to accept. It revisits its plan straight after.' : (freedom || whereOrdersGo(d, mode))}
              </div>
              {kind === 'terms' && (d.proposed
                ? <ul className="goal-change-list">{(d.proposed.diff || []).map((t) => <li key={t}>{t}</li>)}</ul>
                : <div className="rk-issue rk-issue--warn"><b>Nothing to accept</b><span>This change has already been decided.</span></div>)}
              {editable && f ? (
                <>
                  <div className="rk-outcome">
                    <label className="rk-out rk-out--loss goal-amt-box">
                      <i>The most it can lose</i>
                      <input className="goal-amt" value={f.max_loss} disabled={busy} aria-label="The most it can lose"
                             onChange={(e) => set('max_loss', e.target.value)} onBlur={save} />
                      <MoneyHint value={f.max_loss} d={d} />
                    </label>
                    <label className="rk-out rk-out--win goal-amt-box">
                      <i>Target</i>
                      <input className="goal-amt" value={f.target} placeholder="e.g. 2%" disabled={busy} aria-label="Target"
                             onChange={(e) => set('target', e.target.value)} onBlur={save} />
                      <MoneyHint value={f.target} d={d} />
                    </label>
                  </div>
                  <div className="goal-fields">
                    {field('instruments', 'Trades', { wide: true, placeholder: 'All, or BTCUSD, gold, no crypto' })}
                    {field('horizon', 'Period', { placeholder: 'today, 3 days, this week',
                                                  hint: <em>Until {whenText(d.ends)}</em> })}
                    <div className="goal-field">
                      <span>Style</span>
                      <Dropdown value={f.style} disabled={busy} onChange={(v) => pick('style', v)}
                                options={[{ value: 'scalp', label: 'Scalping' }, { value: 'intraday', label: 'Intraday' },
                                          { value: 'swing', label: 'Swing' }, { value: 'position', label: 'Position' }]} />
                    </div>
                    <div className="goal-field">
                      <span>Approval</span>
                      <Dropdown value={lots ? 'below' : f.approval_mode} disabled={busy}
                                onChange={(v) => pick('approval_mode', v === 'below' ? `above ${d.approval_threshold_lots ?? 0.2}` : v)}
                                options={[{ value: 'auto', label: 'Full autonomy' }, { value: 'confirm_all', label: 'Approve each trade' },
                                          { value: 'below', label: 'Ask above a size' }]} />
                    </div>
                    {lots !== null && (
                      <label className="goal-field">
                        <span>Ask above (lots)</span>
                        <input className="input" value={lots} inputMode="decimal" disabled={busy} aria-label="Ask above how many lots"
                               onChange={(e) => set('approval_mode', `above ${e.target.value}`)} onBlur={save} />
                      </label>
                    )}
                    {d.telegram?.connected && (
                      <div className="goal-field">
                        <span>Updates</span>
                        <Dropdown value={f.updates} disabled={busy} onChange={(v) => pick('updates', v)}
                                  options={[{ value: 'telegram', label: 'Telegram and here' }, { value: 'app', label: 'Only here' }]} />
                      </div>
                    )}
                  </div>
                  <p className="goal-saving" aria-live="polite">
                    {saving ? 'Saving…' : note || 'Change anything above. It saves as you go. How much each trade risks, and how many it holds, it decides as it trades.'}
                  </p>
                </>
              ) : (
                <>
                  <div className="rk-outcome">
                    <div className="rk-out rk-out--loss"><i>The most it can lose</i><b>{money(l?.currency, l?.max_loss_money, l?.max_loss_pct) || '-'}</b></div>
                    <div className="rk-out rk-out--win"><i>Target</i><b>{money(l?.currency, l?.target_money, l?.target_pct) || 'None set'}</b></div>
                  </div>
                  <dl className="goal-terms">
                    <div><dt>Trades</dt><dd>{instruments(l)}</dd></div>
                    {d.starts_at && <div><dt>Starts</dt><dd>{whenText(d.starts_at)}</dd></div>}
                    <div><dt>Until</dt><dd>{whenText(d.ends)}</dd></div>
                    <div><dt>Updates</dt><dd>{d.updates === 'telegram' ? 'On Telegram and here' : 'Here in the app'}</dd></div>
                    {l?.max_concurrent_positions != null && <div><dt>Positions at once</dt><dd>{l.max_concurrent_positions}</dd></div>}
                    {l?.max_risk_per_trade_pct != null && <div><dt>Risk per trade</dt><dd>{l.max_risk_per_trade_pct}%</dd></div>}
                  </dl>
                </>
              )}
              {d.credits_per_day != null && editable && (
                <p className="goal-saving">About {Number(d.credits_per_day).toLocaleString()} credits a day.</p>
              )}
              {d.updates === 'telegram' && d.telegram && !d.telegram.linked && (
                <TelegramLink onLinked={() => api.goalActivation(ask.goal_id).then(adopt).catch(() => {})}>
                  Your bot is locked. Enter its access code first, or updates and approvals stay here in the app.
                </TelegramLink>
              )}
              {(d.reality || []).map((t) => (
                <div key={t} className="rk-issue rk-issue--warn"><b>Worth knowing</b><span>{t}</span></div>
              ))}
              {kind !== 'clearance' && kind !== 'terms' && (
                <p className="rk-hint goal-activate-note">
                  {d.approval_mode === 'auto'
                    ? 'Once accepted it opens, manages and closes trades by itself inside these limits until the goal ends. You can stop it at any time.'
                    : 'Once accepted it manages the goal by itself inside these limits and asks you when a trade needs your yes. You can stop it at any time.'}
                </p>
              )}
              <button type="button" className="prompt-disclose goal-activate-more" onClick={() => setFull((v) => !v)}>
                {full ? <ChevronDown size={15} /> : <ChevronRight size={15} />} Read the full plan
              </button>
              {full && <div className="goal-prose goal-activate-prose" dangerouslySetInnerHTML={{ __html: proseHtml(d.prose) }} />}
            </>
          )}
        </div>

        <div className="rk-foot">
          <button className="btn btn--ghost" onClick={onClose} disabled={busy}>Cancel</button>
          <div className="rk-foot-right">
            <button className="btn btn--primary" disabled={!canPress || busy} onClick={accept}>
              {busy ? 'Working…' : press}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

/** What stays in the chat: the goal, whether it is waiting, and the way back to the dialog. */
export function GoalCard({ ask, tick = 0, onOpen }) {
  const [d, setD] = useState(null)
  const [gone, setGone] = useState(false)
  useEffect(() => {
    let live = true
    api.goalActivation(ask.goal_id).then((r) => { if (live) { setD(r); setGone(false) } })
      .catch(() => { if (live) setGone(true) })
    return () => { live = false }
  }, [ask.goal_id, tick])

  if (gone) return <p className="muted goal-card-gone">This goal was replaced or removed.</p>
  if (!d) return null
  const k = KINDS[ask.kind] || KINDS.activate
  const waiting = k.when.includes(d.status) && (ask.kind !== 'terms' || !!d.proposed)
  const l = d.limits
  return (
    <div className="trade-card goal-start-card">
      <div className="trade-card-head">
        <InstrumentFlag symbol={detectSymbol(d.title)} />
        <span className="trade-card-sym goal-start-title">{d.title}</span>
        <span className={'pill ' + (['live', 'thinking'].includes(d.status) ? 'pill--ok' : d.status === 'proposed' ? 'pill--warn' : 'pill--muted')}>
          {STATUS[d.status] || d.status}
        </span>
      </div>
      <div className="trade-card-levels">
        <div className="trade-card-lvl"><span>Target</span><b>{money(l?.currency, l?.target_money) || 'None set'}</b></div>
        <div className="trade-card-lvl"><span>Most it can lose</span><b>{money(l?.currency, l?.max_loss_money) || '-'}</b></div>
        <div className="trade-card-lvl"><span>Until</span><b>{whenText(d.ends)}</b></div>
      </div>
      {waiting
        ? <button className="btn btn--primary trade-card-btn" onClick={() => onOpen?.(ask)}>{k.press}</button>
        : <Link className="btn btn--ghost trade-card-btn" to={`/goals/${d.id}`}>Open this goal</Link>}
    </div>
  )
}

/** The prompt a turn asked for, if any: how much freedom a goal gets, and where it reports. */
export function promptIn(actions) {
  let found = null
  for (const a of actions || []) if (a?.result?.prompt?.args) found = a.result.prompt
  return found
}

const FREEDOM = [
  { value: 'full autonomy', label: 'Full autonomy', sub: 'It trades by itself, inside its limits.' },
  { value: 'approve each trade', label: 'Approve each trade', sub: 'It asks you before every trade.' },
]
const STYLES = [
  { value: 'scalp', label: 'Scalping', sub: 'Quick trades, minutes to about an hour.' },
  { value: 'intraday', label: 'Intraday', sub: 'Trades held for hours, closed by the end of the day.' },
  { value: 'swing', label: 'Swing', sub: 'Trades held for days.' },
  { value: 'position', label: 'Position', sub: 'Trades held for days to weeks.' },
]
const WHERE = [
  { value: 'telegram', label: 'On Telegram', sub: 'Updates and approvals on your bot, and here.' },
  { value: 'only here', label: 'Only here', sub: 'Updates and approvals in this app.' },
]

function Choice({ label, options, value, onChange }) {
  return (
    <fieldset className="goal-choice">
      <legend>{label}</legend>
      <div className="goal-choice-row">
        {options.map((o) => (
          <button type="button" key={o.value} aria-pressed={value === o.value}
                  className={'goal-choice-opt' + (value === o.value ? ' is-on' : '')}
                  onClick={() => onChange(o.value)}>
            <strong>{o.label}</strong>
            <span>{o.sub}</span>
          </button>
        ))}
      </div>
    </fieldset>
  )
}

/** The questions a goal cannot be set up without, drawn by the app and not worded by a model,
 *  which is what made them plain text the day it wrote them differently. Each starts on a
 *  default (full autonomy, Telegram and here, 24 hours), so Continue works at once and anything
 *  can still be changed. Continue sets the goal up directly; starting it is still Accept and activate. */
export function GoalSetupPrompt({ prompt, onClose, onDone }) {
  const [freedom, setFreedom] = useState(prompt.args?.approval_mode || 'full autonomy')
  const [where, setWhere] = useState(prompt.args?.updates || 'telegram')
  const usual = prompt.default_style || 'scalp'
  const [style, setStyle] = useState(prompt.args?.style || usual)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const a = prompt.args || {}
  const [target, setTarget] = useState(a.target || '')
  const [maxLoss, setMaxLoss] = useState(a.max_loss || '')
  const [period, setPeriod] = useState(a.horizon || '24 hours')
  const ready = (!prompt.ask_approval || freedom) && (!prompt.ask_updates || where)
    && target.trim() && maxLoss.trim() && period.trim()

  async function go() {
    setBusy(true); setErr('')
    try {
      const r = await api.goalSetup({ args: { ...a, target: target.trim(), max_loss: maxLoss.trim(), horizon: period.trim(), style },
                                      approval_mode: freedom, updates: where })
      if (!r.activation) { setErr(r.cannot_start_because?.join(' ') || r.next || 'It could not be set up.'); setBusy(false); return }
      onDone?.(r, { freedom, where })
    } catch (e) {
      setErr(e.message); setBusy(false)
    }
  }

  return (
    <div className="rk-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget && !busy) onClose() }}>
      <div className="rk-modal goal-activate" role="dialog" aria-modal="true" aria-label="How should this goal run?">
        <div className="rk-head">
          <ShieldCheck size={17} strokeWidth={1.9} />
          <div className="rk-head-main">
            <h3 className="rk-title">How should this goal run?</h3>
            <p className="rk-sub">
              <InstrumentFlag symbol={detectSymbol(a.title || a.objective)} size="sm" />
              {a.title || a.objective}
            </p>
          </div>
          <button className="rk-x" onClick={onClose} disabled={busy} title="Cancel"><X size={16} strokeWidth={2} /></button>
        </div>
        <div className="rk-body">
          {err && <div className="rk-issue"><b>That did not work</b><span>{err}</span></div>}
          <div className="goal-fields goal-fields--three">
            <label className="goal-field"><span>Target</span>
              <input className="input" value={target} placeholder="e.g. 2%" disabled={busy} aria-label="Target"
                     onChange={(e) => setTarget(e.target.value)} /></label>
            <label className="goal-field"><span>The most it can lose</span>
              <input className="input" value={maxLoss} placeholder="e.g. 1%" disabled={busy} aria-label="The most it can lose"
                     onChange={(e) => setMaxLoss(e.target.value)} /></label>
            <label className="goal-field"><span>Period</span>
              <input className="input" value={period} placeholder="24 hours" disabled={busy} aria-label="Period"
                     onChange={(e) => setPeriod(e.target.value)} /></label>
          </div>
          <Choice label="Which trading style should it use?" value={style} onChange={setStyle}
                  options={STYLES.map((o) => (o.value === usual ? { ...o, sub: `${o.sub} Your default.` } : o))} />
          {prompt.ask_approval && <Choice label="How much freedom should it have?" options={FREEDOM} value={freedom} onChange={setFreedom} />}
          {prompt.ask_updates && <Choice label="Where should it update you and ask for approvals?" options={WHERE} value={where} onChange={setWhere} />}
        </div>
        <div className="rk-foot">
          <button className="btn btn--ghost" onClick={onClose} disabled={busy}>Cancel</button>
          <div className="rk-foot-right">
            <button className="btn btn--primary" disabled={!ready || busy} onClick={go}>{busy ? 'Setting it up…' : 'Continue'}</button>
          </div>
        </div>
      </div>
    </div>
  )
}

/** The way back to that prompt, if it was closed. */
export function GoalPromptCard({ prompt, onOpen }) {
  const a = prompt.args || {}
  return (
    <div className="trade-card goal-start-card">
      <div className="trade-card-head">
        <InstrumentFlag symbol={detectSymbol(a.title || a.objective)} />
        <span className="trade-card-sym goal-start-title">{a.title || a.objective}</span>
        <span className="pill pill--warn">Waiting for you</span>
      </div>
      <button className="btn btn--primary trade-card-btn" onClick={() => onOpen?.(prompt)}>Choose how it runs</button>
    </div>
  )
}

/** The goals a turn asked to start, one card each. */
export function asksIn(actions) {
  const byGoal = new Map()
  for (const a of actions || []) {
    const ask = a?.result?.activation
    if (ask?.goal_id) byGoal.set(ask.goal_id, ask)
  }
  return [...byGoal.values()]
}
