// API client for the Arrissa Exness API backend (FastAPI on :8000, proxied at /api).

const BASE = import.meta.env.VITE_API_BASE || '/api'

// Turn a FastAPI error body into a readable string. `detail` is a string for our
// HTTPExceptions but an ARRAY of {loc, msg} objects for 422 validation errors,
// the latter must be flattened or it renders as "[object Object]".
function apiError(data, status) {
  const d = data && data.detail
  if (Array.isArray(d)) {
    const msgs = d.map((e) => {
      if (typeof e === 'string') return e
      const field = Array.isArray(e.loc) ? e.loc[e.loc.length - 1] : ''
      if (field === 'email') return 'Please enter a valid email address.'
      if (field === 'password') return 'Password must be at least 8 characters.'
      return (e.msg || 'Invalid input').replace(/^Value error,\s*/i, '')
    })
    return [...new Set(msgs)].join(' ')
  }
  if (typeof d === 'string') return d
  if (data && data.message) return data.message
  if (status === 502 || status === 503 || status === 504)
    return `The server did not answer (${status}). It may be starting or updating, try again in a minute.`
  if (status >= 500) return `The server ran into a problem (${status}). Try again; if it keeps happening, its log says why.`
  return `Request failed (${status})`
}

// A server crash answers in plain text ("Internal Server Error") and a proxy in HTML. Parsed
// as JSON, that surfaced as the browser's own "JSON.parse: unexpected character at line 1
// column 1", which tells nobody anything. The status says more.
async function readBody(res) {
  const text = await res.text()
  if (!text) return null
  try { return JSON.parse(text) } catch {
    if (!res.ok) return null
    throw new Error('The server sent an answer the app could not read. Try again.')
  }
}

// The app's own sign-in has run out (a token lasts 7 days) or the user is gone.
// Every call after that is refused, and with nothing watching for it the app sat
// there with every panel failing and looked broken. A broker's expired session
// is ALSO a 401 (code broker_session_expired), and that must never sign anyone
// out, so only the server's own words for a dead app session count.
const SESSION_GONE = new Set(['Invalid or expired token', 'User no longer exists'])
let signingOut = false
function checkSession(res, data, token) {
  if (res.status !== 401 || !token || signingOut) return
  if (!SESSION_GONE.has(data && data.detail)) return
  if (localStorage.getItem('auth_token') !== token) return   // already signed in again
  signingOut = true
  try { forgetRemembered() } catch { /* nothing remembered yet */ }
  localStorage.removeItem('auth_token')
  localStorage.removeItem('auth_user')
  const here = window.location.pathname + window.location.search
  const next = here.startsWith('/login') ? '' : `&next=${encodeURIComponent(here)}`
  window.location.replace(`/login?expired=1${next}`)
}

async function req(path, opts = {}) {
  const token = localStorage.getItem('auth_token')
  const res = await fetch(BASE + path, {
    ...opts,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(opts.headers || {}),
    },
  })
  const data = await readBody(res)
  if (!res.ok) {
    checkSession(res, data, token)
    throw new Error(apiError(data, res.status))
  }
  return data
}

// A file upload. Separate from `req` because Content-Type must NOT be set here:
// multipart needs the boundary the browser generates, and sending a header
// without it makes the body unparseable at the other end.
async function reqForm(path, formData, opts = {}) {
  const token = localStorage.getItem('auth_token')
  const res = await fetch(BASE + path, {
    method: 'POST',
    ...opts,
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(opts.headers || {}),
    },
    body: formData,
  })
  const data = await readBody(res)
  if (!res.ok) {
    checkSession(res, data, token)
    throw new Error(apiError(data, res.status))
  }
  return data
}

// auth
export const login = (email, password) =>
  req('/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) })
export const me = () => profile.get()
export const peekMe = () => profile.peek()

// signup: email → verify code → complete profile (invite = private-link code)
export const signupStart = (email, invite = '') =>
  req('/signup/start', { method: 'POST', body: JSON.stringify({ email, invite }) })
export const signupVerify = (email, code, invite = '') =>
  req('/signup/verify', { method: 'POST', body: JSON.stringify({ email, code, invite }) })
export const signupComplete = (payload) =>
  req('/signup/complete', { method: 'POST', body: JSON.stringify(payload) })
// is registration reachable (open, or this invite code valid)?
export const checkInvite = (code) =>
  req(`/signup/invite?code=${encodeURIComponent(code)}`)
// admin (owner-only): the private invite link
export const getAdminInvite = () => req('/admin/invite')
export const rotateAdminInvite = () => req('/admin/invite/rotate', { method: 'POST' })
export const changePassword = (current_password, new_password) =>
  req('/me/password', { method: 'POST', body: JSON.stringify({ current_password, new_password }) })

// api keys
export const listKeys = () => req('/keys')
export const primaryKey = () => req('/keys/primary')

// Re-read a chart the chat is showing (called when it scrolls back into view).
export const chartData = ({ symbol, timeframe, count, account }) =>
  req(`/market/chart?${new URLSearchParams({
    symbol, timeframe, count: String(count),
    ...(account ? { account: String(account) } : {}),
  })}`)

// Hand over a picture of the chart on screen, drawings and all, so the
// `analyse_chart` tool has something to look at. Posted just before the message
// it belongs to: never stored longer than the next one.
export const chartSnapshot = ({ symbol, timeframe, drawings, png }) =>
  req('/chart/snapshot', {
    method: 'POST',
    body: JSON.stringify({ symbol, timeframe, drawings, png }),
  })

// Read the chart on screen right now. Straight to a vision model, not through
// the assistant, which can hear "analyse the chart" as "analyse this market".
export const analyseChart = ({ symbol, timeframe, drawings, png, question }) =>
  req('/chart/analyse', {
    method: 'POST',
    body: JSON.stringify({ symbol, timeframe, drawings, png, question: question || '' }),
  })

// voice input: send recorded audio to Whisper, get the transcript back
export async function transcribe(blob) {
  const token = localStorage.getItem('auth_token')
  const type = blob.type || 'audio/webm'
  const ext = type.includes('ogg') ? 'ogg'
    : (type.includes('mp4') || type.includes('m4a')) ? 'mp4'
      : type.includes('wav') ? 'wav' : 'webm'
  const fd = new FormData()
  fd.append('file', blob, `audio.${ext}`)
  const res = await fetch(BASE + '/transcribe', {
    method: 'POST',
    headers: token ? { Authorization: `Bearer ${token}` } : {},   // no Content-Type: browser sets the multipart boundary
    body: fd,
  })
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) throw new Error((data && (data.detail || data.message)) || `Request failed (${res.status})`)
  return data
}

// live-panel pending orders (signed in, explicit account)
export const accountOrders = (account) =>
  req(`/v1/account-orders${account != null ? `?account=${encodeURIComponent(account)}` : ''}`)
export const cancelOrder = (account, ticket = null) =>
  req('/v1/account-orders/cancel', { method: 'POST', body: JSON.stringify({ account, ticket }) })

// live-panel position actions (bearer auth, explicit account)
export const closePositions = (account, position_id = null) =>
  req('/positions/close', { method: 'POST', body: JSON.stringify({ account, position_id }) })
export const breakEvenPositions = (account, position_id = null) =>
  req('/positions/break-even', { method: 'POST', body: JSON.stringify({ account, position_id }) })

/**
 * Every account the app may trade, across every installed broker, flat.
 *
 * Each broker's `accounts_view` already returns the SAME canonical keys,
 * account_number, account_type, is_real, is_archived, platform, which is the
 * whole point of the canonical shape. The interface was not using it: the chat
 * picker and the live panel each hand-assembled a list by reading Exness's
 * `/exness/accounts` and then TradeLocker's `connections` in a second, different
 * way, so every new broker meant another branch in three files and the Exness
 * one went out with its module.
 *
 * `available` is per broker and null means "never chosen", which is all of them
 * distinct from [], which is a deliberate none.
 */
export const tradableFrom = (data) => {
  const out = []
  for (const bid of data?.brokers || []) {
    const view = data[bid]
    if (!view) continue
    const avail = view.available ?? null
    for (const a of view.accounts || []) {
      if (a.is_archived) continue
      if (avail !== null && !avail.map(String).includes(String(a.account_number))) continue
      out.push({ ...a, broker: bid, account_number: Number(a.account_number) || a.account_number })
    }
  }
  return { accounts: out, active: data?.active || {} }
}
export const getTradableAccounts = async (opts) => tradableFrom(await getAllAccounts(opts))
// What was true last time, at once, or null if nothing is remembered for this user.
export const peekTradableAccounts = () => {
  const d = accounts.peek()
  return d ? tradableFrom(d) : null
}
// The `/api/exness/*` helpers that used to live here went with the Exness
// module. Everything they did has a broker-agnostic equivalent: account lists
// through `getTradableAccounts`, and the active account through
// `setActiveAccountUnified`, which resolves the broker from the account when
// none is named, so a caller that only knows a number still works.
export const setActiveAccount = (account) => setActiveAccountUnified('', account)

// ── remembered reads ─────────────────────────────────────────────────────────
// A saved account does not change between one page and the next, but every page
// used to ask for the list from scratch and show placeholders until it came
// back, about a second on the live server. Now the last answer is shown at once
// and the list is asked for again behind it, so a change still arrives.
//
// One request is shared by everyone who asks within a moment of each other: the
// top bar, the chat and the live panel all want the list as a page opens, and
// they used to send three.
//
// Kept per user (the email the session was opened with), so the next person on
// the same browser never sees somebody else's accounts, and dropped on logout.
const BURST_MS = 3000
const whoAmI = () => {
  try { return JSON.parse(localStorage.getItem('auth_user') || 'null')?.email || null } catch { return null }
}
const ALL_REMEMBERED = []
// `burst`: how long one answer is reused for, so a page opening does not send the
// same request three times; 0 for lists a page reloads straight after changing
// them. `share`: whether a caller may join a request already on its way, which a
// list read again after a change must not, since that answer may predate it.
function remembered(path, key, { burst = BURST_MS, share = true } = {}) {
  let mem = null      // { at, data }
  let flight = null
  let generation = 0  // a write in the middle of a request makes its answer stale
  const save = (data) => {
    try { localStorage.setItem(key, JSON.stringify({ who: whoAmI(), data })) } catch { /* private mode */ }
  }
  return {
    get({ fresh = false } = {}) {
      if (!fresh && burst && mem && Date.now() - mem.at < burst) return Promise.resolve(mem.data)
      if (flight && share && !fresh) return flight
      const gen = generation
      const p = req(path).then((d) => {
        if (gen === generation) { mem = { at: Date.now(), data: d }; save(d) }
        return d
      }).finally(() => { if (flight === p) flight = null })
      flight = p
      return p
    },
    peek() {
      if (mem) return mem.data
      try {
        const v = JSON.parse(localStorage.getItem(key) || 'null')
        return v && v.who && v.who === whoAmI() ? v.data : null
      } catch { return null }
    },
    set(data) { mem = { at: Date.now(), data }; save(data) },
    stale() { generation += 1; mem = null; flight = null },
    forget() { generation += 1; mem = null; flight = null; try { localStorage.removeItem(key) } catch { /* ignore */ } },
  }
}
function keep(path, key, opts) {
  const r = remembered(path, key, opts)
  ALL_REMEMBERED.push(r)
  return r
}
const accounts = keep('/accounts', 'es.accounts')
const prefs = keep('/prefs', 'es.prefs')
// Lists a page shows and reloads after a change: always asked for again, never
// shared, only remembered so the page can draw before the answer is back.
const LIST = { burst: 0, share: false }
const profile = keep('/me', 'es.me', { burst: 0 })
const goalsList = keep('/goals', 'es.goals', LIST)
const goalsRunningNow = keep('/goals/status/running', 'es.goals-running', { burst: 0 })
const agentsList = keep('/analysis-agents', 'es.agents', LIST)
const billingCatalog = keep('/billing/catalog', 'es.billing-catalog', LIST)
// After anything that changes which accounts exist or which is active.
const accountsChanged = (r) => { accounts.stale(); return r }
// Logout: nothing of this user's stays behind in the browser.
export const forgetRemembered = () => ALL_REMEMBERED.forEach((r) => r.forget())

// unified accounts across ALL brokers (Accounts page)
export const getAllAccounts = (opts) => accounts.get(opts)
export const peekAllAccounts = () => accounts.peek()
export const setActiveAccountUnified = (broker, account) =>
  req('/accounts/active', { method: 'POST', body: JSON.stringify({ broker, account }) }).then(accountsChanged)

// TradeLocker connection (per-user; multiple logins: demo + live allowed)
export const tradelockerConnection = () => req('/tradelocker/connection')
export const tradelockerConnect = ({ email, password, server, environment }) =>
  req('/tradelocker/connect', {
    method: 'POST',
    body: JSON.stringify({ email, password, server, environment }),
  }).then(accountsChanged)
export const tradelockerDisconnect = (connection_id = null) =>
  req('/tradelocker/disconnect', { method: 'POST', body: JSON.stringify({ connection_id }) }).then(accountsChanged)

// MetaTrader Gateway (per-user; one row per MT5 account, any MT5 broker)
export const metatraderBrokers = () => req('/metatrader/brokers')
export const metatraderConnection = () => req('/metatrader/connection')
export const metatraderConnect = ({ broker, account, password, server, read_only }) =>
  req('/metatrader/connect', {
    method: 'POST',
    body: JSON.stringify({ broker, account, password, server, read_only }),
  }).then(accountsChanged)
export const metatraderVerify = (account) =>
  req('/metatrader/verify', { method: 'POST', body: JSON.stringify({ account }) }).then(accountsChanged)
export const metatraderDisconnect = (account = null) =>
  req('/metatrader/disconnect', { method: 'POST', body: JSON.stringify({ account }) }).then(accountsChanged)

// Exness Official API (sign in with Exness to list accounts; an API key per account to trade)
export const exnessApiConnect = ({ account, api_key, private_key, access }) =>
  req('/exness-api/connect', {
    method: 'POST',
    body: JSON.stringify({ account, api_key, private_key, access }),
  }).then(accountsChanged)
export const exnessApiVerify = (account) =>
  req('/exness-api/verify', { method: 'POST', body: JSON.stringify({ account }) }).then(accountsChanged)
export const exnessApiRemove = (account) =>
  req('/exness-api/disconnect', { method: 'POST', body: JSON.stringify({ account }) }).then(accountsChanged)
export const exnessApiSignIn = (return_to = '/accounts') =>
  req('/exness-api/oauth/start', { method: 'POST', body: JSON.stringify({ return_to }) })
export const exnessApiSync = () =>
  req('/exness-api/sync', { method: 'POST', body: '{}' }).then(accountsChanged)
export const exnessApiSignOut = () =>
  req('/exness-api/unlink', { method: 'POST', body: '{}' }).then(accountsChanged)

// MetaTrader broker catalogue: operator only. A broker is three values out of
// the terminal's own bundle, which `analyze-har` reads for you.
export const adminMtBrokers = () => req('/admin/metatrader/brokers')
export const adminMtSaveBroker = (body) =>
  req('/admin/metatrader/brokers', { method: 'POST', body: JSON.stringify(body) })
export const adminMtDeleteBroker = (code) =>
  req(`/admin/metatrader/brokers/${encodeURIComponent(code)}`, { method: 'DELETE' })
export const adminMtProbe = (code) =>
  req(`/admin/metatrader/brokers/${encodeURIComponent(code)}/probe`)
export const adminMtSessions = () => req('/admin/metatrader/sessions')
export const adminMtAnalyzeHar = (file) => {
  // multipart, so `req` is bypassed: it sets a JSON content-type, and a
  // boundary the browser has not generated makes the upload unparseable.
  const fd = new FormData()
  fd.append('file', file)
  return reqForm('/admin/metatrader/analyze-har', fd)
}
export const createKey = (name) =>
  req('/keys', { method: 'POST', body: JSON.stringify({ name }) })
export const revokeKey = (id) => req(`/keys/${id}`, { method: 'DELETE' })

// chat history
export const listChats = () => req('/chats')
// `id`: the id this browser already gave a new chat, so what its first turn
// scheduled reports back into the chat once it is saved.
export const createChat = (title, messages, id) =>
  req('/chats', { method: 'POST', body: JSON.stringify({ title, messages, ...(id ? { id } : {}) }) })
export const getChat = (id) => req(`/chats/${id}`)
// Live state of what a chat scheduled, for its countdown card (signed in, no API key).
export const chatSchedule = (ids) => req(`/v1/chat-schedule?ids=${encodeURIComponent(ids.join(','))}`)
// What one account can trade, for the live panel's instrument picker (signed in).
export const accountInstruments = (account) =>
  req(`/v1/account-instruments${account != null ? `?account=${encodeURIComponent(account)}` : ''}`)
export const updateChat = (id, patch) =>
  req(`/chats/${id}`, { method: 'PUT', body: JSON.stringify(patch) })
export const deleteChat = (id) => req(`/chats/${id}`, { method: 'DELETE' })

// per-user memory
// Proxies the instance owner adds, and which kind of outside traffic goes through each.
export const getProxies = () => req('/proxies')
export const addProxy = (body) => req('/proxies', { method: 'POST', body: JSON.stringify(body) })
export const editProxy = (id, body) => req(`/proxies/${id}`, { method: 'PUT', body: JSON.stringify(body) })
export const removeProxy = (id) => req(`/proxies/${id}`, { method: 'DELETE' })
export const checkProxy = (id) => req(`/proxies/${id}/check`, { method: 'POST' })
export const setProxyRoute = (route, proxy_id) =>
  req('/proxies/routes', { method: 'PUT', body: JSON.stringify({ route, proxy_id }) })
export const getMemory = () => req('/memory')
export const flushMemory = () => req('/memory', { method: 'DELETE' })
export const setMemory = (content) =>
  req('/memory', { method: 'PUT', body: JSON.stringify({ content }) })

// per-user chat preferences (persisted model + account selection)
export const getPrefs = (opts) => prefs.get(opts)
export const peekPrefs = () => prefs.peek()
// The remembered copy takes the change at once, so a page opened next shows it.
export const setPrefs = (patch) => {
  prefs.set({ ...(prefs.peek() || {}), ...patch })
  return req('/prefs', { method: 'PUT', body: JSON.stringify(patch) })
}

// The latest market-moving Truth Social post, for the floating pill.
export const truthLatest = (hours = 24, impact = 'high', limit = 1) =>
  req(`/truth/latest?hours=${hours}&impact=${encodeURIComponent(impact)}&limit=${limit}`)

// A day of economic releases. The window is computed in the browser and sent
// explicitly, because a "day" begins and ends in the reader's own timezone.
export const calendarDay = (since, until, impact = 'high') =>
  req(`/calendar/day?since=${encodeURIComponent(since)}&until=${encodeURIComponent(until)}`
      + `&impact=${encodeURIComponent(impact)}`)

// The bell's own view of market alerts: server-side, so history survives a
// closed browser: the worker runs whether or not anyone is watching.
export const marketAlertFeed = (limit = 40) => req(`/market-alerts/feed?limit=${limit}`)
export const marketAlertsSeen = () => req('/market-alerts/seen', { method: 'POST' })
export const marketAlertDismiss = (key = '') =>
  req(`/market-alerts/dismiss${key ? `?key=${encodeURIComponent(key)}` : ''}`, { method: 'POST' })

// Move a live position's stop or target to an exact price, the chart's drag.
export const setPositionLevels = ({ account, position_id, sl, tp }) =>
  req('/positions/levels', {
    method: 'POST',
    body: JSON.stringify({ account, position_id, sl: sl ?? null, tp: tp ?? null }),
  })

// Quick ticket from the Live panel. precheck is deterministic and cheap, so the
// usual answer ("fine") costs one fast round trip and no model at all.
export const tradePrecheck = (body) =>
  req('/trade/precheck', { method: 'POST', body: JSON.stringify(body) })

export const tradeAdvise = (ctx, message = '') =>
  req('/trade/advise', { method: 'POST', body: JSON.stringify({ ctx, message }) })

export const tradeExecute = (body) =>
  req('/trade/execute', { method: 'POST', body: JSON.stringify(body) })

// Market alerts: things that happened, for the bottom-right toasts. `since` is
// the `now` the server handed back last time, so nothing is missed or repeated.
export const marketAlerts = (since = '') =>
  req(`/market-alerts${since ? `?since=${encodeURIComponent(since)}` : ''}`)

// HMR (High Margin Requirement) notifications for the bottom-left notifier
export const getHmrAlerts = () => req('/hmr/alerts')

// risk parameters (profile-wide default + per-account overrides)
export const getRiskSettings = () => req('/risk-settings')
export const saveRiskSettings = (body) =>
  req('/risk-settings', { method: 'PUT', body: JSON.stringify(body) })
export const clearRiskSettings = (account = '') =>
  req(`/risk-settings?account=${encodeURIComponent(account)}`, { method: 'DELETE' })

// analysis agents (flow graphs the chat agent can call as tools)
export const listAnalysisAgents = () => agentsList.get()
export const peekAnalysisAgents = () => agentsList.peek()
export const getAnalysisAgent = (id) => req(`/analysis-agents/${id}`)
export const createAnalysisAgent = (name, description) =>
  req('/analysis-agents', { method: 'POST', body: JSON.stringify({ name, description }) })
export const updateAnalysisAgent = (id, patch) =>
  req(`/analysis-agents/${id}`, { method: 'PUT', body: JSON.stringify(patch) })
export const deleteAnalysisAgent = (id) => req(`/analysis-agents/${id}`, { method: 'DELETE' })
export const testRunAnalysisAgent = (id, body) =>
  req(`/analysis-agents/${id}/test-run`, { method: 'POST', body: JSON.stringify(body) })

// The same run, narrated. `onEvent` is called with each {type: node|tool|done|failed}
// as it happens; the promise resolves with the final result.
//
// Not EventSource: that is GET-only and cannot carry the Authorization header,
// so the stream is read off a plain fetch. SSE framing is simple enough to parse
// here: events are separated by a blank line, payload lines start with "data:",
// and a line starting with ":" is a keep-alive comment to be ignored.
export async function testRunAnalysisAgentStream(id, body, onEvent) {
  const token = localStorage.getItem('auth_token')
  const res = await fetch(`${BASE}/analysis-agents/${id}/test-run/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    // An error here is a real HTTP failure (401, 402, 404) and still JSON.
    const text = await res.text()
    let data = null
    try { data = text ? JSON.parse(text) : null } catch { /* a proxy page, not ours */ }
    throw new Error(data ? apiError(data, res.status) : `Request failed (${res.status})`)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  let final = null
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    // Keep the last, possibly incomplete, frame in the buffer.
    const frames = buf.split('\n\n')
    buf = frames.pop()
    for (const frame of frames) {
      const data = frame.split('\n')
        .filter((l) => l.startsWith('data:'))
        .map((l) => l.slice(5).trim())
        .join('\n')
      if (!data) continue
      let ev = null
      try { ev = JSON.parse(data) } catch { continue }
      if (ev.type === 'done') final = ev.result
      else if (ev.type === 'failed') final = { error: ev.message }
      onEvent?.(ev)
    }
  }
  if (!final) throw new Error('The run ended without a result, the connection dropped.')
  return final
}
export const listAnalysisRuns = (id) => req(`/analysis-agents/${id}/runs`)
export const getAnalysisRun = (id, runId) => req(`/analysis-agents/${id}/runs/${runId}`)
export const buildAnalysisAgent = (id, body) =>
  req(`/analysis-agents/${id}/build`, { method: 'POST', body: JSON.stringify(body) })
// ── modules ────────────────────────────────────────────────────────────────
// Guides and palette entries are readable by any signed-in user, they are how
// the app learns which pages exist. Anything that CHANGES a module is owner-only.
export const listModules = () => req('/modules')
export const moduleGuides = () => req('/modules/guides')
export const listBrokers = () => req('/brokers')
export const listConnections = () => req('/connections')
export const createConnection = (body) =>
  req('/connections', { method: 'POST', body: JSON.stringify(body) })
export const updateConnection = (id, body) =>
  req(`/connections/${id}`, { method: 'PUT', body: JSON.stringify(body) })
export const deleteConnection = (id) => req(`/connections/${id}`, { method: 'DELETE' })
export const getAgentPrompt = () => req('/agent/prompt')
export const saveAgentPrompt = (body) =>
  req('/agent/prompt', { method: 'PUT', body: JSON.stringify(body) })
export const instanceSettings = () => req('/instance/settings')
export const saveInstanceSettings = (body) =>
  req('/instance/settings', { method: 'PUT', body: JSON.stringify(body) })
export const runWatchListNow = () => req('/instance/watch-list/run', { method: 'POST' })
export const setAvailableAccounts = (broker, list) =>
  req('/accounts/available', { method: 'POST', body: JSON.stringify({ broker, accounts: list }) }).then(accountsChanged)
export const aiConfig = () => req('/ai/config')
export const setAiProviderKey = (provider, key) =>
  req('/ai/provider', { method: 'POST', body: JSON.stringify({ provider, key }) })
export const listAiModels = (provider) => req(`/ai/models?provider=${encodeURIComponent(provider)}`)
export const chooseAiModels = (models) =>
  req('/ai/models', { method: 'POST', body: JSON.stringify({ models }) })
export const moduleCatalog = () => req('/modules/catalog')
export const setModuleLicence = (key) =>
  req('/modules/licence', { method: 'POST', body: JSON.stringify({ key }) })
// Where to send a buyer. Built on the box, never here: it carries the hash of a
// claim secret that must only ever exist on the box, or whatever else is in the
// browser could collect the licence.
export const moduleBuyLink = (product, email) =>
  req('/modules/buy-link', { method: 'POST', body: JSON.stringify({ product, email }) })
// Has an outstanding purchase been paid? Applies the licence if so. The
// collector polls anyway; this is the fast path when the buyer lands back.
export const collectLicence = () => req('/modules/collect', { method: 'POST' })
// Ask the store what this box has bought and apply it. The host is sent because
// it is the name the purchase was made against, the same one Buy carried out.
export const claimEntitlements = () =>
  req('/modules/claim', { method: 'POST', body: JSON.stringify({ instance: window.location.host }) })
export const installFromStore = (id) =>
  req(`/modules/install-remote/${id}`, { method: 'POST' })
export const modulePalette = () => req('/modules/palette')
export const enableModule = (id) => req(`/modules/${id}/enable`, { method: 'POST' })
export const disableModule = (id) => req(`/modules/${id}/disable`, { method: 'POST' })
export const removeModule = (id) => req(`/modules/${id}`, { method: 'DELETE' })
export const updateModule = (id) => req(`/modules/${id}/update`, { method: 'POST' })
export const moduleUpdates = (fresh = false) => req(`/modules/updates${fresh ? '?fresh=true' : ''}`)
export const notifications = () => req('/notifications')
export const moduleInstance = () => req('/modules/instance')
export const updateAll = () => req('/modules/update-all', { method: 'POST' })
export const setAutoUpdate = (on) => req('/modules/auto-update', { method: 'POST', body: { on } })

// Multipart, so no Content-Type header, the browser sets the boundary itself.
export async function installModule(file) {
  const token = localStorage.getItem('auth_token')
  const fd = new FormData()
  fd.append('file', file, file.name)
  const res = await fetch(BASE + '/modules/install', {
    method: 'POST',
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: fd,
  })
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) throw new Error(apiError(data, res.status))
  return data
}

export const getAnalysisSchedule = (id) => req(`/analysis-agents/${id}/schedule`)
// plain language → a checked cron expression (a model call: costs credits)
export const suggestCron = (brief) =>
  req('/cron/suggest', { method: 'POST', body: JSON.stringify({ brief }) })
export const exportAnalysisAgent = (id) => req(`/analysis-agents/${id}/export`)
export const importAnalysisAgent = (payload) =>
  req('/analysis-agents/import', { method: 'POST', body: JSON.stringify(payload) })

// admin (owner-only): Analysis API request sharing (one analysis per window)
export const getAdminByok = () => req('/admin/byok')
export const setAdminByok = (payload) =>
  req('/admin/byok', { method: 'PUT', body: JSON.stringify(payload) })
export const getAdminAnalysisApi = () => req('/admin/analysis-api')
export const setAdminAnalysisApi = (payload) =>
  req('/admin/analysis-api', { method: 'PUT', body: JSON.stringify(payload) })

// admin (owner-only): the Daily Watch List system agent, schedule + run now
export const getAdminWatchList = () => req('/admin/watch-list')
export const setAdminWatchSchedule = (hours) =>
  req('/admin/watch-list/schedule', { method: 'PUT', body: JSON.stringify({ hours }) })
export const runAdminWatchList = () => req('/admin/watch-list/run', { method: 'POST' })

// admin: TradeLocker developer/partner API key (app-level; owner-only)
export const getAdminTradelockerKey = () => req('/admin/tradelocker-key')
export const setAdminTradelockerKey = (key) =>
  req('/admin/tradelocker-key', { method: 'POST', body: JSON.stringify({ key }) })

// billing: plans, credits, (simulated) Paystack
export const getBillingCatalog = () => billingCatalog.get()
export const peekBillingCatalog = () => billingCatalog.peek()
export const getBilling = () => req('/billing/me')
export const getBillingLedger = () => req('/billing/ledger')
export const billingCheckout = (payload) =>
  req('/billing/checkout', { method: 'POST', body: JSON.stringify(payload) })
export const billingSimulate = (reference, outcome) =>
  req('/billing/simulate', { method: 'POST', body: JSON.stringify({ reference, outcome }) })
export const billingVerify = (reference) =>
  req('/billing/verify', { method: 'POST', body: JSON.stringify({ reference }) })
export const billingCancel = () => req('/billing/cancel', { method: 'POST' })

// admin (owner-only): Paystack keys, environment (test/live), plan sync
export const getAdminPaystack = () => req('/admin/paystack')
export const setAdminPaystackKeys = (mode, secret, publicKey) =>
  req('/admin/paystack/keys', { method: 'POST', body: JSON.stringify({ mode, secret, public: publicKey }) })
export const setAdminPaystackMode = (mode) =>
  req('/admin/paystack/mode', { method: 'POST', body: JSON.stringify({ mode }) })
export const syncAdminPaystackPlans = (mode) =>
  req('/admin/paystack/sync-plans', { method: 'POST', body: JSON.stringify({ mode }) })

// admin backend (owner-only)
export const adminOverview = () => req('/admin/overview')
export const adminHealth = () => req('/admin/system/health')
export const adminInstances = () => req('/admin/instances')
export const adminUsers = (params = {}) => req('/admin/users?' + new URLSearchParams(params).toString())
export const adminUser = (id) => req(`/admin/users/${id}`)
export const adminAdjustCredits = (id, amount, note) =>
  req(`/admin/users/${id}/credits`, { method: 'POST', body: JSON.stringify({ amount, note }) })
export const adminSetPlan = (id, plan, interval = 'monthly') =>
  req(`/admin/users/${id}/plan`, { method: 'POST', body: JSON.stringify({ plan, interval }) })
export const adminSuspend = (id, suspended) =>
  req(`/admin/users/${id}/suspend`, { method: 'POST', body: JSON.stringify({ suspended }) })
export const adminAudit = () => req('/admin/audit')
export const adminTransactions = (kind = '') =>
  req(`/admin/transactions${kind ? `?kind=${encodeURIComponent(kind)}` : ''}`)
export const adminLicenceKeys = () => req('/admin/licence-keys')
// admin settings (everything the owner manages)
export const adminSettings = () => req('/admin/settings')
export const adminSetAIKey = (provider, key) =>
  req('/admin/ai-keys', { method: 'POST', body: JSON.stringify({ provider, key }) })
export const adminSetRegistrations = (open) =>
  req('/admin/registrations', { method: 'POST', body: JSON.stringify({ open }) })
export const adminSetBranding = (app_name) =>
  req('/admin/branding', { method: 'POST', body: JSON.stringify({ app_name }) })
export const adminSetSmtp = (body) => req('/admin/smtp', { method: 'POST', body: JSON.stringify(body) })
export const adminAddAdmin = (email, role = 'admin') =>
  req('/admin/admins', { method: 'POST', body: JSON.stringify({ email, role }) })
export const adminRemoveAdmin = (email) =>
  req(`/admin/admins/${encodeURIComponent(email)}`, { method: 'DELETE' })
// public branding config
// A module's own endpoint, named by its connection type rather than known here.
//
// `req` prefixes BASE ('/api'), and a managed_by URL arrives already absolute
// ('/api/exness/connect') because that is what the module registered and what
// its docs say: so the prefix is stripped rather than the URL being written
// twice in two shapes.
export const post = (url, body) =>
  req(url.replace(/^\/api/, ''), { method: 'POST', body: JSON.stringify(body || {}) })

export const get = (url) => req(url.replace(/^\/api/, ''))
// A file to a module's endpoint, by the same full /api path a manifest declares.
export const upload = (url, formData) => reqForm(url.replace(/^\/api/, ''), formData)

export const appConfig = () => req('/app-config')
export const licenceText = () => req('/licence')
export const disclaimerText = () => req('/disclaimer')

// AI models: the branded models the operator has enabled (arrissa-chat / arrissa-pro).
// No bring-your-own-key: users can't set provider keys or pick raw models.
export const getAIConfig = () => req('/ai/config')

// Agent chat: streams Server-Sent Events. onEvent gets each parsed event dict.
export async function agentChat({ model, messages, accounts, chat_id }, onEvent, signal) {
  const token = localStorage.getItem('auth_token')
  const res = await fetch(BASE + '/agent/chat', {
    method: 'POST',
    signal,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ model, messages, accounts, ...(chat_id ? { chat_id } : {}) }),
  })
  if (!res.ok) {
    const text = await res.text()
    let msg = `Request failed (${res.status})`
    try { msg = JSON.parse(text).detail || msg } catch { /* ignore */ }
    throw new Error(msg)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  let started = false
  while (true) {
    let done, value
    try {
      ({ done, value } = await reader.read())
    } catch (e) {
      // The stream died after the response began. Almost always the backend
      // going away underneath it, a deploy, a restart, a dropped connection,
      // and "network error" tells the user nothing about what to do next.
      if (e.name === 'AbortError') throw e
      const err = new Error(
        started
          ? 'The connection to the server dropped part-way through this run. '
            + 'The server was probably restarted. Nothing was lost: send it again.'
          : 'Could not reach the server. Check your connection and try again.')
      err.code = 'stream_dropped'
      throw err
    }
    if (done) break
    started = true
    // SSE frames are separated by a blank line; sse_starlette emits CRLF (\r\n\r\n),
    // so normalise line endings before splitting.
    buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
    const frames = buf.split('\n\n')
    buf = frames.pop()   // keep the trailing partial frame
    for (const frame of frames) {
      const line = frame.split('\n').find((l) => l.startsWith('data:'))
      if (!line) continue
      const json = line.slice(5).trim()
      if (!json) continue
      try { onEvent(JSON.parse(json)) } catch { /* ignore malformed */ }
    }
  }
}

// ── Autopilot ────────────────────────────────────────────────────────────────
// Goals that run themselves. The intake is several round trips on purpose (see
// autopilot_api.py): the server reads the account, then asks only what it could
// not read, one question at a time.
export const goalAccounts = () => req('/goals/accounts')
export const createGoal = (body) =>
  req('/goals', { method: 'POST', body: JSON.stringify(body || {}) })
export const goalIntake = (id, key, value) =>
  req(`/goals/${id}/intake`, { method: 'POST', body: JSON.stringify({ key, value }) })
export const setGoalLimits = (id, limits) =>
  req(`/goals/${id}/limits`, { method: 'POST', body: JSON.stringify(limits) })
export const approveGoal = (id, hash, extra) =>
  req(`/goals/${id}/approve`, { method: 'POST', body: JSON.stringify({ hash, ...(extra || {}) }) })
export const listGoals = () => goalsList.get()
export const peekGoals = () => goalsList.peek()
export const getGoal = (id) => req(`/goals/${id}`)
// The answers from the goal prompt: sets it up, and starting is still Accept and activate.
export const goalSetup = (body) => req('/goals/setup', { method: 'POST', body: JSON.stringify(body) })
// What the Accept and activate dialog shows, and the plan version it sends back.
export const goalActivation = (id) => req(`/goals/${id}/activation`)
// What new goals get without asking: 'auto', 'confirm_all', or null to ask each time.
export const goalClearance = () => req('/goals/status/clearance')
export const setGoalClearance = (approval) =>
  req('/goals/status/clearance', { method: 'PUT', body: JSON.stringify({ approval }) })
export const setGoalStyle = (style) =>
  req('/goals/status/clearance', { method: 'PUT', body: JSON.stringify({ style }) })
// Proving which Telegram chat is theirs. Only exists with the Telegram module.
export const telegramLinkStatus = () => req('/v1/telegram/link')
export const telegramLinkStart = () => req('/v1/telegram/link', { method: 'POST' })
// How many goals are working now, for the counter in the menu.
export const goalsRunning = () => goalsRunningNow.get()
export const peekGoalsRunning = () => goalsRunningNow.peek()
// What's new: what the user can do since the last update they were shown, once.
export const getWhatsNew = () => req('/whats-new')
export const getChangelog = () => req('/whats-new/all')
export const whatsNewSeen = (version) => req('/whats-new/seen', { method: 'POST', body: JSON.stringify({ version }) })

// The Continuum Transfunctioner: the CEO of Autopilot. One per account, each with its own mandate,
// switch and record; `desk` is its id (none: the first).
const ctDesk = (desk) => (desk ? `?desk=${encodeURIComponent(desk)}` : '')
export const getContinuum = (desk) => req('/continuum' + ctDesk(desk))
export const saveContinuum = (settings, desk) => req('/continuum/settings' + ctDesk(desk), { method: 'PUT', body: JSON.stringify(settings) })
export const lifeTokens = () => req('/life')
export const lifeHealth = () => req('/life/health')
export const setLifeMaster = (enabled) => req('/life', { method: 'PUT', body: JSON.stringify({ enabled }) })
export const saveLifeTokens = (account, body) => req(`/life/${encodeURIComponent(account)}`, { method: 'PUT', body: JSON.stringify(body) })
export const reviveLife = (account, agent) => req(`/life/${encodeURIComponent(account)}/revive`, { method: 'POST', body: JSON.stringify({ agent }) })
export const lifeEvents = (account) => req(`/life/${encodeURIComponent(account)}/events`)
export const continuumOn = (desk) => req('/continuum/on' + ctDesk(desk), { method: 'POST' })
export const continuumOff = (body, desk) => req('/continuum/off' + ctDesk(desk), { method: 'POST', body: JSON.stringify(body || {}) })
export const continuumResume = (desk) => req('/continuum/resume' + ctDesk(desk), { method: 'POST' })
export const continuumCheck = (desk) => req('/continuum/check' + ctDesk(desk), { method: 'POST' })
export const addContinuum = (account) => req('/continuum/desks', { method: 'POST', body: JSON.stringify({ account }) })
export const removeContinuum = (desk) => req(`/continuum/desks/${encodeURIComponent(desk)}`, { method: 'DELETE' })
export const getContinuumPrompt = (desk) => req('/continuum/prompt' + ctDesk(desk))
export const saveContinuumPrompt = (body, desk) =>
  req('/continuum/prompt' + ctDesk(desk), { method: 'PUT', body: JSON.stringify(body) })
export const goalJournal = (id, limit = 80, before) =>
  req(`/goals/${id}/journal?limit=${limit}` + (before ? `&before=${encodeURIComponent(before)}` : ''))
export const goalLessons = (id, all = false) => req(`/goals/${id}/lessons?all=${all ? 'true' : 'false'}`)
export const retireGoalLesson = (id, lessonId) =>
  req(`/goals/${id}/lessons/${lessonId}`, { method: 'DELETE' })
export const reviewGoal = (id) => req(`/goals/${id}/review`, { method: 'POST' })
export const answerGoal = (id, answer) =>
  req(`/goals/${id}/answer`, { method: 'POST', body: JSON.stringify({ answer }) })
export const pauseGoal = (id) => req(`/goals/${id}/pause`, { method: 'POST' })
export const resumeGoal = (id) => req(`/goals/${id}/resume`, { method: 'POST' })
// A scheduled goal, started now instead of at its time.
export const startGoalNow = (id) => req(`/goals/${id}/start-now`, { method: 'POST' })
export const stopGoal = (id, flatten) =>
  req(`/goals/${id}/stop`, { method: 'POST', body: JSON.stringify({ flatten: !!flatten }) })
export const nudgeGoal = (id, note) =>
  req(`/goals/${id}/nudge`, { method: 'POST', body: JSON.stringify({ note: note || '' }) })
export const setGoalMode = (id, mode) =>
  req(`/goals/${id}/mode`, { method: 'POST', body: JSON.stringify({ mode }) })
export const decideGoalProposal = (id, accept) =>
  req(`/goals/${id}/propose/decide`, { method: 'POST', body: JSON.stringify({ accept }) })
export const goalScorecard = (id) => req(`/goals/${id}/scorecard`)
// Cancel and remove. `force` is required once a goal has traded, because
// deleting it throws away the record of what it did.
export const cancelGoal = (id, { flatten = false, force = false } = {}) =>
  req(`/goals/${id}?flatten=${flatten ? 'true' : 'false'}&force=${force ? 'true' : 'false'}`,
      { method: 'DELETE' })
export const deleteGoalWatch = (id, watchId) =>
  req(`/goals/${id}/watches/${watchId}`, { method: 'DELETE' })
export const testGoalWatch = (id, watchId) =>
  req(`/goals/${id}/watches/${watchId}/test`, { method: 'POST' })
export const autopilotWorkers = () => req('/goals/status/workers')
