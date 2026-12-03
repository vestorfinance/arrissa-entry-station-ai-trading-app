import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'

// A tab keeps running the version it loaded, for as long as it stays open. So after a deploy
// the server and the page disagreed: the assistant said "answer the prompt" and the old page
// had no idea what a prompt was. This notices a new version and moves to it at a moment that
// costs nothing: on the next page change, or when they come back to the tab. It never pulls a
// page out from under someone who is typing or waiting on a reply; it offers instead.
const ENTRY = /\/assets\/index-[\w-]+\.js/
const EVERY_MS = 2 * 60 * 1000

function myVersion() {
  for (const s of document.scripts) {
    const m = ENTRY.exec(s.src || '')
    if (m) return m[0]
  }
  return null          // running from source, in development
}

async function serverVersion() {
  const r = await fetch(`/index.html?v=${Date.now()}`, { cache: 'no-store' })
  if (!r.ok) return null
  const m = ENTRY.exec(await r.text())
  return m ? m[0] : null
}

function inTheMiddleOfSomething() {
  if (document.querySelector('.chat-send--stop, .rk-backdrop, .modal-overlay')) return true
  const el = document.activeElement
  if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return true
  const draft = document.querySelector('.chat-input')
  return !!(draft && draft.value.trim())
}

export default function FreshnessWatcher() {
  const { pathname } = useLocation()
  const [stale, setStale] = useState(false)
  const first = useRef(true)

  useEffect(() => {
    const mine = myVersion()
    if (!mine) return undefined
    let live = true
    let moved = false
    const check = async ({ cameBack = false } = {}) => {
      try {
        const theirs = await serverVersion()
        if (!live || !theirs || theirs === mine) return
        setStale(true)
        if (cameBack && !moved && !inTheMiddleOfSomething()) { moved = true; window.location.reload() }
      } catch { /* offline: ask again later */ }
    }
    const onShow = () => { if (document.visibilityState === 'visible') check({ cameBack: true }) }
    const t = setInterval(() => { if (document.visibilityState === 'visible') check() }, EVERY_MS)
    window.addEventListener('focus', onShow)
    document.addEventListener('visibilitychange', onShow)
    check()
    return () => {
      live = false
      clearInterval(t)
      window.removeEventListener('focus', onShow)
      document.removeEventListener('visibilitychange', onShow)
    }
  }, [])

  // A page change is already a moment of nothing on screen to lose.
  useEffect(() => {
    if (first.current) { first.current = false; return }
    if (stale) window.location.reload()
  }, [pathname]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!stale) return null
  return (
    <div className="fresh-pill" role="status">
      <span>A new version is ready.</span>
      <button type="button" onClick={() => window.location.reload()}>
        <RefreshCw size={13} strokeWidth={2.2} /> Refresh
      </button>
    </div>
  )
}
