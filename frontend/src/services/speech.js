// Reading a reply aloud, when the question was asked by voice.
//
// The browser's own voice: no key, no credits, nothing to install, and it starts
// speaking the moment a line of the reply is written, rather than after the whole
// answer is finished and sent away to be turned into sound. The text is still shown.
//
// A reply is markdown written to be read on screen, so it is turned into speech
// line by line as it streams in: tables are read row by row, code and trade blocks
// are not read as symbols, links say their words, and the closing choices are read
// as choices.

const MAX_CHUNK = 220            // Chrome stops long utterances part-way; short ones it finishes
const listeners = new Set()
let gen = 0                      // bumps on stop: anything from an older reply is dropped
let live = []                    // utterances in flight, kept so the browser does not drop their events
let poll = null
let speakingNow = false

export function supported() {
  return typeof window !== 'undefined' && 'speechSynthesis' in window
    && typeof window.SpeechSynthesisUtterance !== 'undefined'
}

function setSpeaking(v) {
  if (v === speakingNow) return
  speakingNow = v
  for (const fn of listeners) { try { fn(v) } catch { /* a listener's problem */ } }
}

export function onSpeaking(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export const isSpeaking = () => speakingNow

// Watched rather than trusted to events alone: some browsers never send "end"
// for an utterance they could not say, and the Stop control would stay up.
function watch() {
  if (poll) return
  poll = setInterval(() => {
    const busy = window.speechSynthesis.speaking || window.speechSynthesis.pending
    setSpeaking(!!busy)
    if (!busy) { live = []; clearInterval(poll); poll = null }
  }, 250)
}

// Call inside a press. Safari on iPhone and iPad only speaks after something was
// spoken inside a tap; the reply arrives long after the tap that asked for it.
export function unlock() {
  if (!supported()) return
  try {
    const u = new window.SpeechSynthesisUtterance(' ')
    u.volume = 0
    window.speechSynthesis.speak(u)
  } catch { /* nothing to unlock */ }
}

export function stop() {
  gen += 1
  live = []
  if (supported()) { try { window.speechSynthesis.cancel() } catch { /* already quiet */ } }
  setSpeaking(false)
}

// ── which voice ─────────────────────────────────────────────────────────────
const GOOD = [/natural/i, /neural/i, /online/i, /premium/i, /enhanced/i, /google/i, /siri/i,
  /samantha|daniel|karen|moira|serena|tessa|anna|thomas|amelie|paulina|milena/i]
// The novelty voices some systems ship. Nobody wants their trade read by "Bubbles".
const SILLY = /albert|bad news|bahh|bells|boing|bubbles|cellos|good news|jester|organ|superstar|trinoids|whisper|wobble|zarvox|fred|junior|ralph|kathy|grandma|grandpa/i

let voices = []
function loadVoices() {
  try { voices = window.speechSynthesis.getVoices() || [] } catch { voices = [] }
}
if (supported()) {
  loadVoices()
  try { window.speechSynthesis.addEventListener('voiceschanged', loadVoices) } catch { /* older browsers */ }
}

const tag = (l) => String(l || '').toLowerCase().replace('_', '-')

function pickVoice(lang) {
  if (!voices.length) loadVoices()
  const nav = tag(navigator.language || 'en')
  let want = tag(lang) || nav
  const base = want.split('-')[0]
  if (!want.includes('-') && nav.split('-')[0] === base) want = nav   // their region, if the same language
  const same = voices.filter((v) => tag(v.lang).split('-')[0] === base)
  if (!same.length) return { voice: null, lang: want }
  const score = (v) => {
    let s = 0
    const i = GOOD.findIndex((r) => r.test(v.name))
    if (i >= 0) s += 100 - i * 6
    if (SILLY.test(v.name)) s -= 200
    if (tag(v.lang) === want) s += 8
    if (v.default) s += 3
    return s
  }
  const voice = same.slice().sort((a, b) => score(b) - score(a))[0]
  return { voice, lang: voice.lang || want }
}

// ── markdown into speech ────────────────────────────────────────────────────
const PAIR = /\b(XAU|XAG|EUR|USD|GBP|JPY|AUD|NZD|CAD|CHF|BTC|ETH)(USD|EUR|GBP|JPY|AUD|NZD|CAD|CHF|USDT)[a-z]{0,2}\b/g
const METAL = { XAU: 'gold', XAG: 'silver' }

function words(line, english) {
  let s = line
  s = s.replace(/!\[[^\]]*\]\([^)]*\)/g, '')                 // pictures
  s = s.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')              // links say their words
  s = s.replace(/<[^>]+>/g, ' ')                             // stray tags
  s = s.replace(/https?:\/\/\S+/g, '')                       // bare addresses
  s = s.replace(/`([^`]*)`/g, '$1')
  s = s.replace(/^\s{0,3}#{1,6}\s+/, '')                     // headings
  s = s.replace(/^\s*>\s?/, '')                              // quotes
  s = s.replace(/^\s*(?:[-*+•]|\d+[.)])\s+/, '')             // list markers
  s = s.replace(/(\*\*|__|\*|~~)(\S(?:.*?\S)?)\1/g, '$2')    // emphasis
  s = s.replace(/[*~#]/g, ' ')
  s = s.replace(/([A-Za-z])_(?=[A-Za-z])/g, '$1 ')           // risk_plan → risk plan
  s = s.replace(/\s\|\s/g, ', ')                             // "A | B | C" choices
  if (english) s = s.replace(/\bP\/L\b/g, 'P and L')
  s = s.replace(PAIR, (m, a, b) => (english && METAL[a] && b === 'USD' ? METAL[a] : `${a} ${b}`))
  s = s.replace(/\s*(?:→|->|=>)\s*/g, english ? ' to ' : ', ')
  if (english) {
    s = s.replace(/(^|[\s(])-(?=\d)/g, '$1minus ')
    s = s.replace(/(^|[\s(])\+(?=\d)/g, '$1plus ')
  }
  s = s.replace(/\s+/g, ' ').trim()
  if (s && !/[.!?:;,]$/.test(s)) s += '.'                    // a pause between lines
  return s
}

function chunks(text) {
  const out = []
  for (const sentence of text.replace(/([.!?])\s+/g, '$1\u0000').split('\u0000')) {
    let s = sentence.trim()
    while (s.length > MAX_CHUNK) {
      let cut = s.lastIndexOf(', ', MAX_CHUNK)
      if (cut < 60) cut = s.lastIndexOf(' ', MAX_CHUNK)
      if (cut < 60) cut = MAX_CHUNK
      out.push(s.slice(0, cut + 1).trim())
      s = s.slice(cut + 1).trim()
    }
    if (s) out.push(s)
  }
  // Very short sentences ride along with the next, so it does not sound clipped.
  const merged = []
  for (const c of out) {
    const last = merged[merged.length - 1]
    if (last && last.length + c.length + 1 <= MAX_CHUNK && last.length < 40) merged[merged.length - 1] = `${last} ${c}`
    else merged.push(c)
  }
  return merged
}

function say(text, v, g) {
  if (!text || g !== gen || !supported()) return
  for (const c of chunks(text)) {
    const u = new window.SpeechSynthesisUtterance(c)
    if (v.voice) u.voice = v.voice
    u.lang = v.lang
    u.rate = 1
    const done = () => { live = live.filter((x) => x !== u) }
    u.onend = done
    u.onerror = done
    live.push(u)
    try {
      window.speechSynthesis.resume()       // Chrome can be left paused after the tab was hidden
      window.speechSynthesis.speak(u)
    } catch { done() }
  }
  setSpeaking(true)
  watch()
}

function tradeLine(json, english) {
  try {
    const t = JSON.parse(json)
    if (!t || !t.symbol || !t.side) return ''
    const kind = ['limit', 'stop'].includes(String(t.order_type || '').toLowerCase()) ? ` ${t.order_type}` : ''
    const parts = [`${t.side}${kind} ${t.symbol}`]
    if (t.entry != null) parts.push(english ? `entry ${t.entry}` : String(t.entry))
    if (t.sl != null) parts.push(english ? `stop ${t.sl}` : String(t.sl))
    if (t.tp != null) parts.push(english ? `target ${t.tp}` : String(t.tp))
    return words((english ? 'Trade idea: ' : '') + parts.join(', '), english)
  } catch { return '' }
}

// One reader per spoken question. feed() with the whole reply so far, as often as
// it grows; pause() where a tool runs (a sentence may be left without its newline);
// finish() at the end.
export function reader(lang) {
  if (!supported()) return { feed() {}, pause() {}, finish() {} }
  stop()
  const g = gen
  const v = pickVoice(lang)
  const english = tag(v.lang).startsWith('en')
  let seen = 0
  let carry = ''
  let fence = null           // inside ``` : its language, and its lines
  let fenceLines = []

  function line(raw) {
    const open = /^\s*```\s*([\w-]*)/.exec(raw)
    if (fence !== null) {
      if (open) {                                  // the fence closes
        if (fence === 'trade') say(tradeLine(fenceLines.join('\n'), english), v, g)
        fence = null
        fenceLines = []
      } else fenceLines.push(raw)
      return
    }
    if (open) { fence = (open[1] || '').toLowerCase(); fenceLines = []; return }
    if (/^[\s|:-]+$/.test(raw) && raw.includes('--')) return                                    // table rule
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(raw)) return                                          // horizontal rule
    const opts = /^\s*OPTIONS:\s*(.+)$/i.exec(raw)
    if (opts) {
      const list = opts[1].split('|').map((s) => s.trim()).filter(Boolean)
      if (list.length) {
        const spoken = list.length > 1 ? `${list.slice(0, -1).join(', ')}${english ? ', or ' : ', '}${list[list.length - 1]}` : list[0]
        say(words((english ? 'You can choose: ' : '') + spoken, english), v, g)
      }
      return
    }
    if (/^\s*\|.*\|\s*$/.test(raw)) {                                                           // a table row
      const cells = raw.split('|').map((c) => c.trim()).filter(Boolean)
      say(words(cells.join(', '), english), v, g)
      return
    }
    say(words(raw, english), v, g)
  }

  return {
    feed(full) {
      if (g !== gen) return
      const text = String(full || '')
      if (text.length < seen) { seen = 0; carry = '' }
      carry += text.slice(seen)
      seen = text.length
      const parts = carry.split('\n')
      carry = parts.pop()
      for (const p of parts) line(p)
    },
    pause() {
      if (g !== gen || !carry.trim()) return
      line(carry)
      carry = ''
    },
    finish(full, error) {
      if (g !== gen) return
      this.feed(full)
      if (carry.trim()) line(carry)
      carry = ''
      if (error) say(words(String(error), english), v, g)
    },
  }
}
