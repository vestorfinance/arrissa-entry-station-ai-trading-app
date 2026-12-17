import { useEffect, useRef, useState, useCallback, useMemo } from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { ArrowRight, Wrench, Square, ChevronDown, Check, X, AlertTriangle, Brain, Mic, Zap, Star, Wallet, Clock } from 'lucide-react'
import { Link, useParams, useNavigate } from 'react-router-dom'
import DashboardLayout from '../components/DashboardLayout.jsx'
import EntryBot from '../components/EntryBot.jsx'
import InstrumentFlag from '../components/InstrumentFlag.jsx'
import FlaggedText from '../components/FlaggedText.jsx'
import GoalActivateModal, { GoalCard, GoalPromptCard, GoalSetupPrompt, asksIn, promptIn } from '../components/GoalActivation.jsx'
import { flagsInHtml } from '../data/flags.js'
import { starters } from '../services/starters.js'
import Dropdown from '../components/Dropdown.jsx'
import TradeChart from '../components/TradeChart.jsx'
import ToolResult from '../components/ToolResult.jsx'
import ScheduleCard, { scheduledIn } from '../components/ScheduleCard.jsx'
import { useChats } from '../context/ChatsContext.jsx'
import { useBilling, billingChanged } from '../services/billing.js'
import { useCapabilities, useModule } from '../services/capabilities.js'
import { useActiveAccount, setActiveAccount } from '../services/activeAccount.js'
import * as api from '../services/api.js'
import { capture as captureChart, onAnalysed } from '../components/chartRegistry.js'
import { takePending, onAsk } from '../services/askAgent.js'
import { onChatReport, expectAlert } from '../services/alertBus.js'
import * as speech from '../services/speech.js'
import BrokerLogo from '../components/BrokerLogo.jsx'

marked.setOptions({ breaks: true, gfm: true })
const md = (text) => ({ __html: flagsInHtml(DOMPurify.sanitize(marked.parse(text || ''))) })

// The agent signals a question by ending its reply with "OPTIONS: a | b | c".
function extractOptions(text) {
  const m = /(?:^|\n)\s*OPTIONS:\s*(.+?)\s*$/i.exec(text || '')
    // Worded a little differently, it is still a choice and not a sentence to read:
    // "Please choose one of these options:\nA | B | C" as the last thing it says.
    || /(?:^|\n)[^\n]*\b(?:choose|pick|select|options?)\b[^\n]*:\s*\n\s*([^\n]*\S\s\|\s\S[^\n]*?)\s*$/i.exec(text || '')
  if (!m) return { body: text || '', options: [] }
  const options = m[1].split('|').map((s) => s.trim()).filter(Boolean)
  return { body: text.slice(0, m.index).trimEnd(), options }
}

// The agent emits actionable trade setups as ```trade fenced JSON blocks, pull
// them out of the message so they render as one-tap trade cards, not code.
function extractTrades(text) {
  const trades = []
  const body = (text || '').replace(/```trade\s*([\s\S]*?)```/gi, (_, json) => {
    try { const t = JSON.parse(json.trim()); if (t && t.symbol && t.side) trades.push(t) } catch { /* ignore */ }
    return ''
  })
  // fallback: if a trade didn't carry a confidence in its JSON, pick up a
  // "Confidence: N/5" the model wrote in the surrounding prose.
  const m = (text || '').match(/confidence[:\s]*([1-5])\s*\/\s*5/i)
  if (m) for (const t of trades) if (t.confidence == null) t.confidence = Number(m[1])
  return { body: body.trim(), trades }
}

// "limit" and "stop" are not decoration. A retest short is a SELL LIMIT, and
// asking for a plain "sell" fills it at market immediately, at a worse price,
// skipping the level the whole idea depended on.
function orderWord(t) {
  const kind = String(t.order_type || '').toLowerCase()
  return (kind === 'limit' || kind === 'stop') ? `${t.side} ${kind}` : String(t.side || '')
}

function buildTradeCmd(t) {
  const parts = [`Place a ${orderWord(t)} of ${t.volume || 0.01} ${t.symbol}`]
  if (t.entry != null) parts.push(`entry ${t.entry}`)
  if (t.sl != null && t.sl !== 0) parts.push(`SL ${t.sl}`)
  if (t.tp != null && t.tp !== 0) parts.push(`TP ${t.tp}`)
  const body = parts.join(' ')
  // A setup with a time on it is a different instruction, and sending "execute
  // it now" for one would place at the wrong moment, the exact mistake the
  // card exists to prevent.
  // "Execute it now" on a limit was read as "fill at market now", and the sell
  // limit at 3717.5 opened at 3710.96. A pending order is PLACED now, it fills
  // later, and the words have to say which.
  const pending = /\b(limit|stop)$/.test(orderWord(t))
  if (t.at) return `${body}. Schedule it for ${t.at}, do not place it now, schedule it.`
  return pending
    ? `${body}. Place this pending order now; it waits for the entry, do not open at market.`
    : `${body}. Execute it now.`
}

// "at 15:30", "2026-08-03T14:00Z", "in 30 minutes", shown as the agent wrote
// it. Parsing it here would only invent a second opinion about what it meant.
function whenLabel(at) {
  const d = new Date(at)
  if (!Number.isNaN(d.getTime()) && /\d{4}-\d{2}-\d{2}/.test(String(at))) {
    return d.toLocaleString([], { month: 'short', day: 'numeric',
                                  hour: '2-digit', minute: '2-digit' })
  }
  return String(at)
}

const PROVIDER_LABEL = { anthropic: 'Claude', openai: 'OpenAI', deepseek: 'DeepSeek' }

// Whisper hallucinates these on silent/near-silent audio, never send them as a message.
const WHISPER_HALLUCINATIONS = new Set([
  'you', 'thank you', 'thanks', 'thanks for watching', 'thank you for watching',
  'bye', 'okay', 'ok', 'uh', 'um', 'so', 'the', 'please subscribe',
])

// Which accounts the chat acts on: the ones the user last ticked that still
// exist (one disconnected since must not stay selected), or all of them when
// nothing is saved.
function pickChatAccounts(pool, saved) {
  const savedAccts = Array.isArray(saved?.chat_accounts)
    ? saved.chat_accounts.filter((n) => pool.some((a) => a.account_number === n))
    : []
  return savedAccts.length ? savedAccts : pool.map((a) => a.account_number)
}

// Each starter wears the colour of the arm that does that job (see sections.js).

export default function Dashboard() {
  const [models, setModels] = useState([])          // [{provider, model}]
  const [cfgLoaded, setCfgLoaded] = useState(false) // AI config fetched? (avoids no-model flash)
  const [model, setModel] = useState('')            // "provider:model"
  // The accounts and the chat's choice of them start from what was true last
  // time, so a saved account is on screen at once; the fresh list replaces it
  // a moment later.
  const [pool, setPool] = useState(() => api.peekTradableAccounts()?.accounts || [])              // account objects
  const [acctsLoaded, setAcctsLoaded] = useState(() => !!api.peekTradableAccounts()) // known? (reserve space to avoid jitter)
  const [chatAccounts, setChatAccounts] = useState(() => {
    const known = api.peekTradableAccounts()
    return known ? pickChatAccounts(known.accounts, api.peekPrefs()) : []
  }) // account numbers selected for chat
  const touchedAccounts = useRef(false)   // the user changed the selection since the page opened
  const [goalAsk, setGoalAsk] = useState(null)   // the Accept and activate dialog, when open
  const [goalPrompt, setGoalPrompt] = useState(null)   // how a goal should run, when being asked
  const [goalTick, setGoalTick] = useState(0)    // a goal changed: its cards read it again
  const [messages, setMessages] = useState([])      // turn objects
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [recording, setRecording] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [voiceError, setVoiceError] = useState(null)
  const [speaking, setSpeaking] = useState(false)   // a spoken question's reply is being read aloud
  const [multiline, setMultiline] = useState(false)  // composer > 1 line → send button drops to bottom
  const [acctOpen, setAcctOpen] = useState(false)    // mobile: the in-input account picker popup

  const { activeId, setActiveId, refresh: refreshChats } = useChats()
  const billing = useBilling()
  const caps = useCapabilities()
  // Locked means "this instance bills, and you have not paid", never simply
  // "you have no plan", because a Community instance has no plans at all.
  const locked = caps ? caps.chat === false : (!!billing && !billing.active)
  const sharedActive = useActiveAccount()        // linked with the live panel
  const { chatId } = useParams()         // the chat id from the URL (permanent link)
  const navigate = useNavigate()
  const abortRef = useRef(null)
  const scrollRef = useRef(null)
  const inputRef = useRef(null)          // the textarea (for auto-grow)
  const acctRef = useRef(null)           // the mobile account-picker wrapper (outside-click close)
  const recorderRef = useRef(null)       // MediaRecorder
  const chunksRef = useRef([])           // recorded audio chunks
  const streamRef = useRef(null)         // mic MediaStream (to stop tracks)
  const audioCtxRef = useRef(null)       // meter: AudioContext
  const rafRef = useRef(null)            // meter: animation frame
  const levelRef = useRef(0)             // meter: peak RMS heard while recording
  const meterFramesRef = useRef(0)       // meter: frames it actually read (0 = it never ran)
  const micNameRef = useRef('')          // the microphone the browser gave us, for the error
  const loadedRef = useRef(undefined)   // which chat's messages are currently displayed
  const activeIdRef = useRef(activeId)  // freshest activeId for async persistence
  const messagesRef = useRef(messages)  // freshest history for building the working copy
  const pendingRef = useRef(null)       // a send pressed before the model list arrived
  const draftIdRef = useRef(null)       // a new chat's id, before its first save
  const busyRef = useRef(false)         // a turn is streaming (read from listeners)
  const waitingReports = useRef([])     // reports that arrived mid-turn, added when it ends

  useEffect(() => { activeIdRef.current = activeId }, [activeId])

  // Reading aloud: shown while it speaks, and quiet when the page is left.
  useEffect(() => {
    const off = speech.onSpeaking(setSpeaking)
    return () => { off(); speech.stop() }
  }, [])

  // the URL is the source of truth for which chat is open, so a refresh (or a
  // shared/bookmarked link) restores that chat instead of dropping to a new one.
  useEffect(() => { setActiveId(chatId || null) }, [chatId, setActiveId])
  useEffect(() => { messagesRef.current = messages }, [messages])

  useEffect(() => {
    // All three at once. The models and accounts used to wait for the prefs to
    // come back first, two round trips in a row, and the composer stayed
    // disabled for all of it. The saved choice is applied when both are in.
    const prefsP = api.getPrefs().catch(() => null)
      .then((p) => p || { chat_model: null, chat_accounts: [] })

    api.getAIConfig().then(async (r) => {
      // Whatever this edition offers: the branded tiers on cloud, the models
      // the user picked from their own providers on a Community box. Same
      // shape either way, so nothing here has to know which.
      const avail = (r.models || []).filter((m) => m.available)
      const saved = await prefsP
      setModels(avail)
      const savedOk = saved.chat_model && avail.some((m) => m.key === saved.chat_model)
      setModel(savedOk ? saved.chat_model : (avail[0]?.key || ''))
    }).catch(() => {}).finally(() => setCfgLoaded(true))

    // Every account the app may trade, whichever broker holds it. The two
    // brokers used to be assembled separately here, each with its own idea of
    // what an account looks like; the canonical shape was already identical,
    // so one list is all this ever needed.
    api.getTradableAccounts().then(async ({ accounts: p }) => {
      const saved = await prefsP
      setPool(p)
      // A tick made while the fresh list was on its way is the user's, and wins.
      if (!touchedAccounts.current) setChatAccounts(pickChatAccounts(p, saved))
    }).catch(() => {}).finally(() => setAcctsLoaded(true))
  }, [])

  useEffect(() => {
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [messages])

  // close the mobile account picker on an outside click
  useEffect(() => {
    if (!acctOpen) return
    const onDoc = (e) => { if (acctRef.current && !acctRef.current.contains(e.target)) setAcctOpen(false) }
    document.addEventListener('mousedown', onDoc)
    return () => document.removeEventListener('mousedown', onDoc)
  }, [acctOpen])

  // load the active chat when it changes (sidebar click / New chat)
  useEffect(() => {
    if (loadedRef.current === activeId) return
    loadedRef.current = activeId
    speech.stop()                        // another chat opened: its reading ends
    if (!activeId) { setMessages([]); draftIdRef.current = null; return }
    api.getChat(activeId)
      .then((c) => setMessages(c.messages || []))
      .catch(() => { navigate('/dashboard', { replace: true }) })   // gone/invalid → new chat
  }, [activeId, navigate])

  // The id this conversation goes by. A new chat is only saved after its first
  // reply, but what that first turn schedules must know where to report back,
  // so it gets its id here and keeps it when it is saved.
  function chatKey() {
    if (activeIdRef.current) return activeIdRef.current
    if (!draftIdRef.current) draftIdRef.current = newChatId()
    return draftIdRef.current
  }

  // Reports that came in while a turn was streaming go after it.
  function withReports(msgs) {
    const have = new Set(msgs.map((m) => m.id).filter(Boolean))
    const add = waitingReports.current.filter((m) => !have.has(m.id))
    waitingReports.current = []
    return add.length ? [...msgs, ...add] : msgs
  }

  // A scheduled action from this chat ran and the assistant wrote what happened
  // into it on the server. Shown at once if this chat is open; otherwise it is
  // simply there next time the chat is opened.
  useEffect(() => onChatReport(async (id) => {
    // '*': something this chat set up changed; look at whichever chat is open
    const cid = id === '*' ? activeIdRef.current : id
    if (!cid || cid !== activeIdRef.current) return
    let c
    try { c = await api.getChat(cid) } catch { return }
    if (cid !== activeIdRef.current) return
    const have = new Set([...messagesRef.current, ...waitingReports.current].map((m) => m.id).filter(Boolean))
    const fresh = (c.messages || []).filter((m) => m && m.report && m.id && !have.has(m.id))
    if (!fresh.length) return
    if (busyRef.current) { waitingReports.current.push(...fresh); return }
    setMessages([...messagesRef.current, ...fresh])
  }), [])

  // save the finished conversation (explicit, not an effect, so no races)
  async function persist(msgs) {
    try {
      if (activeIdRef.current) {
        await api.updateChat(activeIdRef.current, { messages: msgs })
      } else {
        const first = msgs.find((m) => m.role === 'user')
        const title = (first?.text || 'New chat').slice(0, 48)
        const c = await api.createChat(title, msgs, draftIdRef.current)
        draftIdRef.current = null
        loadedRef.current = c.id
        activeIdRef.current = c.id
        setActiveId(c.id)
        navigate('/dashboard/' + c.id, { replace: true })   // give the new chat a permanent link
      }
      refreshChats()
    } catch { /* ignore */ }
  }

  // opts.voice: it was asked by voice, so the reply is also read aloud (opts.lang: the language spoken).
  async function send(promptText, opts = {}) {
    const text = (promptText ?? input).trim()
    // Sent before the model list arrived: held, and sent the moment it does,
    // rather than silently doing nothing.
    if (text && !model && !cfgLoaded) { pendingRef.current = { text: promptText, opts }; return }
    if (!text || busy || !model) return
    if (locked) { navigate('/billing'); return }   // no subscription → send them to Plans

    // A new question ends the reading of the last answer. Asked by voice, this answer is read.
    speech.stop()
    const voice = opts.voice ? speech.reader(opts.lang) : null
    if (opts.voice && !speech.supported()) setVoiceError('This browser cannot read replies aloud, so the reply is shown as text only.')

    const base = messagesRef.current                 // displayed history so far
    const userMsg = { role: 'user', text }
    const assistant = { role: 'assistant', thinking: '', text: '', actions: [], memory: [], error: null, done: false }
    const render = () => setMessages([...base, userMsg, { ...assistant, actions: assistant.actions.slice() }])
    render()
    setInput('')
    setBusy(true)
    busyRef.current = true

    // If a chart is on screen, photograph it before the question goes out, so
    // "analyse this chart" has the chart, their drawings included, to analyse.
    // Awaited: the tool runs server-side during this same request, so a picture
    // that arrives afterwards is a picture of the previous question.
    await captureChart(api)

    const apiMessages = [...base, userMsg].map((m) => ({
      role: m.role,
      content: m.role === 'user' ? m.text : (m.text && m.text.trim() ? m.text : '(completed actions)'),
    }))

    // mutate the single local assistant object, then re-render from it
    function onEvent(ev) {
      if (ev.type === 'thinking') assistant.thinking += ev.text
      else if (ev.type === 'text') assistant.text += ev.text
      else if (ev.type === 'tool_call') assistant.actions.push({ id: ev.id, name: ev.name, input: ev.input, result: null })
      else if (ev.type === 'tool_result') { const a = assistant.actions.find((x) => x.id === ev.id); if (a) a.result = ev.result }
      else if (ev.type === 'memory') assistant.memory = [...(assistant.memory || []), ev.note]
      else if (ev.type === 'error') assistant.error = ev.error
      if (voice) {
        if (ev.type === 'text') voice.feed(assistant.text)
        else if (ev.type === 'tool_call') voice.pause()      // a sentence may end where a tool starts
      }
      render()
    }

    const controller = new AbortController()
    abortRef.current = controller
    try {
      await api.agentChat(
        { model, messages: apiMessages, accounts: chatAccounts, chat_id: chatKey() },
        onEvent,
        controller.signal,
      )
    } catch (e) {
      if (e.name !== 'AbortError') {
        assistant.error = e.message
        // Keep what they typed so a dropped connection costs a click, not the
        // message. Losing somebody's question because the server restarted is
        // the part that actually stings.
        if (e.code === 'stream_dropped') assistant.retry = text
      }
    } finally {
      assistant.done = true
      busyRef.current = false
      if (voice && !controller.signal.aborted) voice.finish(assistant.text, assistant.error)
      const finalMsgs = withReports([...base, userMsg, { ...assistant, actions: assistant.actions.slice() }])
      setMessages(finalMsgs)
      setBusy(false)
      abortRef.current = null
      persist(finalMsgs)
      // Something set to run later: look for its report around then.
      for (const a of assistant.actions || []) {
        const at = a.name === 'schedule_action' && a.result?.run_at ? Date.parse(a.result.run_at) : NaN
        if (!Number.isNaN(at)) expectAlert(at)
      }
      billingChanged()   // credits were spent → refresh the meter
      if ((assistant.actions || []).some((a) => String(a.name).startsWith('autopilot_'))) {
        window.dispatchEvent(new Event('goals-changed'))
        setGoalTick((t) => t + 1)
      }
      // The assistant cannot start a goal. It asks, and the dialog opens here once its
      // reply has finished, for the user to read and press.
      // A reply cut off after the tool ran still set the question: ask it anyway.
      const asks = asksIn(assistant.actions)
      const asking = promptIn(assistant.actions)
      if (!controller.signal.aborted) {
        if (asking && !asks.length) setGoalPrompt(asking)
        else if (asks.length) setGoalAsk(asks[asks.length - 1])
      }
    }
  }

  // A chart read itself. It goes into the transcript as a real exchange, asked
  // and answered: so the next question can refer to it ("so should I enter?")
  // and the assistant has the reading in front of it. A result that only
  // appeared on screen would be invisible to the very next turn.
  useEffect(() => onAnalysed((out) => {
    if (!out) return
    const where = [out.symbol, out.timeframe].filter(Boolean).join(' ')
    const drew = out.drawings
      ? ` My ${out.drawings} drawing${out.drawings > 1 ? 's are' : ' is'} on it.`
      : ''
    const userMsg = { role: 'user', text: `Analyse the ${where} chart I am looking at.${drew}` }
    // Which model actually looked, when it was not the one they chose. Said in
    // the reply rather than swallowed, an analysis from a substitute model is
    // a fact they are entitled to.
    const note = (out.note || '').trim()
    const reply = {
      role: 'assistant', thinking: '', actions: [], memory: [], done: true,
      text: out.error ? '' : ((out.analysis || '') + (note ? `\n\n*${note}*` : '')),
      error: out.error || null,
    }
    // Appended from the ref, not inside a state updater: persisting is a side
    // effect, and React calls updaters twice in development.
    const next = [...messagesRef.current, userMsg, reply]
    setMessages(next)
    persist(next)
  }), [])

  // A question handed over from somewhere else, "Analyse this" on an alert.
  //
  // Parked rather than sent straight away: that click usually NAVIGATES here, so
  // this component is still mounting when the ask happens, and it cannot send
  // anything until a model is loaded and nothing else is in flight. So it is
  // held and drained by the effect below, which is also what makes it survive
  // arriving before either is true.
  // STATE, not a ref. A ref was the bug: the bell lives in the navbar, so the
  // click usually happens while this page is already mounted, nothing
  // navigates, no state changes, and an effect keyed on a ref never re-runs. The
  // question sat there and was never sent.
  const [asked, setAsked] = useState(null)
  useEffect(() => {
    const first = takePending()
    if (first) setAsked(first)
    return onAsk(() => setAsked(takePending()))
  }, [])

  useEffect(() => {
    if (!asked || !model || busy) return
    setAsked(null)
    send(asked)
  }, [asked, model, busy])

  function stop() {
    abortRef.current?.abort()
    speech.stop()
  }

  function changeModel(v) {
    setModel(v)
    api.setPrefs({ chat_model: v }).catch(() => {})
  }

  const brokerOf = (num) =>
    (pool.find((a) => a.account_number === num)?.broker)

  function toggleAccount(num) {
    const on = chatAccounts.includes(num)
    const next = on ? chatAccounts.filter((x) => x !== num) : [...chatAccounts, num]
    touchedAccounts.current = true
    setChatAccounts(next)
    api.setPrefs({ chat_accounts: next }).catch(() => {})
    // Link to the live panel: the account you just picked becomes THE active one
    // (the most recent input change wins); deselecting the active one falls back to
    // another still-selected account.
    if (!on) setActiveAccount(num, { broker: brokerOf(num) })
    else if (num === sharedActive && next.length) setActiveAccount(next[next.length - 1], { broker: brokerOf(next[next.length - 1]) })
  }

  // A change made in the live panel selects that account in the composer too.
  useEffect(() => {
    if (sharedActive == null || chatAccounts.includes(sharedActive)) return
    if (!pool.some((a) => a.account_number === sharedActive)) return
    const next = [...chatAccounts, sharedActive]
    setChatAccounts(next)
    api.setPrefs({ chat_accounts: next }).catch(() => {})
  }, [sharedActive, pool, chatAccounts])

  // They answered the prompt, and the goal is set up. It goes into the conversation, with
  // its card, and Accept and activate opens.
  function goalPromptAnswered(result, { freedom, where }) {
    setGoalPrompt(null)
    const how = [freedom === 'full autonomy' ? 'with full autonomy' : freedom ? 'approving each trade' : '',
                 where === 'telegram' ? 'updating you on Telegram' : where ? 'updating you here' : ''].filter(Boolean).join(', ')
    const line = `Set up${how ? ` ${how}` : ''}. Press Accept and activate to start it.`
    const next = [...messagesRef.current, { role: 'assistant', thinking: '', text: line, memory: [], done: true,
      actions: [{ id: `setup-${Date.now()}`, name: 'autopilot_start', input: {}, result }] }]
    setMessages(next)
    persist(next)
    window.dispatchEvent(new Event('goals-changed'))
    setGoalAsk(result.activation)
  }

  // The press happened. It goes into the conversation as a line, so the next turn knows.
  function goalAccepted(r) {
    setGoalAsk(null)
    setGoalTick((t) => t + 1)
    const next = [...messagesRef.current, { role: 'assistant', thinking: '', text: r.note, actions: [], memory: [], done: true }]
    setMessages(next)
    persist(next)
  }

  function onKeyDown(e) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      send()
    }
  }

  // grow the textarea with its content (up to the CSS max-height, then it scrolls).
  // When empty, clear the inline height so the CSS single-line height applies, an
  // inline height would otherwise win over CSS and leave the box deformed/too tall.
  useEffect(() => {
    const el = inputRef.current
    if (!el) return
    if (!input) { el.style.height = ''; setMultiline(false); return }
    el.style.height = 'auto'
    const h = el.scrollHeight
    el.style.height = Math.min(h, 200) + 'px'
    setMultiline(h > 55)   // more than one line → button drops to the bottom
  }, [input, recording])

  // ── voice input (Whisper) ───────────────────────────────────────────────
  function pickMime() {
    const cands = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus']
    if (typeof MediaRecorder !== 'undefined' && MediaRecorder.isTypeSupported) {
      for (const c of cands) { if (MediaRecorder.isTypeSupported(c)) return c }
    }
    return ''
  }

  async function startRecording() {
    setVoiceError(null)
    speech.stop()                          // speaking over the reading ends it
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setVoiceError('Voice input needs a secure (https/localhost) context and a supported browser.')
      return
    }
    // The level meter's audio engine is made NOW, inside the press. Made after waiting for the
    // microphone (and its permission prompt) a browser starts it paused, the meter then reads
    // pure silence however loud the voice, and every recording was refused as "No speech".
    const ac = makeAudioContext()
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true },
      })
      streamRef.current = stream
      micNameRef.current = stream.getAudioTracks()[0]?.label || ''
      startMeter(stream, ac)               // watch the actual mic level (detect silence)
      const mime = pickMime()
      const mr = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream)
      chunksRef.current = []
      mr.ondataavailable = (e) => { if (e.data && e.data.size) chunksRef.current.push(e.data) }
      mr.onstop = onRecordingStop
      mr.start(200)                        // flush chunks every 200ms (reliable capture)
      recorderRef.current = mr
      setRecording(true)
    } catch {
      try { ac?.close() } catch { /* noop */ }
      setVoiceError('Microphone access was blocked.')
      setRecording(false)
    }
  }

  function makeAudioContext() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext
      return AC ? new AC() : null
    } catch { return null }
  }

  function startMeter(stream, ac) {
    levelRef.current = 0
    meterFramesRef.current = 0
    try {
      if (!ac) return
      audioCtxRef.current = ac
      if (ac.state !== 'running') ac.resume().catch(() => {})
      const analyser = ac.createAnalyser()
      analyser.fftSize = 512
      ac.createMediaStreamSource(stream).connect(analyser)
      const buf = new Uint8Array(analyser.fftSize)
      const tick = () => {
        // Only frames read while the engine runs count: a paused one hands back silence.
        if (ac.state === 'running') {
          analyser.getByteTimeDomainData(buf)
          let sum = 0
          for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v }
          const rms = Math.sqrt(sum / buf.length)
          if (rms > levelRef.current) levelRef.current = rms
          meterFramesRef.current += 1
        }
        rafRef.current = requestAnimationFrame(tick)
      }
      tick()
    } catch { /* metering is best-effort */ }
  }

  function stopMeter() {
    if (rafRef.current) { cancelAnimationFrame(rafRef.current); rafRef.current = null }
    if (audioCtxRef.current) { try { audioCtxRef.current.close() } catch { /* noop */ } audioCtxRef.current = null }
  }

  function stopTracks() {
    stopMeter()
    if (streamRef.current) { streamRef.current.getTracks().forEach((t) => t.stop()); streamRef.current = null }
  }

  function stopRecording() {              // finish → transcribe → send
    speech.unlock()                        // inside the tap: iPhone and iPad only speak after one
    const mr = recorderRef.current
    if (mr && mr.state !== 'inactive') { try { mr.requestData() } catch { /* noop */ } mr.stop() }
    else { setRecording(false); stopTracks() }
  }

  function cancelRecording() {            // discard, don't transcribe
    const mr = recorderRef.current
    chunksRef.current = []
    if (mr && mr.state !== 'inactive') { mr.onstop = null; mr.stop() }
    setRecording(false)
    stopTracks()
  }

  async function onRecordingStop() {
    setRecording(false)
    const level = levelRef.current          // peak mic level heard (0 = silence)
    // Did the meter actually listen? About a third of a second of frames. If it never ran,
    // its silence means nothing, and the recording goes to be transcribed, where silence is
    // caught anyway (Whisper's "you" / "thank you" below).
    const metered = meterFramesRef.current >= 20
    stopTracks()
    const mr = recorderRef.current
    const chunks = chunksRef.current
    const blob = chunks.length ? new Blob(chunks, { type: mr?.mimeType || chunks[0].type || 'audio/webm' }) : null
    if (!blob || blob.size < 1200) {
      setVoiceError('That was too short to hear anything. Hold the mic a moment longer and try again.')
      return
    }
    // no real audio → don't send Whisper's silence hallucination ("you"/"thank you")
    if (metered && level < 0.008) {
      // Name the microphone the browser used: the usual cause is a different one than the
      // one being spoken into (a headset, a camera, a virtual device).
      const mic = micNameRef.current
      setVoiceError(mic
        ? `No speech heard from "${mic}". If that is not the microphone you are speaking into, choose yours in the browser's site settings, and check it is unmuted.`
        : 'No speech detected: check your microphone is on and unmuted, then try again.')
      return
    }
    setTranscribing(true)
    try {
      const { text, language } = await api.transcribe(blob)
      const t = (text || '').trim()
      const bare = t.toLowerCase().replace(/[.!?,…]/g, '').trim()
      if (!t || (t.length <= 18 && WHISPER_HALLUCINATIONS.has(bare))) {
        setVoiceError('Didn’t catch any speech, please try again.')
      } else {
        setInput(t); send(t, { voice: true, lang: language })   // show what was heard, send it, read the reply
      }
    } catch (e) {
      setVoiceError(e.message || 'Transcription failed.')
    } finally {
      setTranscribing(false)
    }
  }

  const noModels = models.length === 0
  // only surface the "no model" message once the config has actually loaded,
  // otherwise it flashes on every reload before getAIConfig resolves.
  const noModelsReady = cfgLoaded && noModels
  // Usable from the first paint. It used to stay disabled until the model list
  // had loaded; now only a list that has loaded EMPTY, or no subscription, does.
  const composerDisabled = noModelsReady || locked
  useEffect(() => {
    if (!cfgLoaded || !pendingRef.current) return
    const p = pendingRef.current
    pendingRef.current = null
    if (model) send(p.text, p.opts)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cfgLoaded, model])
  const isEmpty = messages.length === 0

  // Starters for the empty chat, from the desk as it is now: open positions on
  // the account in use and the next high-impact release today.
  const starterAccount = sharedActive || chatAccounts[0] || null
  const [starterList, setStarterList] = useState(null)
  useEffect(() => {
    if (!isEmpty || !acctsLoaded) return undefined
    let live = true
    starters(starterAccount).then((l) => { if (live) setStarterList(l) }).catch(() => { if (live) setStarterList([]) })
    return () => { live = false }
  }, [isEmpty, acctsLoaded, starterAccount])

  // account chips + hint ABOVE the input, then the input, reused in both the
  // centered empty state and the pinned-bottom state
  const composer = (
    <>
      {isEmpty && (
        <>
      <div className="chat-controls">
        {!acctsLoaded
          ? /* reserve the row's space with ghost chips so real chips don't shift the UI */
            [0, 1].map((i) => <span key={i} className="acct-chip--ghost live-ghost" aria-hidden="true" />)
          : pool.map((a) => {
              const on = chatAccounts.includes(a.account_number)
              return (
                <button key={a.account_number}
                        className={`acct-chip ${on ? 'acct-chip--on' : ''}`}
                        onClick={() => toggleAccount(a.account_number)}
                        title={`${a.account_type} · ${a.is_real ? 'Real' : 'Demo'}`}>
                  {on && <Check size={12} strokeWidth={2.5} />}
                  {/* The pool mixes brokers, so the number alone is ambiguous. */}
                  <BrokerLogo size={15} broker={a.broker} src={a.logo} />
                  {a.account_number}
                  <span className="acct-chip-tag">{a.is_real ? 'Real' : 'Demo'}</span>
                </button>
              )
            })}
      </div>
      <p className="chat-hint">Hexapus can place real trades. Review actions carefully.</p>
        </>
      )}
      <div className={'chat-composer' + (isEmpty ? ' chat-composer--empty' : '') + (recording ? ' chat-composer--rec' : '') + (multiline ? ' chat-composer--multiline' : '')}>
        {/* mobile only: accounts icon on the left opens the account picker */}
        <div className="chat-acct-wrap" ref={acctRef}>
          <button type="button" className={'chat-acct-btn' + (acctOpen ? ' chat-acct-btn--open' : '')}
                  onClick={() => setAcctOpen((o) => !o)} title="Choose accounts" aria-label="Choose accounts">
            <Wallet size={18} strokeWidth={1.9} />
            {chatAccounts.length > 0 && <span className="chat-acct-badge">{chatAccounts.length}</span>}
          </button>
          {acctOpen && (
            <div className="chat-acct-pop">
              <div className="chat-acct-pop-head">Accounts</div>
              {pool.length === 0 ? (
                <div className="chat-acct-empty">No accounts connected</div>
              ) : pool.map((a) => {
                const on = chatAccounts.includes(a.account_number)
                return (
                  <button key={a.account_number} type="button"
                          className={'chat-acct-opt' + (on ? ' chat-acct-opt--on' : '')}
                          onClick={() => toggleAccount(a.account_number)}>
                    <span className="chat-acct-check">{on && <Check size={13} strokeWidth={3} />}</span>
                    <BrokerLogo size={16} broker={a.broker} src={a.logo} />
                    <span className="chat-acct-num">{a.account_number}</span>
                    <span className="chat-acct-tag">{a.is_real ? 'Real' : 'Demo'}</span>
                  </button>
                )
              })}
            </div>
          )}
        </div>
        {recording ? (
          <div className="chat-recording">
            <span className="rec-wave" aria-hidden="true"><i /><i /><i /><i /><i /></span>
            <span className="rec-label">Listening… tap ✓ to send</span>
            <button className="rec-cancel" onClick={cancelRecording} title="Cancel">
              <X size={16} strokeWidth={2} />
            </button>
          </div>
        ) : (
          <textarea
            ref={inputRef}
            className="chat-input"
            placeholder={locked ? 'Subscribe to chat with Hexapus…' : noModelsReady ? 'Connect an AI provider to start…' : 'Message Hexapus…'}
            value={input}
            rows={1}
            disabled={composerDisabled}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
          />
        )}
        {busy ? (
          <button className="chat-send chat-send--stop" onClick={stop} title="Stop">
            <Square size={15} strokeWidth={2} fill="currentColor" />
          </button>
        ) : recording ? (
          <button className="chat-send chat-send--rec" onClick={stopRecording} title="Send voice">
            <Check size={19} strokeWidth={2.5} />
          </button>
        ) : transcribing ? (
          <button className="chat-send chat-send--go" disabled title="Transcribing">
            <span className="chat-spinner" />
          </button>
        ) : input.trim() ? (
          <button className="chat-send chat-send--go" onClick={() => send()} title="Send">
            <ArrowRight size={19} strokeWidth={2.25} />
          </button>
        ) : (
          <button className="chat-send chat-send--mic" onClick={startRecording}
                  disabled={composerDisabled} title="Voice input">
            <Mic size={19} strokeWidth={2} />
          </button>
        )}
      </div>
      {voiceError && <div className="chat-voice-error">{voiceError}</div>}
      {speaking && !recording && (
        <div className="chat-speaking" role="status">
          <span className="speak-wave" aria-hidden="true"><i /><i /><i /><i /></span>
          <span>Reading the reply aloud</span>
          <button type="button" className="chat-speaking-stop" onClick={() => speech.stop()}>
            <Square size={9} strokeWidth={2} fill="currentColor" /> Stop
          </button>
        </div>
      )}
    </>
  )

  // The model selector lives in the topbar, right of the "Chat" title.
  const modelSelector = (
    <Dropdown
      className="topbar-model"
      value={model}
      onChange={changeModel}
      disabled={noModels}
      align="left"
      placeholder={noModelsReady ? 'No models: add in Connections' : 'Select model'}
      options={models.map((m) => ({ value: m.key, label: m.name }))}
    />
  )

  return (
    <DashboardLayout title="Chat" titleExtra={modelSelector} flush>
      <div className="chat">
        {isEmpty ? (
          <div className="chat-center">
            {locked ? (
              <div className="alert alert--warn chat-config" style={{ maxWidth: 620 }}>
                <AlertTriangle size={16} strokeWidth={1.75} />
                <span>Your account is view-only, no active subscription. <Link to="/billing">Choose a plan</Link> to start chatting and trading with Hexapus.</span>
              </div>
            ) : noModelsReady ? (
              <div className="alert alert--warn chat-config" style={{ maxWidth: 620 }}>
                <AlertTriangle size={16} strokeWidth={1.75} />
                <span>No AI model configured. Connect a provider and pick a model in <Link to="/connections">Connections</Link>.</span>
              </div>
            ) : (
              <div className="chat-welcome">
                {/* Hexapus itself, awake and following the pointer, where the
                    conversation starts. */}
                <div className="chat-welcome-bot"><EntryBot size={132} track label="Hexapus" /></div>
                <h2>How can I help you trade?</h2>
                <p>Ask in plain language. I can read prices, open and manage positions, and act across your selected accounts.</p>
              </div>
            )}
            <div className="chat-composer-wrap chat-composer-wrap--inline">{composer}</div>
            {!noModelsReady && !locked && (
              <div className="chat-examples">
                {/* Ghosts hold the row's place while the desk is read, so the
                    composer does not jump when the real ones arrive. */}
                {starterList === null && [0, 1, 2].map((i) => (
                  <span key={i} className="chat-example chat-example--ghost live-ghost" aria-hidden="true" />
                ))}
                {(starterList || []).map((s) => (
                  <button key={s.text} className={'chat-example chat-example--' + s.kind}
                          onMouseDown={(e) => e.preventDefault()}   /* keep input focused so the click registers */
                          onClick={() => send(s.text)}>
                    <span>{s.text}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : (
          <>
            <div className="chat-scroll" ref={scrollRef}>
              <div className="chat-thread">
                {messages.map((m, i) => (
                  <Message key={i} m={m} busy={busy && i === messages.length - 1} onOption={send} onRetry={send}
                           onGoalAsk={setGoalAsk} goalTick={goalTick} accounts={pool}
                           soleAccount={chatAccounts.length === 1 ? chatAccounts[0] : undefined}
                           onGoalPrompt={i === messages.length - 1 ? setGoalPrompt : null} />
                ))}
              </div>
            </div>
            <div className="chat-composer-wrap">{composer}</div>
          </>
        )}
      </div>
      {goalAsk && <GoalActivateModal ask={goalAsk} onClose={() => setGoalAsk(null)} onDone={goalAccepted}
                                     onChanged={() => setGoalTick((t) => t + 1)} />}
      {goalPrompt && <GoalSetupPrompt prompt={goalPrompt} onClose={() => setGoalPrompt(null)} onDone={goalPromptAnswered} />}
    </DashboardLayout>
  )
}

function TradeCard({ trade, onPlace }) {
  const buy = String(trade.side).toLowerCase() === 'buy'
  const conf = Math.max(0, Math.min(5, Math.round(Number(trade.confidence) || 0)))
  const Level = ({ label, v }) => (v == null || v === 0 ? null : (
    <div className="trade-card-lvl"><span>{label}</span><b>{v}</b></div>
  ))
  return (
    <div className="trade-card">
      <div className="trade-card-head">
        {/* Say LIMIT / STOP on the card. "SELL" on a retest setup reads as
            "sell now", which is the one thing it must not do. */}
        <span className={'trade-card-side trade-card-side--' + (buy ? 'buy' : 'sell')}>
          {orderWord(trade).toUpperCase() || (buy ? 'BUY' : 'SELL')}
        </span>
        <InstrumentFlag symbol={trade.symbol} />
        <span className="trade-card-sym">{trade.symbol}</span>
        {trade.volume ? <span className="trade-card-vol">{trade.volume} lots</span> : null}
        {conf > 0 && (
          <span className="trade-card-stars" title={`Confidence ${conf} / 5`}>
            {[1, 2, 3, 4, 5].map((i) => (
              <Star key={i} size={15} strokeWidth={1.75}
                    fill={i <= conf ? 'currentColor' : 'none'}
                    className={'trade-card-star' + (i <= conf ? ' trade-card-star--on' : '')} />
            ))}
          </span>
        )}
      </div>
      <div className="trade-card-levels">
        <Level label="Entry" v={trade.entry} />
        <Level label="Stop" v={trade.sl} />
        <Level label="Target" v={trade.tp} />
      </div>
      {trade.at && (
        <div className="trade-card-when">
          <Clock size={14} strokeWidth={2} />
          <span>Opens {whenLabel(trade.at)}</span>
        </div>
      )}
      {trade.rationale && <p className="trade-card-note">{trade.rationale}</p>}
      <button className="btn btn--primary trade-card-btn" onClick={() => onPlace(trade)}>
        {trade.at
          ? <><Clock size={15} strokeWidth={2} /> Schedule this trade</>
          : <><Zap size={15} strokeWidth={2} /> Place this trade</>}
      </button>
    </div>
  )
}

// An id for a chat that is not saved yet. randomUUID only exists on https or
// localhost, and a Community box is often reached over plain http.
function newChatId() {
  try { if (window.crypto?.randomUUID) return window.crypto.randomUUID() } catch { /* not a secure page */ }
  const b = window.crypto.getRandomValues(new Uint8Array(16))
  b[6] = (b[6] & 0x0f) | 0x40
  b[8] = (b[8] & 0x3f) | 0x80
  const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}

// Orders a message put on (a trade, or a pending order), grouped by instrument,
// with every account each went on. A scheduled order that fired counts too: its
// report message carries the same place_order card.
const OPENS = new Set(['place_order', 'pending_order'])
function openedIn(actions, soleAccount) {
  const out = []
  for (const a of actions || []) {
    const r = a.result
    if (!OPENS.has(a.name) || !r || typeof r !== 'object' || r.error) continue
    if (!(r.order || r.ok || r.position_id || r.ticket || r.ticket_id)) continue
    const sym = a.input?.symbol
    if (!sym) continue
    // The account is filled in by the app when the model left it out and only
    // one was selected, after this card's input was recorded.
    const acct = a.input?.account ?? soleAccount
    let g = out.find((x) => x.symbol.toUpperCase() === String(sym).toUpperCase())
    if (!g) { g = { symbol: String(sym), accounts: [] }; out.push(g) }
    if (acct != null && !g.accounts.some((x) => String(x) === String(acct))) g.accounts.push(acct)
  }
  return out
}

// The chart of what was just opened: the account's own entry, stop and target
// drawn on it. It loads its candles when it comes into view, like any chat
// chart. Several accounts on one instrument share one chart, switched by chip,
// since each account's levels differ.
function PositionChart({ symbol, accounts, pool = [] }) {
  const [acct, setAcct] = useState(accounts[0])
  const spec = useMemo(() => ({ symbol, timeframe: 'M15', count: 150, account: acct }), [symbol, acct])
  return (
    <div className="pos-chart">
      {accounts.length > 1 && (
        <div className="pos-chart-accts">
          {accounts.map((a) => {
            const p = pool.find((x) => String(x.account_number) === String(a))
            const on = String(a) === String(acct)
            return (
              <button key={a} type="button" className={'acct-chip' + (on ? ' acct-chip--on' : '')}
                      onClick={() => setAcct(a)}
                      title={p ? `${p.account_type} · ${p.is_real ? 'Real' : 'Demo'}` : undefined}>
                {on && <Check size={12} strokeWidth={2.5} />}
                {p && <BrokerLogo size={15} broker={p.broker} src={p.logo} />}
                {a}
              </button>
            )
          })}
        </div>
      )}
      {/* Remounted per account: a chart with no candles yet loads them on view. */}
      <TradeChart key={`${symbol}:${acct}`} spec={spec} />
    </div>
  )
}

function Message({ m, busy, onOption, onRetry, onGoalAsk, goalTick, onGoalPrompt, accounts, soleAccount }) {
  if (m.role === 'user') {
    return (
      <div className="msg msg--user">
        <div className="msg-bubble"><FlaggedText>{m.text}</FlaggedText></div>
      </div>
    )
  }

  const { body: optBody, options } = extractOptions(m.text)
  const { body, trades } = extractTrades(optBody)
  const empty = !m.thinking && !m.actions.length && !body && !trades.length && !m.error
  // charts the agent drew this turn are shown in the message itself, not buried
  // in the collapsed tool activity
  const charts = (m.actions || [])
    .filter((a) => a.name === 'show_chart' && a.result && a.result.chart)
    .map((a) => a.result)
  // what this turn scheduled or set to watch: a live card with a countdown,
  // not a line buried in the collapsed tool activity
  const scheduled = scheduledIn(m.actions)
  // what this message opened, charted, unless it already drew that chart itself
  const shown = (s) => charts.some((c) => {
    const a = String(c.symbol || '').toUpperCase()
    const b = s.toUpperCase()
    return a.startsWith(b) || b.startsWith(a)
  })
  const opened = openedIn(m.actions, soleAccount).filter((o) => !shown(o.symbol))
  return (
    <div className="msg msg--assistant">
      {/* Hexapus answers in person. Its eyes say which way a read leans, and
          anything that is not a read gets its pleased face, never a random
          frown beside a long setup. */}
      <div className="msg-av" aria-hidden="true">
        <EntryBot size={30} headOnly busy={busy} mood={busy ? undefined : readMood(body, trades)} />
      </div>
      <div className="msg-main">
      {m.report && (
        <div className="msg-report-tag"><Clock size={12} strokeWidth={2} /> Scheduled action report</div>
      )}
      <Activity m={m} busy={busy} hasBody={!!body} />

      {charts.map((c, i) => <TradeChart key={`${c.symbol}-${c.timeframe}-${i}`} spec={c} />)}

      {body ? <div className="msg-md" dangerouslySetInnerHTML={md(body)} /> : null}

      {scheduled.length > 0 && <ScheduleCard items={scheduled} accounts={accounts} />}

      {opened.map((o) => <PositionChart key={o.symbol} symbol={o.symbol} accounts={o.accounts} pool={accounts} />)}

      {trades.map((t, i) => <TradeCard key={i} trade={t} onPlace={(tr) => onOption(buildTradeCmd(tr))} />)}

      {asksIn(m.actions).map((a) => <GoalCard key={a.goal_id} ask={a} tick={goalTick} onOpen={onGoalAsk} />)}
      {/* Only on the latest message: once it is answered, the conversation has moved on. */}
      {onGoalPrompt && promptIn(m.actions) && <GoalPromptCard prompt={promptIn(m.actions)} onOpen={onGoalPrompt} />}

      {options.length > 0 && (
        <div className="msg-options">
          {options.map((o) => (
            <button key={o} className="msg-option" onClick={() => onOption(o)}>{o}</button>
          ))}
        </div>
      )}

      {m.error && (
        <div className="alert alert--danger" style={{ marginTop: 8 }}>
          <span>{m.error}</span>
          {m.retry && onRetry && (
            <button className="alert-retry" onClick={() => onRetry(m.retry)}>Send it again</button>
          )}
        </div>
      )}

      {m.memory && m.memory.length > 0 && (
        <div className="msg-memory">
          <Brain size={12} strokeWidth={1.75} />
          <span>Saved to memory: {m.memory.join(' · ')}</span>
        </div>
      )}

      {empty && busy && <div className="msg-typing"><span /><span /><span /></div>}
      </div>
    </div>
  )
}

// Which way a reply leans, for the face beside it. A trade card is the surest
// sign; otherwise only a reply that STARTS with its verdict counts, the way a
// read is written ("Bearish, medium conviction."), so a sentence that merely
// mentions a long position does not change the face. Anything else is 'up', its
// pleased look.
const LEAN = { bullish: 'up', long: 'up', bearish: 'down', short: 'down', neutral: 'flat' }
function readMood(body, trades) {
  const sides = new Set((trades || []).map((t) => String(t.side || '').toLowerCase()))
  if (sides.size === 1 && (sides.has('buy') || sides.has('sell'))) return sides.has('buy') ? 'up' : 'down'
  const head = String(body || '').replace(/[*_#>`]/g, '').trim().slice(0, 80).toLowerCase()
  const m = /^(?:(?:read|bias|direction|verdict|view)\s*:\s*)?(bullish|bearish|neutral\b|long(?=[.,:;!)]|$)|short(?=[.,:;!)]|$))/.exec(head)
  return (m && LEAN[m[1]]) || 'up'
}

// Decide the single small grey status word for the current activity phase.
function activityLabel(m, busy, hasBody) {
  if (busy) {
    if (m.actions.some((a) => a.result === null)) return 'Actioning…'
    if (m.actions.length && !hasBody) return 'Processing…'
    if (hasBody) return 'Writing…'
    return 'Thinking…'
  }
  const n = m.actions.length
  if (n) return `Used ${n} ${n === 1 ? 'tool' : 'tools'}`
  return m.thinking ? 'Thought process' : ''
}

// Cascades the whole thinking + tool-call activity into one small grey line.
// Click to expand and see the reasoning and every tool call with its data.
function Activity({ m, busy, hasBody }) {
  const [open, setOpen] = useState(false)
  const hasDetail = m.thinking || m.actions.length
  if (!hasDetail) return null
  const label = activityLabel(m, busy, hasBody)
  return (
    <div className="activity">
      <button className="activity-head" onClick={() => setOpen((o) => !o)}>
        <span className={`activity-label ${busy ? 'activity-label--live' : ''}`}>{label}</span>
        <ChevronDown size={12} strokeWidth={2} className={`activity-caret ${open ? '' : 'closed'}`} />
      </button>
      {open && (
        <div className="activity-body">
          {m.thinking && <div className="think-body">{m.thinking}</div>}
          {m.actions.map((a) => <Action key={a.id} a={a} />)}
        </div>
      )}
    </div>
  )
}

function Action({ a }) {
  const [open, setOpen] = useState(false)
  const acc = a.input?.account
  const err = a.result && a.result.error
  const pending = a.result === null
  const cached = a.result && a.result.cached
  return (
    <div className={`action ${open ? 'action--open' : ''} ${err ? 'action--err' : ''}`}>
      <button className="action-head" onClick={() => setOpen((o) => !o)}>
        <Wrench size={13} strokeWidth={1.75} />
        <span className="action-name">{a.name}</span>
        {acc != null && <span className="action-acct">acct {acc}</span>}
        {cached && <span className="action-acct" title="Served from a 5-second cache, billed at 20%">cached</span>}
        <span className={`action-status ${pending ? 'action-status--run' : err ? 'action-status--err' : 'action-status--ok'}`}>
          {pending ? 'running…' : err ? <><X size={11} strokeWidth={3} /> failed</> : <><Check size={11} strokeWidth={3} /> done</>}
        </span>
        <ChevronDown size={13} strokeWidth={2} className={`action-caret ${open ? '' : 'closed'}`} />
      </button>
      {open && (
        <>
          <ActionArgs input={a.input} />
          {a.result != null && <ToolResult result={a.result} />}
        </>
      )}
    </div>
  )
}

function ActionArgs({ input }) {
  const entries = Object.entries(input || {}).filter(([k]) => k !== 'account')
  if (!entries.length) return null
  return (
    <div className="action-args">
      {entries.map(([k, v]) => (
        <span className="action-arg" key={k}>
          <b>{k}</b> {k === 'symbol' && <InstrumentFlag symbol={String(v)} size="sm" />} {typeof v === 'object' ? JSON.stringify(v) : String(v)}
        </span>
      ))}
    </div>
  )
}
