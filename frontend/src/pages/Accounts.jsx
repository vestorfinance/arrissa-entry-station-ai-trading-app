import { useEffect, useState, useCallback } from 'react'
import { confirmDialog } from '../components/AppDialog.jsx'
import { Link } from 'react-router-dom'
import { Wallet, Plug, Plus, Trash2, ShieldCheck, AlertTriangle, CheckCircle2, ExternalLink} from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import * as api from '../services/api.js'
import { backdrop } from '../services/backdrop.js'
import BrokerLogo, { useBrokers } from '../components/BrokerLogo.jsx'
import Loader from '../components/Loader.jsx'

export default function Accounts() {
  // The accounts as they were last time, at once; refreshed straight after.
  const [data, setData] = useState(() => api.peekAllAccounts())
  const [msg, setMsg] = useState(null)
  const [risk, setRisk] = useState(null)

  const load = useCallback(async () => {
    try {
      setData(await api.getAllAccounts())
    } catch (err) {
      setMsg({ type: 'danger', text: err.message })
    }
  }, [])
  useEffect(() => {
    load()
    const t = setInterval(load, 12000)   // new accounts / balances refresh in
    return () => clearInterval(t)
  }, [load])
  useEffect(() => { api.getRiskSettings().then(setRisk).catch(() => setRisk(null)) }, [])

  // Back from "Sign in with Exness": the server put the outcome in the address.
  // Shown once, then taken out of the address so a reload does not repeat it.
  useEffect(() => {
    const q = new URLSearchParams(window.location.search)
    const kind = q.get('exness_api')
    if (!kind) return
    setMsg({ type: kind === 'ok' ? 'ok' : 'danger', text: q.get('msg') || 'Exness sign-in finished.' })
    q.delete('exness_api'); q.delete('msg')
    const rest = q.toString()
    window.history.replaceState(null, '', window.location.pathname + (rest ? `?${rest}` : ''))
  }, [])

  // Nudge: they have accounts but haven't configured any risk parameters yet.
  // Counted across whatever brokers are installed, through the canonical
  // `accounts` key every broker returns, naming them one by one here is how
  // this line kept needing an edit per broker.
  const hasAccounts = (data?.brokers || []).some(
    (bid) => (data?.[bid]?.accounts || []).some((a) => !a.is_archived))
  const hasRisk = !!(risk && (risk.profile || (risk.accounts || []).length))
  const showNudge = hasAccounts && risk !== null && !hasRisk

  // The server resolves which broker is active (the only installed one, when
  // there is only one). Defaulting to a broker name here would be a guess that
  // is wrong on any instance without that module installed.
  const active = data?.active || { broker: null, account: null }
  const isActive = (broker, acc) =>
    active.broker === broker && String(active.account) === String(acc)
  // The active account's own mark and broker: an MT5 account at FxPro is not Exness,
  // although the same module carries both.
  const activeRow = (data?.[active.broker]?.accounts || [])
    .find((a) => String(a.account_number) === String(active.account))
  const activeConn = (data?.[active.broker]?.connections || [])
    .find((c) => String(c.account) === String(active.account))

  async function makeActive(broker, account) {
    setMsg(null)
    try {
      await api.setActiveAccountUnified(broker, account)
      setMsg({ type: 'ok', text: `Active account switched to ${broker} · ${account}` })
      load()
    } catch (err) {
      setMsg({ type: 'danger', text: err.message })
    }
  }

  return (
    <DashboardLayout title="Accounts">
      <div className="settings-stack">
        <section className="card">
          <div className="card-head">
            <Wallet size={18} strokeWidth={1.75} />
            <div>
              <h2 className="card-title">Account management</h2>
              <p className="card-sub">
                All your trading accounts across brokers. The <strong>active</strong> account
                decides which broker protocol the app uses everywhere, trading, charts,
                market data and live streaming.
              </p>
            </div>
          </div>
          <div className="card-body">
            {msg && <div className={`alert alert--${msg.type === 'ok' ? 'ok' : 'danger'}`}>{msg.text}</div>}
            <div className="conn-status">
              <span className="pill pill--ok">Active</span>
              {active.account ? (
                <span className="muted">
                  <BrokerBadge broker={active.broker} src={activeRow?.logo}
                               name={activeConn?.broker_name} /> · {active.account}
                </span>
              ) : (
                <span className="muted">No active account yet, connect one below.</span>
              )}
            </div>
          </div>
        </section>

        {showNudge && (
          <div className="risk-nudge">
            <div className="risk-nudge-main">
              {/* The icon belongs ON the heading's line, not centred against the
                  whole two-line block: it labels the heading, not the card. */}
              <div className="risk-nudge-title">
                <span className="risk-nudge-icon"><ShieldCheck size={18} strokeWidth={1.9} /></span>
                Set your risk parameters
              </div>
              <div className="risk-nudge-sub">
                You've added accounts: now set how much to risk per trade, your reward:risk, daily/weekly/monthly
                drawdown limits and trading hours. Until you do, trades default to 2% risk.
              </div>
            </div>
            <Link className="btn btn--primary" to="/risk-settings">Set risk parameters</Link>
          </div>
        )}


        {/* The MetaTrader Gateway reaches any MT5 broker, Exness included,
            over the terminal protocol, so it is listed like any other broker
            and appears only when the server says it is installed. */}
        {data === null && <Loader label="Loading your accounts" />}

        {(data?.brokers || []).includes('metatrader') && (
          <MetaTraderSection
            data={data} isActive={isActive}
            onActive={makeActive} onChange={load} setMsg={setMsg}
          />
        )}

        {/* Exness's own Trader API, a module like the rest. */}
        {(data?.brokers || []).includes('exness-api') && (
          <ExnessApiSection
            data={data} isActive={isActive}
            onActive={makeActive} onChange={load} setMsg={setMsg}
          />
        )}

        {/* Same rule: TradeLocker is a module, so its card appears only when
            the server says that broker is actually installed. */}
        {data !== null && (data?.brokers || ['tradelocker']).includes('tradelocker') && (
          <TradeLockerSection
            data={data} isActive={isActive}
            onActive={makeActive} onChange={load} setMsg={setMsg}
          />
        )}
      </div>
    </DashboardLayout>
  )
}

/**
 * "This account is available to the app."
 *
 * Distinct from ACTIVE, and the distinction is the point: available is "you may
 * use this one", active is "use this one now". Someone with five accounts at a
 * broker should be able to keep four of them out of reach of software that
 * places trades.
 *
 * `available === null` means never chosen, everything is ticked, because a user
 * who has not opened this page has not opted out of anything.
 */
function AvailableToggle({ account, available, allAccounts, onChange }) {
  const list = available === null || available === undefined ? null : available.map(String)
  const on = list === null || list.includes(String(account))
  const [busy, setBusy] = useState(false)

  async function toggle() {
    setBusy(true)
    try {
      // From "never chosen" everything is available, so the FIRST untick means
      // "all of them except this one", the user is removing one account, not
      // selecting one. Starting from an empty list would silently switch off
      // every other account they own.
      const base = list === null ? allAccounts.map(String) : list
      const next = on ? base.filter((a) => a !== String(account))
                      : [...base, String(account)]
      await onChange(next)
    } finally { setBusy(false) }
  }

  return (
    <label className={'avail' + (on ? ' avail--on' : '')} title={
      on ? 'Available to this app, untick to keep it out of reach'
         : 'Not available to this app'}>
      <input type="checkbox" checked={on} disabled={busy} onChange={toggle} />
      <span>Available</span>
    </label>
  )
}

function BrokerBadge({ broker, src, name }) {
  // The name comes from the broker module, not from a map in here, core has no
  // business knowing that "tradelocker" is spelled "TradeLocker". An account's own
  // broker name and mark win when it has them (an MT5 account at any broker).
  const b = useBrokers().find((x) => x.id === broker)
  return (
    <span className={`pill pill--broker pill--${broker}`}>
      <BrokerLogo broker={broker} src={src} size={16} />
      {name || b?.name || broker}
    </span>
  )
}

// ── MetaTrader Gateway ──────────────────────────────────────────────────────────
/**
 * Any MT5 broker, over the terminal protocol.
 *
 * The form asks for four things because the protocol does: which gateway, which
 * trade server, the account number and its password. The server matters more
 * than it looks, the right password on the wrong server is indistinguishable
 * from a wrong password, because the server is the only thing that knows the
 * account exists. So it is a picker over what the broker actually offers, never
 * a free-text field.
 */
function MetaTraderSection({ data, isActive, onActive, onChange, setMsg }) {
  const mt = data?.metatrader || {}
  const accounts = mt.connections || []
  const brokers = mt.brokers || []
  const [show, setShow] = useState(false)
  const [form, setForm] = useState({ broker: '', account: '', password: '', server: '', read_only: false })
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [checking, setChecking] = useState(null)

  const picked = brokers.find((b) => b.code === form.broker)
  const servers = picked?.servers || []
  // The free Exness MT5 Gateway reaches Exness and nothing else; other brokers
  // appear here only when the paid MT5 Gateway add-on is installed. So the card
  // says "any broker" only when it can actually connect one.
  const anyBroker = brokers.some((b) => b.code !== 'exness')

  function open() {
    const first = brokers[0]
    setForm({
      broker: first?.code || '', account: '', password: '',
      server: first?.default_server || '', read_only: false,
    })
    setErr(''); setShow(true)
  }

  function pickBroker(code) {
    const b = brokers.find((x) => x.code === code)
    // Changing broker must move the server with it: a server name from the
    // previous broker is guaranteed wrong and would fail as "bad password".
    setForm((f) => ({ ...f, broker: code, server: b?.default_server || '' }))
  }

  async function doConnect(e) {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const r = await api.metatraderConnect(form)
      setShow(false)
      setMsg({ type: 'ok', text: `${r.broker_name} account ${r.account} connected` })
      onChange()
    } catch (e2) { setErr(e2.message) } finally { setBusy(false) }
  }

  async function verify(account) {
    setChecking(account); setMsg(null)
    try {
      const r = await api.metatraderVerify(account)
      setMsg(r.ok
        ? { type: 'ok', text: `Account ${account} is connected: ${r.symbol_count} instruments` }
        : { type: 'danger', text: `Account ${account}: ${r.error}` })
      onChange()
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }) } finally { setChecking(null) }
  }

  async function disconnect(account) {
    if (!await confirmDialog({ title: 'Disconnect this account?',
                               message: `MetaTrader account ${account} is disconnected and its stored password is deleted.`,
                               confirm: 'Disconnect', danger: true })) return
    try {
      await api.metatraderDisconnect(account)
      setMsg({ type: 'ok', text: `Account ${account} disconnected` })
      onChange()
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }) }
  }

  return (
    <section className="card">
      <div className="card-head">
        <BrokerLogo broker="metatrader" src={anyBroker ? mt.mt5_logo : undefined} size={26} />
        <div>
          <h2 className="card-title">{anyBroker ? 'MT5 Gateway' : 'Exness MT5 Gateway'}</h2>
          <p className="card-sub">
            {anyBroker
              ? 'Connect a MetaTrader 5 account at any broker you have added. '
              : 'Connect your Exness MT5 account directly. '}
            No browser, no app to install; charts and prices stream live.
          </p>
        </div>
      </div>
      <div className="card-body">
        <div className="conn-status">
          <span className={`pill ${accounts.length ? 'pill--ok' : 'pill--warn'}`}>
            {accounts.length
              ? `${accounts.length} account${accounts.length > 1 ? 's' : ''}`
              : 'Not connected'}
          </span>
          <span className="conn-actions">
            <button className="btn btn--primary btn--sm" onClick={open} disabled={!brokers.length}>
              <Plus size={15} strokeWidth={2} /> {anyBroker ? 'Connect MetaTrader' : 'Connect Exness MT5'}
            </button>
          </span>
        </div>

        {!brokers.length && (
          <p className="muted">
            No MT5 brokers in the catalogue yet. An operator adds one from a captured
            web-terminal session: no code change needed.
          </p>
        )}

        <div className="key-list">
          {accounts.map((a) => (
            <div className={`key-row acct-row ${isActive('metatrader', a.account) ? 'acct-row--on' : ''}`}
                 key={a.account}>
              <BrokerLogo broker="metatrader" src={a.logo} size={30} />
              <div className="key-row-main">
                <span className="key-name">Account {a.account}</span>
                <span className="key-masked">
                  {[a.broker_name, a.server, a.currency].filter(Boolean).join(' · ')}
                </span>
                {a.status !== 'active' && a.last_error && (
                  <span className="key-masked">{a.last_error}</span>
                )}
              </div>
              <span className="acct-row-side">
                <AvailableToggle account={a.account} available={mt.available}
                  allAccounts={accounts.map((x) => x.account)}
                  onChange={async (next) => {
                    await api.setAvailableAccounts('metatrader', next); onChange()
                  }} />
                {isActive('metatrader', a.account) ? (
                  <span className="pill pill--ok"><CheckCircle2 size={13} strokeWidth={2} /> Active</span>
                ) : (
                  <button className="btn btn--ghost btn--sm"
                          onClick={() => onActive('metatrader', a.account)}>Set active</button>
                )}
                {/* An investor password reads everything and can place nothing.
                    Saying so here is cheaper than a rejected order later. */}
                {a.read_only && <span className="pill">Read-only</span>}
                <span className={`pill ${a.is_real ? 'pill--warn' : ''}`}>
                  {a.is_real ? 'Live' : 'Demo'}
                </span>
                {a.live && <span className="pill pill--ok">Streaming</span>}
                <button className="btn btn--ghost btn--sm" disabled={checking === a.account}
                        onClick={() => verify(a.account)}>
                  {checking === a.account ? 'Checking…' : 'Check'}
                </button>
                <button className="btn btn--danger btn--icon btn--sm" title="Disconnect"
                        onClick={() => disconnect(a.account)}><Trash2 size={15} /></button>
              </span>
            </div>
          ))}
        </div>
      </div>

      {show && (
        <div className="modal-overlay" {...backdrop(() => setShow(false))}>
          <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={doConnect}>
            <div className="modal-head">
              <Plug size={16} strokeWidth={1.9} />
              <span className="modal-title">{anyBroker ? 'Connect a MetaTrader account' : 'Connect your Exness MT5 account'}</span>
            </div>
            {/* The way to get an account, for the broker picked (Exness carries
                the owner's sign-up link; brokers without one show nothing). */}
            {picked?.signup_url && (
              <div className="conn-signup">
                <span>Do not have {picked.name ? `an ${picked.name.split(' ')[0]}` : 'an'} account?
                  Open one, then come back and connect it here.</span>
                <a className="btn btn--ghost btn--sm" href={picked.signup_url} target="_blank" rel="noreferrer">
                  Open {picked.name ? picked.name.split(' ')[0] : 'an'} account <ExternalLink size={12} />
                </a>
              </div>
            )}
            <p className="card-sub" style={{ marginBottom: 12 }}>
              Use the account number, password and server from your MT5 terminal. The password
              is stored <strong>encrypted</strong>, MetaTrader has no session token, so it is
              needed again every time the connection is re-opened.
            </p>
            {err && <div className="alert alert--danger" style={{ marginBottom: 10 }}>{err}</div>}

            <label className="field"><span className="field-label">Broker</span>
              <select className="input" required value={form.broker}
                      onChange={(e) => pickBroker(e.target.value)}>
                {brokers.map((b) => <option key={b.code} value={b.code}>{b.name}</option>)}
              </select></label>

            <label className="field"><span className="field-label">Trade server</span>
              {servers.length ? (
                <select className="input" required value={form.server}
                        onChange={(e) => setForm((f) => ({ ...f, server: e.target.value }))}>
                  {servers.map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              ) : (
                <input className="input" type="text" required placeholder="e.g. Exness-MT5Real12"
                       value={form.server}
                       onChange={(e) => setForm((f) => ({ ...f, server: e.target.value }))} />
              )}</label>

            <label className="field"><span className="field-label">Account number</span>
              <input className="input" type="text" inputMode="numeric" required
                     placeholder="e.g. 12345678" value={form.account}
                     onChange={(e) => setForm((f) => ({ ...f, account: e.target.value }))} /></label>

            <label className="field"><span className="field-label">Password</span>
              <input className="input" type="password" required value={form.password}
                     onChange={(e) => setForm((f) => ({ ...f, password: e.target.value }))} /></label>

            <div className="pill-row" style={{ marginBottom: 12 }}>
              {[false, true].map((ro) => (
                <button key={String(ro)} type="button"
                        className={'pill-opt' + (form.read_only === ro ? ' pill-opt--on' : '')}
                        onClick={() => setForm((f) => ({ ...f, read_only: ro }))}>
                  {ro ? 'Investor (read-only)' : 'Master (can trade)'}
                </button>
              ))}
            </div>

            <div className="modal-actions">
              <button type="button" className="btn btn--ghost" onClick={() => setShow(false)}>Cancel</button>
              <button type="submit" className="btn btn--primary" disabled={busy}>
                {busy ? 'Connecting…' : 'Connect'}
              </button>
            </div>
          </form>
        </div>
      )}
    </section>
  )
}

// ── Exness Official API ─────────────────────────────────────────────────────────
/**
 * Two steps, because Exness splits them. Signing in with Exness LISTS the
 * accounts (and keeps listing new ones), but Exness makes that access read-only.
 * Trading needs an API key from Key Management, one per account for a Trading
 * key. An account the sign-in found without a key says so and offers the form.
 */
function ExnessApiSection({ data, isActive, onActive, onChange, setMsg }) {
  const ex = data?.['exness-api'] || {}
  const rows = ex.connections || []
  const link = ex.link || {}
  const keyed = rows.filter((a) => a.has_key)
  const blank = { account: '', api_key: '', private_key: '', gateway: '', access: 'full' }
  const [show, setShow] = useState(false)
  const [form, setForm] = useState(blank)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [working, setWorking] = useState(null)

  function open(account = '') {
    // The host is the same for every key of a person; offer the one already used.
    const gw = (ex.keys || [])[0]?.gateway || ''
    setForm({ ...blank, account, gateway: gw }); setErr(''); setShow(true)
  }

  async function doConnect(e) {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const r = await api.exnessApiConnect(form)
      setShow(false)
      const list = (r.accounts || []).map((a) => a.account).join(', ')
      setMsg({ type: 'ok', text: `Exness account ${list} connected` })
      onChange()
    } catch (e2) { setErr(e2.message) } finally { setBusy(false) }
  }

  async function signIn() {
    setWorking('signin'); setMsg(null)
    try {
      const r = await api.exnessApiSignIn('/accounts')
      window.location.assign(r.url)
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }); setWorking(null) }
  }

  async function sync() {
    setWorking('sync'); setMsg(null)
    try {
      const r = await api.exnessApiSync()
      const n = (r.accounts || []).length
      const fresh = (r.new || []).length
      setMsg({ type: 'ok', text: `${n} Exness account${n === 1 ? '' : 's'} listed` +
                                 (fresh ? `, ${fresh} new` : '') })
      onChange()
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }) } finally { setWorking(null) }
  }

  async function signOut() {
    if (!await confirmDialog({ title: 'Sign out of Exness?',
                               message: 'Accounts without an API key are removed from this list. Accounts with a key keep working.',
                               confirm: 'Sign out', danger: true })) return
    try {
      await api.exnessApiSignOut()
      setMsg({ type: 'ok', text: 'Signed out of Exness' })
      onChange()
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }) }
  }

  async function verify(account) {
    setWorking(account); setMsg(null)
    try {
      const r = await api.exnessApiVerify(account)
      setMsg(r.ok
        ? { type: 'ok', text: `Account ${account} is connected: ${r.instrument_count} instruments` }
        : { type: 'danger', text: `Account ${account}: ${r.error}` })
      onChange()
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }) } finally { setWorking(null) }
  }

  async function remove(account) {
    if (!await confirmDialog({ title: 'Remove this account?',
                               message: `Exness account ${account} is removed from here, with its stored API key.`,
                               confirm: 'Remove', danger: true })) return
    try {
      await api.exnessApiRemove(account)
      setMsg({ type: 'ok', text: `Account ${account} removed` })
      onChange()
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }) }
  }

  return (
    <section className="card">
      <div className="card-head">
        <BrokerLogo broker="exness-api" src={ex.logo} size={26} />
        <div>
          <h2 className="card-title">Exness Official API</h2>
          <p className="card-sub">
            Exness's own Trader API. Sign in with Exness to list every account you hold, then
            add an API key to each account you want to trade. Prices and positions stream live.
          </p>
        </div>
      </div>
      <div className="card-body">
        <div className="conn-status">
          <span className={`pill ${keyed.length ? 'pill--ok' : 'pill--warn'}`}>
            {keyed.length
              ? `${keyed.length} account${keyed.length > 1 ? 's' : ''} ready`
              : 'Not connected'}
          </span>
          {link.signed_in && <span className="pill">Signed in with Exness</span>}
          <span className="conn-actions">
            {link.signed_in ? (
              <>
                <button className="btn btn--ghost btn--sm" onClick={sync} disabled={working === 'sync'}>
                  {working === 'sync' ? 'Refreshing…' : 'Refresh list'}
                </button>
                <button className="btn btn--ghost btn--sm" onClick={signOut}>Sign out</button>
              </>
            ) : (
              <button className="btn btn--ghost btn--sm" onClick={signIn} disabled={working === 'signin'}>
                {working === 'signin' ? 'Opening Exness…' : 'Sign in with Exness'}
              </button>
            )}
            <button className="btn btn--primary btn--sm" onClick={() => open()}>
              <Plus size={15} strokeWidth={2} /> Add API key
            </button>
          </span>
        </div>

        {link.last_error && <p className="muted">{link.last_error}</p>}

        <div className="key-list">
          {rows.map((a) => (
            <div className={`key-row acct-row ${isActive('exness-api', a.account) ? 'acct-row--on' : ''}`}
                 key={a.account}>
              <BrokerLogo broker="exness-api" src={a.logo} size={30} />
              <div className="key-row-main">
                <span className="key-name">Account {a.account}</span>
                <span className="key-masked">
                  {[a.name, a.account_type, a.currency, a.server].filter(Boolean).join(' · ')}
                </span>
                {a.last_error && <span className="key-masked">{a.last_error}</span>}
              </div>
              <span className="acct-row-side">
                {!a.has_key ? (
                  <>
                    <span className="pill pill--warn">Needs an API key</span>
                    <button className="btn btn--ghost btn--sm" onClick={() => open(a.account)}>Add key</button>
                  </>
                ) : (
                  <>
                    <AvailableToggle account={a.account} available={ex.available}
                      allAccounts={keyed.map((x) => x.account)}
                      onChange={async (next) => {
                        await api.setAvailableAccounts('exness-api', next); onChange()
                      }} />
                    {isActive('exness-api', a.account) ? (
                      <span className="pill pill--ok"><CheckCircle2 size={13} strokeWidth={2} /> Active</span>
                    ) : (
                      <button className="btn btn--ghost btn--sm"
                              onClick={() => onActive('exness-api', a.account)}>Set active</button>
                    )}
                    {a.read_only && <span className="pill">Read-only</span>}
                    {a.account_status === 'close_only' && <span className="pill pill--warn">Close-only</span>}
                    {a.live && <span className="pill pill--ok">Streaming</span>}
                    <button className="btn btn--ghost btn--sm" disabled={working === a.account}
                            onClick={() => verify(a.account)}>
                      {working === a.account ? 'Checking…' : 'Check'}
                    </button>
                  </>
                )}
                {a.is_real !== null && a.is_real !== undefined && (
                  <span className={`pill ${a.is_real ? 'pill--warn' : ''}`}>{a.is_real ? 'Live' : 'Demo'}</span>
                )}
                <button className="btn btn--danger btn--icon btn--sm" title="Remove"
                        onClick={() => remove(a.account)}><Trash2 size={15} /></button>
              </span>
            </div>
          ))}
        </div>
      </div>

      {show && (
        <div className="modal-overlay" {...backdrop(() => setShow(false))}>
          <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={doConnect}>
            <div className="modal-head">
              <Plug size={16} strokeWidth={1.9} />
              <span className="modal-title">Add an Exness API key</span>
            </div>
            <p className="card-sub" style={{ marginBottom: 12 }}>
              Create the key in the Exness Personal Area under API keys. Exness shows the private
              key <strong>once</strong>: paste it here. It is stored <strong>encrypted</strong> and
              never shown again. The gateway host is in the DNS widget on the same page.
            </p>
            {err && <div className="alert alert--danger" style={{ marginBottom: 10 }}>{err}</div>}

            <div className="pill-row" style={{ marginBottom: 12 }}>
              {[['full', 'Trading (full access)'], ['read', 'Read-only']].map(([v, label]) => (
                <button key={v} type="button"
                        className={'pill-opt' + (form.access === v ? ' pill-opt--on' : '')}
                        onClick={() => setForm((f) => ({ ...f, access: v }))}>
                  {label}
                </button>
              ))}
            </div>

            <label className="field"><span className="field-label">
                {form.access === 'full' ? 'Account number' : 'Account numbers (up to ten, comma-separated)'}
              </span>
              <input className="input" type="text" inputMode="numeric" required
                     placeholder="e.g. 12345678" value={form.account}
                     onChange={(e) => setForm((f) => ({ ...f, account: e.target.value }))} /></label>

            <label className="field"><span className="field-label">API key</span>
              <input className="input" type="text" required autoComplete="off" value={form.api_key}
                     onChange={(e) => setForm((f) => ({ ...f, api_key: e.target.value }))} /></label>

            <label className="field"><span className="field-label">Private key</span>
              <textarea className="input" required rows={3} autoComplete="off" spellCheck={false}
                        placeholder="128 hex characters, or the whole PEM block"
                        value={form.private_key}
                        onChange={(e) => setForm((f) => ({ ...f, private_key: e.target.value }))} /></label>

            <label className="field"><span className="field-label">Gateway host</span>
              <input className="input" type="text" required placeholder="https://…"
                     value={form.gateway}
                     onChange={(e) => setForm((f) => ({ ...f, gateway: e.target.value }))} /></label>

            <div className="modal-actions">
              <button type="button" className="btn btn--ghost" onClick={() => setShow(false)}>Cancel</button>
              <button type="submit" className="btn btn--primary" disabled={busy}>
                {busy ? 'Checking the key…' : 'Connect'}
              </button>
            </div>
          </form>
        </div>
      )}
    </section>
  )
}

// ── TradeLocker ─────────────────────────────────────────────────────────────────
function TradeLockerSection({ data, isActive, onActive, onChange, setMsg }) {
  const connections = data?.tradelocker?.connections || []
  const [show, setShow] = useState(false)
  const [form, setForm] = useState({ email: '', password: '', server: '', environment: 'demo' })
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  function open() {
    setForm({ email: '', password: '', server: '', environment: 'demo' }); setErr(''); setShow(true)
  }
  async function doConnect(e) {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      await api.tradelockerConnect(form)
      setShow(false)
      setMsg({ type: 'ok', text: 'TradeLocker account connected' })
      onChange()
    } catch (e2) { setErr(e2.message) } finally { setBusy(false) }
  }
  async function disconnect(connectionId) {
    if (!await confirmDialog({ title: 'Disconnect this TradeLocker login?',
                               message: 'Its accounts are removed from here.',
                               confirm: 'Disconnect', danger: true })) return
    try {
      await api.tradelockerDisconnect(connectionId)
      setMsg({ type: 'ok', text: 'TradeLocker login disconnected' })
      onChange()
    } catch (e2) { setMsg({ type: 'danger', text: e2.message }) }
  }

  return (
    <section className="card">
      <div className="card-head">
        <BrokerLogo broker="tradelocker" size={26} />
        <div>
          <h2 className="card-title">TradeLocker</h2>
          <p className="card-sub">Connect a TradeLocker login (demo or live). All accounts under it join your list. Password is never stored.</p>
        </div>
      </div>
      <div className="card-body">
        <div className="conn-status">
          <span className={`pill ${connections.length ? 'pill--ok' : 'pill--warn'}`}>
            {connections.length ? `${connections.length} login${connections.length > 1 ? 's' : ''}` : 'Not connected'}
          </span>
          <span className="conn-actions">
            <button className="btn btn--primary btn--sm" onClick={open}><Plus size={15} strokeWidth={2} /> Connect TradeLocker</button>
          </span>
        </div>

        {connections.map((c) => (
          <div key={c.connection_id} className="tl-conn">
            <div className="tl-conn-head">
              <span className="key-name">{c.email}</span>
              <span className="key-masked">{c.environment} · {c.server}</span>
              <button className="btn btn--danger btn--icon btn--sm" title="Disconnect"
                      onClick={() => disconnect(c.connection_id)}><Trash2 size={15} /></button>
            </div>
            <div className="key-list">
              {(c.accounts || []).length === 0 && <p className="muted">No accounts on this login.</p>}
              {(c.accounts || []).map((a) => (
                <div className={`key-row acct-row ${isActive('tradelocker', a.account_id) ? 'acct-row--on' : ''}`}
                     key={a.account_id}>
                  <BrokerLogo broker="tradelocker" size={30} />
                  <div className="key-row-main">
                    {/* A login can hold several accounts, and TradeLocker's own
                        `name` is a machine string (DEMO#uuid#1#1) that tells them
                        apart to nobody. The account NUMBER does, so it leads. */}
                    <span className="key-name">
                      {a.acc_num ? `Account ${a.acc_num}` : a.account_id}
                    </span>
                    <span className="key-masked">
                      {[a.account_id, a.currency].filter(Boolean).join(' · ')}
                    </span>
                  </div>
                  <span className="acct-row-side">
                    <AvailableToggle account={a.account_id} available={data?.tradelocker?.available}
                      allAccounts={connections.flatMap((c) => (c.accounts || []).map((x) => x.account_id))}
                      onChange={async (next) => {
                        await api.setAvailableAccounts('tradelocker', next); onChange()
                      }} />
                    {isActive('tradelocker', a.account_id) ? (
                      <span className="pill pill--ok"><CheckCircle2 size={13} strokeWidth={2} /> Active</span>
                    ) : (
                      <button className="btn btn--ghost btn--sm"
                              onClick={() => onActive('tradelocker', a.account_id)}>Set active</button>
                    )}
                    <span className={`pill ${a.environment === 'live' ? 'pill--warn' : ''}`}>
                      {a.environment === 'live' ? 'Live' : 'Demo'}
                    </span>
                  </span>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>

      {show && (
        <div className="modal-overlay" {...backdrop(() => setShow(false))}>
          <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={doConnect}>
            <div className="modal-head"><Plug size={16} strokeWidth={1.9} /><span className="modal-title">Connect TradeLocker account</span></div>
            <p className="card-sub" style={{ marginBottom: 12 }}>
              Enter your TradeLocker login. The password is used <strong>once</strong> to obtain a session and is never stored.
            </p>
            {err && <div className="alert alert--danger" style={{ marginBottom: 10 }}>{err}</div>}
            <div className="pill-row" style={{ marginBottom: 12 }}>
              {['demo', 'live'].map((env) => (
                <button key={env} type="button"
                        className={'pill-opt' + (form.environment === env ? ' pill-opt--on' : '')}
                        onClick={() => setForm((f) => ({ ...f, environment: env }))}>
                  {env === 'live' ? 'Live' : 'Demo'}
                </button>
              ))}
            </div>
            <label className="field"><span className="field-label">Email</span>
              <input className="input" type="email" required value={form.email}
                     onChange={(e) => setForm((f) => ({ ...f, email: e.target.value }))} /></label>
            <label className="field"><span className="field-label">Password</span>
              <input className="input" type="password" required value={form.password}
                     onChange={(e) => setForm((f) => ({ ...f, password: e.target.value }))} /></label>
            <label className="field"><span className="field-label">Server</span>
              <input className="input" type="text" required placeholder="e.g. OSP-DEMO or your broker's server"
                     value={form.server} onChange={(e) => setForm((f) => ({ ...f, server: e.target.value }))} /></label>
            <div className="modal-actions">
              <button type="button" className="btn btn--ghost" onClick={() => setShow(false)}>Cancel</button>
              <button type="submit" className="btn btn--primary" disabled={busy}>{busy ? 'Connecting…' : 'Connect'}</button>
            </div>
          </form>
        </div>
      )}
    </section>
  )
}
