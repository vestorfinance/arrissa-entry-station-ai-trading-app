import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { X, Search, Check } from 'lucide-react'
import InstrumentFlag from './InstrumentFlag.jsx'
import Loader from './Loader.jsx'
import * as api from '../services/api.js'
import { backdrop } from '../services/backdrop.js'

// Choose what to trade by tapping, not typing. A centred dialog on a desktop and
// the whole screen on a phone, where a keyboard is the slowest way to say gold.
// Typing still works for anyone who knows the name; nothing asks for it.

const RECENT_KEY = 'arrissa.picker.recent'
const PAGE = 150
// The names most people trade first, so the top of "All" is useful without a search.
const POPULAR = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'BTCUSD', 'US30', 'USTEC', 'US500',
  'XAGUSD', 'USOIL', 'GBPJPY', 'AUDUSD', 'USDCAD', 'USDCHF', 'NZDUSD', 'EURJPY', 'ETHUSD', 'DE30', 'UKOIL']
const CAT_ORDER = ['forex', 'metals', 'indices', 'energies', 'commodities', 'crypto', 'cryptocurrencies', 'stocks']

const cache = new Map()     // account -> instruments, so a second open is instant

const base = (s) => String(s || '').toUpperCase().replace(/[^A-Z0-9]/g, '')
function popularity(sym) {
  const b = base(sym)
  const i = POPULAR.findIndex((p) => b === p || (b.startsWith(p) && b.length <= p.length + 2))
  return i < 0 ? 999 : i
}
const catKey = (c) => String(c || 'other').toLowerCase()
const catLabel = (c) => String(c || 'Other').replace(/[_-]+/g, ' ').replace(/\b\w/g, (m) => m.toUpperCase())
const readRecent = () => { try { return JSON.parse(localStorage.getItem(RECENT_KEY) || '[]') } catch { return [] } }
function remember(sym) {
  try {
    const next = [sym, ...readRecent().filter((s) => s !== sym)].slice(0, 8)
    localStorage.setItem(RECENT_KEY, JSON.stringify(next))
  } catch { /* storage full or blocked: recents are a convenience */ }
}

export default function InstrumentPicker({ account, current, openSymbols = [], onPick, onClose }) {
  const key = String(account ?? '')
  const [list, setList] = useState(() => cache.get(key) || null)
  const [error, setError] = useState(null)
  const [query, setQuery] = useState('')
  const [cat, setCat] = useState('all')
  const [limit, setLimit] = useState(PAGE)
  const searchRef = useRef(null)
  const listRef = useRef(null)

  function load() {
    setError(null)
    api.accountInstruments(account).then((r) => {
      const ins = r.instruments || []
      cache.set(key, ins)
      setList(ins)
    }).catch((e) => { if (!cache.get(key)) setError(e.message || 'Could not load instruments.') })
  }
  useEffect(load, [key])   // eslint-disable-line react-hooks/exhaustive-deps

  // a keyboard on a desktop goes straight to the search; a phone keeps its
  // keyboard closed until the box is tapped, the point is not to type
  // the panel behind re-renders on every tick, so its handlers are read through a
  // ref: an effect keyed on them would re-run, and re-focus, many times a second
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  useEffect(() => {
    if (!window.matchMedia('(pointer: coarse)').matches) searchRef.current?.focus()
    const onKey = (e) => { if (e.key === 'Escape') closeRef.current() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  useEffect(() => { setLimit(PAGE); if (listRef.current) listRef.current.scrollTop = 0 }, [query, cat])

  const have = useMemo(() => {
    const m = new Map()
    for (const i of list || []) m.set(String(i.symbol).toUpperCase(), i)
    return m
  }, [list])

  const cats = useMemo(() => {
    const seen = new Map()
    for (const i of list || []) {
      const k = catKey(i.category)
      seen.set(k, (seen.get(k) || 0) + 1)
    }
    const rank = (k) => { const n = CAT_ORDER.indexOf(k); return n < 0 ? 99 : n }
    return [...seen.keys()].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))
      .map((k) => ({ key: k, label: catLabel((list || []).find((i) => catKey(i.category) === k)?.category) }))
  }, [list])

  // open trades first, then what was picked before; only what this account has
  const openKey = openSymbols.join(',')
  const quick = useMemo(() => {
    if (!list) return []
    const out = []
    for (const s of [...openSymbols, ...readRecent()]) {
      const hit = have.get(String(s).toUpperCase())
      if (hit && !out.includes(hit.symbol)) out.push(hit.symbol)
    }
    return out.slice(0, 10)
  }, [list, have, openKey])   // eslint-disable-line react-hooks/exhaustive-deps

  const shown = useMemo(() => {
    if (!list) return []
    const q = query.trim().toUpperCase()
    let rows = list
    if (cat !== 'all') rows = rows.filter((i) => catKey(i.category) === cat)
    if (q) {
      const qb = base(q)
      rows = rows.filter((i) => base(i.symbol).includes(qb)
        || String(i.international || '').toUpperCase().includes(q))
      const score = (i) => (base(i.symbol).startsWith(qb) ? 0 : 1)
      return [...rows].sort((a, b) => score(a) - score(b) || popularity(a.symbol) - popularity(b.symbol)
        || String(a.symbol).localeCompare(String(b.symbol)))
    }
    return [...rows].sort((a, b) => popularity(a.symbol) - popularity(b.symbol)
      || String(a.symbol).localeCompare(String(b.symbol)))
  }, [list, query, cat])

  function pick(sym) {
    remember(sym)
    onPick(sym)
    onClose()
  }
  function onScroll(e) {
    const el = e.currentTarget
    if (limit < shown.length && el.scrollTop + el.clientHeight > el.scrollHeight - 400) setLimit((n) => n + PAGE)
  }

  const cur = String(current || '').toUpperCase()

  return createPortal(
    <div className="modal-overlay ipk-overlay" {...backdrop(onClose)}>
      <div className="ipk" role="dialog" aria-label="Choose instrument" onClick={(e) => e.stopPropagation()}>
        <div className="ipk-head">
          <span className="ipk-title">Choose instrument</span>
          <button type="button" className="ipk-close" onClick={onClose} aria-label="Close"><X size={20} /></button>
        </div>

        <label className="ipk-search">
          <Search size={15} strokeWidth={2} />
          <input ref={searchRef} value={query} placeholder="Search, or tap one below"
                 onChange={(e) => setQuery(e.target.value)}
                 autoCapitalize="characters" autoCorrect="off" spellCheck={false} enterKeyHint="search"
                 onKeyDown={(e) => { if (e.key === 'Enter' && shown[0]) pick(shown[0].symbol) }} />
          {query && (
            <button type="button" className="ipk-clear" onClick={() => setQuery('')} aria-label="Clear search">
              <X size={14} />
            </button>
          )}
        </label>

        {quick.length > 0 && !query && (
          <div className="ipk-quick">
            {quick.map((s) => (
              <button key={s} type="button" className="ipk-chip" onClick={() => pick(s)}>
                <InstrumentFlag symbol={s} size="sm" />{s}
              </button>
            ))}
          </div>
        )}

        {cats.length > 1 && (
          <div className="ipk-cats">
            {[{ key: 'all', label: 'All' }, ...cats].map((c) => (
              <button key={c.key} type="button"
                      className={'ipk-cat' + (cat === c.key ? ' ipk-cat--on' : '')}
                      onClick={() => setCat(c.key)}>{c.label}</button>
            ))}
          </div>
        )}

        <div className="ipk-list" ref={listRef} onScroll={onScroll}>
          {!list && !error && <Loader compact />}
          {error && (
            <div className="ipk-empty">
              {error}
              <button type="button" className="btn btn--ghost" onClick={load}>Try again</button>
            </div>
          )}
          {list && shown.length === 0 && (
            <div className="ipk-empty">Nothing on this account matches “{query.trim()}”.</div>
          )}
          {shown.slice(0, limit).map((i) => {
            const on = String(i.symbol).toUpperCase() === cur
            const name = i.international && base(i.international) !== base(i.symbol) ? i.international : null
            return (
              <button key={i.symbol} type="button" className={'ipk-row' + (on ? ' ipk-row--on' : '')}
                      onClick={() => pick(i.symbol)}>
                <InstrumentFlag symbol={i.symbol} size="sm" />
                <span className="ipk-row-text">
                  <span className="ipk-sym">{i.symbol}</span>
                  {name && <span className="ipk-name">{name}</span>}
                </span>
                {on ? <Check size={16} strokeWidth={2.4} className="ipk-tick" />
                  : <span className="ipk-cat-tag">{catLabel(i.category)}</span>}
              </button>
            )
          })}
        </div>
      </div>
    </div>,
    document.body,
  )
}
