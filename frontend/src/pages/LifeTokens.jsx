import { useEffect, useRef, useState } from 'react'
import { HeartPulse, Heart, Brain, Hand, Eye, RotateCcw, History, Check, Rocket, KeyRound, Infinity as InfinityIcon } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { ApiEndpoint, buildUrl } from '../components/ApiEndpoint.jsx'
import { LIFE_SHOW_EVENT } from '../components/LivePanel.jsx'
const showLifeHealth = () => window.dispatchEvent(new Event(LIFE_SHOW_EVENT))
import DashboardLayout from '../components/DashboardLayout.jsx'
import BrokerLogo from '../components/BrokerLogo.jsx'
import { confirmDialog } from '../components/AppDialog.jsx'
import * as api from '../services/api.js'
import './LifeTokens.css'

// Life Tokens: the owner gives Autopilot and the Continuum life on each account they choose, and says
// what each action and each dollar lost costs. The agents are told their state before every decision.
// Served by the free Life Tokens module; the menu shows this page only where it is installed.

const AGENT = {
  autopilot: { label: 'Autopilot', Icon: Rocket },
  continuum: { label: 'Continuum', Icon: InfinityIcon },
}
const PART_ICON = { heart: Heart, brain: Brain, arms: Hand, eyes: Eye }
const PART_LABEL = { heart: 'Heart', brain: 'Brain', arms: 'Arms', eyes: 'Eyes' }
const FIELDS = [
  ['life', 'Life tokens', 'All the life it starts with.'],
  ['death_loss_pct', 'Dies after losing (% of balance)', 'Losing this much of the balance would, on its own, take all its life.'],
  ['daily_allowance', 'Life it may spend a day', 'Past it, no new trades, analysis or goals until 00:00 UTC. 0 = no limit.'],
  ['heal_pct', 'Profit heals (%)', 'Each dollar won gives back this share of what a dollar lost costs.'],
  ['target_bonus', 'Target reached heals', 'Life given back when a goal reaches its target.'],
  ['failure_penalty', 'Failed goal costs', 'Life taken when a goal fails: it hits its loss limit, runs out of time or gives up. Stopping one yourself costs nothing.'],
  ['mistake_penalty', 'Proven mistake costs', 'It closed a trade at a loss (Autopilot by hand, the Continuum by ending its goal and closing it) and price then reached that trade\'s own take-profit before its stop-loss within 48 hours. This much life, plus the loss counted again.'],
  ['mistake_multiplier', 'Loss counted again (times)', 'On a proven mistake the loss is charged again this many times on top. 0 = only the fixed cost.'],
]
const money = (v, cur) => (v == null ? '' : `${cur === 'USD' || !cur ? '$' : ''}${Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 })}${cur && cur !== 'USD' ? ` ${cur}` : ''}`)
const tone = (pct) => (pct > 60 ? 'ok' : pct > 25 ? 'warn' : 'bad')

export default function LifeTokens() {
  const [d, setD] = useState(null)
  const [err, setErr] = useState('')
  const [pick, setPick] = useState(null)
  // Settings, or the API guide: in the address (?tab=api) so a link can open either.
  const [params, setParams] = useSearchParams()
  const view = params.get('tab') === 'api' ? 'api' : 'settings'
  const show = (v) => setParams(v === 'api' ? { tab: 'api' } : {}, { replace: true })

  const [masterBusy, setMasterBusy] = useState(false)

  const load = () => api.lifeTokens().then(setD).catch((e) => setErr(e.message))
  useEffect(() => { load() }, [])
  // One account's save comes back as its fresh view; put it in place without reloading the page.
  const onSaved = (view) => setD((x) => x && ({ ...x, accounts: x.accounts.map((acc) => (acc.account === view.account ? view : acc)) }))
  const setMaster = async (on) => {
    setMasterBusy(true); setErr('')
    try {
      const r = await api.setLifeMaster(on)
      setD((x) => x && ({ ...x, enabled: r.enabled }))
    } catch (e) { setErr(e.message) } finally { setMasterBusy(false) }
  }

  return (
    <DashboardLayout title="Life Tokens">
      <div className="settings-stack lt">
        <section className="card lt-intro">
          <HeartPulse size={22} strokeWidth={1.75} />
          <div>
            <h2 className="card-title">Give the agents something to lose</h2>
            <p className="card-sub">
              Switch it on for an account and Autopilot and the Continuum each get life there. Every action costs life, every
              dollar lost costs life, profits and reached targets give some back. When its life runs out an agent dies on that
              account: its goals stop, their positions keep their stops, and it does nothing there until you revive it. Both
              agents see their life, each body part and what they may still spend today before every decision. Accounts left
              off work exactly as before.
            </p>
            {d && !d.enabled && (
              <p className="lt-master-off">Off for every account: no account counts life, and each keeps its own setting for when you switch it back on.</p>
            )}
          </div>
          {d && (
            <div className="lt-master">
              <span>Life Tokens</span>
              <div className="pill-group" role="group" aria-label="Life Tokens on every account">
                <button type="button" className={'pill pill-opt' + (!d.enabled ? ' pill-opt--on' : '')} disabled={masterBusy} onClick={() => d.enabled && setMaster(false)}>Off</button>
                <button type="button" className={'pill pill-opt' + (d.enabled ? ' pill-opt--on' : '')} disabled={masterBusy} onClick={() => !d.enabled && setMaster(true)}>On</button>
              </div>
            </div>
          )}
        </section>

        <div className="pill-row lt-view-tabs" role="tablist" aria-label="Life Tokens">
          <button type="button" role="tab" aria-selected={view === 'settings'}
                  className={'pill-opt' + (view === 'settings' ? ' pill-opt--on' : '')} onClick={() => show('settings')}>Settings</button>
          <button type="button" role="tab" aria-selected={view === 'api'}
                  className={'pill-opt' + (view === 'api' ? ' pill-opt--on' : '')} onClick={() => show('api')}>API guide</button>
          <button type="button" className="btn btn--ghost btn--sm lt-show-health" onClick={showLifeHealth}>
            <HeartPulse size={14} /> Show agents' health
          </button>
        </div>

        {view === 'api' && <LifeApiGuide />}
        {view === 'settings' && <>
        {err && <p className="form-error">{err}</p>}
        {!d && !err && <p className="muted">Loading your accounts…</p>}
        {d && !d.accounts.length && <p className="muted">No accounts yet. Connect one on the Accounts page.</p>}
        {d && d.accounts.length > 0 && (() => {
          const cur = d.accounts.find((a) => a.account === pick) || d.accounts[0]
          return (
            <>
              <div className="lt-tabs" role="tablist" aria-label="Your accounts">
                {d.accounts.map((a) => {
                  const on = a.account === cur.account
                  const dead = a.enabled && Object.values(a.status || {}).some((x) => x && x.alive === false)
                  const word = !a.enabled || !d.enabled ? 'Off' : dead ? 'Dead' : 'On'
                  return (
                    <button key={a.account} type="button" role="tab" aria-selected={on}
                            className={'acct-chip lt-tab' + (on ? ' acct-chip--on' : '')}
                            onClick={() => setPick(a.account)}>
                      {on && <Check size={12} strokeWidth={2.5} />}
                      {a.broker && <BrokerLogo size={16} broker={a.broker} src={a.logo} />}
                      {a.account}
                      {a.real != null && <span className="acct-chip-tag">{a.real ? 'Real' : 'Demo'}</span>}
                      <span className={'lt-tab-state lt-tab-state--' + word.toLowerCase()}>{word}</span>
                    </button>
                  )
                })}
              </div>
              <AccountCard key={cur.account} a={cur} meta={d} onChanged={load} onSaved={onSaved} />
            </>
          )
        })()}
        </>}
      </div>
    </DashboardLayout>
  )
}

// The API guide, from the module's own guide.json, so the endpoints listed here are the ones it serves.
// Each link carries your key and opens as it is; Run shows the answer in place.
function LifeApiGuide() {
  const [guide, setGuide] = useState(null)
  const [apiKey, setApiKey] = useState(null)
  const [keyLoaded, setKeyLoaded] = useState(false)
  const base = window.location.origin
  useEffect(() => {
    api.moduleGuides().then((r) => setGuide((r.guides || []).find((g) => g.id === 'life-tokens') || false)).catch(() => setGuide(false))
    api.primaryKey().then((r) => setApiKey(r.api_key)).catch(() => setApiKey(null)).finally(() => setKeyLoaded(true))
  }, [])
  if (guide === null) return <p className="muted">Loading the API guide…</p>
  if (!guide) return <p className="muted">The API guide could not be read just now.</p>
  const intro = Array.isArray(guide.intro) ? guide.intro : [guide.intro].filter(Boolean)
  return (
    <>
      <div className="card"><div className="card-body">
        <h3 className="card-title">{guide.heading || 'Life Tokens API'}</h3>
        {intro.map((p, i) => <p className="card-sub" key={i}>{p}</p>)}
      </div></div>
      {keyLoaded && !apiKey && (
        <div className="guide-key-note">
          These links read with your API key, and you do not have one yet. <Link to="/settings">Create one in Settings</Link>.
        </div>
      )}
      {apiKey && (
        <div className="key-inline">
          <KeyRound size={15} strokeWidth={1.75} />
          <span>Using your active key</span>
          <code className="key-inline-val">{`${apiKey.slice(0, 12)}…${apiKey.slice(-4)}`}</code>
        </div>
      )}
      {(guide.endpoints || []).map((ep) => (
        <ApiEndpoint key={ep.id || ep.path} ep={ep} url={buildUrl(base, ep, apiKey)} base={base} apiKey={apiKey} />
      ))}
      {!!(guide.notes || []).length && (
        <div className="card"><div className="card-body">
          <h3 className="card-title">Worth knowing</h3>
          <ul className="guide-list">{guide.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
        </div></div>
      )}
    </>
  )
}

// Every change saves itself: a moment after the last keystroke, at once for a switch. A number left
// half typed (empty) waits until it is a number.
const SAVE_AFTER_MS = 700
const fromAccount = (a) => ({ enabled: a.enabled, basis_balance: a.basis_balance ?? a.balance ?? '', settings: a.settings })
const isNum = (v) => v !== '' && v != null && Number.isFinite(Number(v))
const complete = (f) => Object.values(f.settings || {}).every((s) =>
  FIELDS.every(([k]) => isNum(s[k])) && Object.values(s.costs || {}).every(isNum))

function AccountCard({ a, meta, onChanged, onSaved }) {
  const [f, setF] = useState(() => fromAccount(a))
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [saved, setSaved] = useState('')          // '', 'saving', 'saved'
  const [history, setHistory] = useState(null)
  const fRef = useRef(f)
  fRef.current = f
  const dirty = useRef(false)
  const timer = useRef(null)

  // Fresh numbers from the server, unless the owner is typing something newer.
  useEffect(() => { if (!dirty.current) setF(fromAccount(a)) }, [a])

  const flush = async () => {
    clearTimeout(timer.current); timer.current = null
    const body = fRef.current
    if (!complete(body)) return
    dirty.current = false
    setSaved('saving'); setErr('')
    try {
      const view = await api.saveLifeTokens(a.account, body)
      setSaved('saved')
      onSaved(view)
    } catch (e) { setSaved(''); setErr(e.message) }
  }
  const later = () => {
    dirty.current = true
    setSaved('')
    clearTimeout(timer.current)
    timer.current = setTimeout(flush, SAVE_AFTER_MS)
  }
  // Leaving this account (another tab, another page) saves what was still waiting.
  useEffect(() => () => { if (timer.current) flush() }, [])

  const setAgent = (agent, key, value) => {
    setF((x) => ({ ...x, settings: { ...x.settings, [agent]: { ...x.settings[agent], [key]: value } } }))
    later()
  }
  const setCost = (agent, key, value) => {
    setF((x) => ({ ...x, settings: { ...x.settings, [agent]: { ...x.settings[agent], costs: { ...x.settings[agent].costs, [key]: value } } } }))
    later()
  }
  const setBasis = (value) => { setF((x) => ({ ...x, basis_balance: value })); later() }
  const save = async (patch = {}) => {
    clearTimeout(timer.current); timer.current = null
    dirty.current = false
    setBusy(true); setErr(''); setSaved('saving')
    try {
      await api.saveLifeTokens(a.account, { ...fRef.current, ...patch })
      setSaved('saved')
      onChanged()
    } catch (e) { setSaved(''); setErr(e.message) } finally { setBusy(false) }
  }
  const toggle = async (on) => {
    if (on) {
      const ok = await confirmDialog({
        title: `Switch Life Tokens on for ${a.account}?`,
        message: 'Autopilot and the Continuum get the life set below on this account. Every action and every dollar lost '
          + 'costs life, and an agent whose life runs out dies here: its goals stop and it cannot act on this account until you revive it.',
        confirm: 'Switch it on',
      })
      if (!ok) return
    }
    setF((x) => ({ ...x, enabled: on }))
    save({ enabled: on })
  }
  const revive = async (agent) => {
    const dead = a.status?.[agent] && !a.status[agent].alive
    const ok = await confirmDialog({
      title: `${dead ? 'Revive' : 'Refill'} ${AGENT[agent].label} on ${a.account}?`,
      message: `It gets its full life back (${f.settings[agent].life}) and today's allowance unused.`
        + (dead && agent === 'continuum' ? ' Switch the Continuum on again yourself when you want it to work.' : ''),
      confirm: dead ? 'Revive' : 'Refill',
    })
    if (!ok) return
    try { await api.reviveLife(a.account, agent); onChanged() } catch (e) { setErr(e.message) }
  }
  const showHistory = async () => {
    if (history) { setHistory(null); return }
    try { setHistory((await api.lifeEvents(a.account)).events) } catch (e) { setErr(e.message) }
  }
  const basis = Number(f.basis_balance) || null

  return (
    <section className="card lt-card">
      <div className="lt-head">
        <div className="lt-acct">
          <BrokerLogo size={26} broker={a.broker} src={a.logo} />
          <div>
            <b>{a.account}</b>
            <span className="muted">{a.real ? 'Real money' : 'Demo'}{a.balance != null ? ` · balance ${money(a.balance, a.currency)}` : ''}</span>
          </div>
        </div>
        <div className="pill-group" role="group" aria-label="Life Tokens on this account">
          <button type="button" className={'pill pill-opt' + (!f.enabled ? ' pill-opt--on' : '')} disabled={busy} onClick={() => f.enabled && toggle(false)}>Off</button>
          <button type="button" className={'pill pill-opt' + (f.enabled ? ' pill-opt--on' : '')} disabled={busy} onClick={() => !f.enabled && toggle(true)}>On</button>
        </div>
      </div>

      <div className="lt-basis">
        <label className="lt-field">
          <span>Balance its money rules are measured against</span>
          <input className="input" type="number" min="0" step="any" value={f.basis_balance}
                 onChange={(e) => setBasis(e.target.value)} />
        </label>
        {a.balance != null && Number(a.balance) !== Number(f.basis_balance) && (
          <button type="button" className="btn btn--ghost btn--sm" onClick={() => setBasis(a.balance)}>
            Use today's balance ({money(a.balance, a.currency)})
          </button>
        )}
      </div>

      <div className="lt-agents">
        {Object.keys(AGENT).map((agent) => (
          <AgentPanel key={agent} agent={agent} s={f.settings[agent]} status={a.enabled ? a.status?.[agent] : null}
                      actions={meta.actions[agent]} neverRefused={meta.never_refused} basis={basis} currency={a.currency}
                      setAgent={(k, v) => setAgent(agent, k, v)} setCost={(k, v) => setCost(agent, k, v)}
                      onRevive={() => revive(agent)} />
        ))}
      </div>

      <div className="lt-save">
        <span className={'lt-saved' + (saved === 'saved' ? ' lt-saved--done' : '')} aria-live="polite">
          {saved === 'saving' ? 'Saving…' : saved === 'saved' ? <><Check size={14} /> Saved</> : 'Changes save by themselves'}
        </span>
        {a.enabled && (
          <button type="button" className="btn btn--ghost btn--sm" onClick={showHistory}>
            <History size={14} /> {history ? 'Hide' : 'Show'} what happened
          </button>
        )}
        {err && <span className="form-error">{err}</span>}
      </div>

      {history && (
        <div className="lt-history">
          {!history.length && <p className="muted">Nothing yet.</p>}
          {history.map((e, i) => (
            <div key={i} className={'lt-ev lt-ev--' + (e.amount > 0 ? 'up' : e.kind === 'death' ? 'dead' : e.kind === 'mistake' ? 'mistake' : 'down')}>
              <span className="lt-ev-who">{AGENT[e.agent]?.label}</span>
              <span className="lt-ev-what">{e.note || e.action || e.kind}</span>
              <span className="lt-ev-amt">{e.kind === 'death' ? 'died' : `${e.amount > 0 ? '+' : ''}${e.amount.toFixed(2)}`}</span>
              <span className="muted">{new Date(e.at).toLocaleString()}</span>
            </div>
          ))}
        </div>
      )}
    </section>
  )
}

function AgentPanel({ agent, s, status, actions, neverRefused, basis, currency, setAgent, setCost, onRevive }) {
  const { label, Icon } = AGENT[agent]
  const perDollar = basis && s.death_loss_pct ? Number(s.life) / (basis * Number(s.death_loss_pct) / 100) : null
  return (
    <div className="lt-agent">
      <div className="lt-agent-head">
        <Icon size={18} strokeWidth={1.75} />
        <h3>{label}</h3>
        {status && (
          <span className={'lt-state lt-state--' + (status.alive ? tone(status.health_pct) : 'dead')}>
            {status.alive ? `${status.health_pct.toFixed(0)}% alive` : 'Dead'}
          </span>
        )}
      </div>

      {status && (
        <div className="lt-health">
          <div className="lt-bar" aria-label={`Life ${status.life_left} of ${status.life_total}`}>
            <span className={'lt-bar-fill lt-bar-fill--' + tone(status.health_pct)} style={{ width: `${Math.max(0, Math.min(100, status.health_pct))}%` }} />
          </div>
          <div className="lt-numbers">
            <b>{status.life_left.toFixed(1)}</b><span className="muted"> of {status.life_total} life</span>
            {status.daily_allowance > 0 && (
              <span className="muted lt-today">· today {status.used_today.toFixed(1)} of {status.daily_allowance} spent</span>
            )}
          </div>
          <div className="lt-parts">
            {Object.entries(status.parts).map(([p, v]) => {
              const PIcon = PART_ICON[p] || Heart
              return (
                <div key={p} className="lt-part" title={`Pays for ${v.pays_for}`}>
                  <span className="lt-part-name"><PIcon size={14} /> {PART_LABEL[p] || p}</span>
                  <div className="lt-bar lt-bar--thin">
                    <span className={'lt-bar-fill lt-bar-fill--' + tone(v.health_pct)} style={{ width: `${Math.max(0, Math.min(100, v.health_pct))}%` }} />
                  </div>
                  <span className="lt-part-num">{v.left.toFixed(0)}/{v.of.toFixed(0)}</span>
                </div>
              )
            })}
          </div>
          <button type="button" className="btn btn--ghost btn--sm lt-revive" onClick={onRevive}>
            <RotateCcw size={14} /> {status.alive ? 'Refill life' : 'Revive'}
          </button>
        </div>
      )}

      <div className="lt-grid">
        {FIELDS.map(([k, name, hint]) => (
          <label key={k} className="lt-field" title={hint}>
            <span>{name}</span>
            <input className="input" type="number" min="0" step="any" value={s[k]} onChange={(e) => setAgent(k, e.target.value)} />
          </label>
        ))}
      </div>
      <p className="lt-note">
        {perDollar
          ? <>Each {money(1, currency)} lost costs <b>{perDollar.toFixed(2)}</b> life; each {money(1, currency)} won gives back {(perDollar * Number(s.heal_pct) / 100).toFixed(2)}. Losing {money(basis * Number(s.death_loss_pct) / 100, currency)} would on its own kill it.</>
          : 'Set the balance above to give money lost and won a cost in life.'}
      </p>

      <h4 className="lt-costs-title">What each action costs</h4>
      <div className="lt-costs">
        {Object.entries(actions).map(([k, v]) => {
          const PIcon = PART_ICON[v.part] || Heart
          return (
            <label key={k} className="lt-cost">
              <span className="lt-cost-what">
                <PIcon size={13} /> {v.what.charAt(0).toUpperCase() + v.what.slice(1)}
                {neverRefused.includes(k) && <em className="muted"> · never refused</em>}
              </span>
              <input className="input lt-cost-input" type="number" min="0" step="any" value={s.costs?.[k] ?? v.default}
                     onChange={(e) => setCost(k, e.target.value)} />
            </label>
          )
        })}
      </div>
    </div>
  )
}
