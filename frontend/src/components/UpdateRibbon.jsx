import { useEffect, useState } from 'react'
import { ArrowUpCircle, X, Check, Copy } from 'lucide-react'
import * as api from '../services/api.js'

// "There is a new version", said once, at the top, where it cannot be missed.
//
// Two kinds of update and they are not equally easy, which is the whole reason
// this component is more than a link.
//
// A MODULE updates from a button, genuinely: the store hands over a newer signed
// archive and the installer swaps it in while the app runs. That already worked;
// it just had nowhere to be offered from.
//
// CORE cannot update itself. Inside a container the code is the image, and no
// process can rebuild the image it is running in; on a bare install it would
// have to pip-install into its own venv and then restart itself mid-request. So
// the honest button is the command, copyable, rather than an action that half
// works and leaves an instance in a state nobody can describe.
//
// It asks when the page opens, again every ten minutes, and whenever the tab
// comes back into view (never more than once in two minutes). It used to ask
// once per page load, and people who keep the app open for days and never
// refresh it never saw an update at all. A ribbon at the top interrupts
// nothing: it is there when they look up.

const DISMISSED = 'entrystation:update-dismissed'
// The one copy of the core update command (the ribbon and Settings both show it).
// `git checkout -q main` first: an install of an older version sits on a tag (v1.4.121 and
// so on), where a bare `git pull` refuses. On main it does nothing.
export const UPDATE_CMD = 'cd ~/entrystation && git checkout -q main && git pull && docker compose up -d --build'
// Settings' Check for updates button hands its answer over with this event, so
// the ribbon appears at once, even for a version that was dismissed before:
// asking on purpose is the opposite of dismissing.
export const UPDATES_EVENT = 'entrystation:updates-checked'
const EVERY_MS = 10 * 60 * 1000
const MIN_GAP_MS = 2 * 60 * 1000

export default function UpdateRibbon() {
  const [info, setInfo] = useState(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(null)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let live = true
    let last = 0
    let shown = ''          // the stamp on screen, so a repeat answer changes nothing
    const check = () => {
      if (document.hidden) return
      const now = Date.now()
      if (now - last < MIN_GAP_MS) return
      last = now
      api.moduleUpdates()
        .then((u) => {
          if (!live) return
          // Nothing waiting any more (it was installed): the ribbon goes.
          if (!u?.count) { shown = ''; setInfo(null); return }
          // Dismissal is remembered against WHAT was dismissed, so a newer
          // version says so again rather than being silenced for ever by one
          // click on an older one.
          const stamp = `${u.core?.latest || ''}|${(u.modules || []).map((m) => m.id + m.to).join(',')}`
          if (localStorage.getItem(DISMISSED) === stamp) { shown = ''; setInfo(null); return }
          if (stamp === shown) return
          shown = stamp
          setDone(null)
          setInfo({ ...u, stamp })
        })
        .catch(() => {})   // the store being unreachable is not worth a banner
    }
    const onChecked = (e) => {
      const u = e.detail
      if (!live || !u) return
      if (!u.count) { shown = ''; setInfo(null); return }
      const stamp = `${u.core?.latest || ''}|${(u.modules || []).map((m) => m.id + m.to).join(',')}`
      try { if (localStorage.getItem(DISMISSED) === stamp) localStorage.removeItem(DISMISSED) } catch { /* private mode */ }
      shown = stamp
      setDone(null)
      setInfo({ ...u, stamp })
    }
    check()
    const t = setInterval(check, EVERY_MS)
    const onShow = () => { if (document.visibilityState === 'visible') check() }
    document.addEventListener('visibilitychange', onShow)
    window.addEventListener('focus', onShow)
    window.addEventListener(UPDATES_EVENT, onChecked)
    return () => {
      live = false
      clearInterval(t)
      document.removeEventListener('visibilitychange', onShow)
      window.removeEventListener('focus', onShow)
      window.removeEventListener(UPDATES_EVENT, onChecked)
    }
  }, [])

  if (!info) return null

  const mods = (info.modules || []).filter((m) => m.can_update)
  // Updates that exist and cannot be taken. Counting only the takeable ones and
  // then printing the count produced "0 module updates available" on a box that
  // was showing "v1.0.3 available" against a module, true, unhelpful, and
  // impossible to act on because it does not say what is in the way.
  const stuck = (info.modules || []).filter((m) => !m.can_update)
  const coreNew = info.core?.update_available

  function dismiss() {
    try { localStorage.setItem(DISMISSED, info.stamp) } catch { /* private mode */ }
    setInfo(null)
  }

  async function updateModules() {
    setBusy(true)
    let ok = 0
    for (const m of mods) {
      try { await api.updateModule(m.id); ok += 1 } catch { /* reported below */ }
    }
    setBusy(false)
    // Not "reload". Modules load at import time, so a browser refresh shows
    // exactly the same code, it is the app that has to come back, not the page.
    setDone(`${ok} of ${mods.length} updated. They apply when the app restarts.`)
  }

  const cmd = UPDATE_CMD

  return (
    <div className="upd-ribbon">
      <ArrowUpCircle size={16} strokeWidth={2} />
      <span className="upd-text">
        {coreNew
          ? <>A new version of the app is available, <strong>{info.core.latest}</strong>, you
             are on {info.core.version}.</>
          : mods.length > 0
            ? <>{mods.length} module update{mods.length === 1 ? '' : 's'} available.</>
            : <>{stuck.length} module update{stuck.length === 1 ? '' : 's'} waiting on a
               subscription: {stuck.map((m) => m.name).join(', ')}.</>}
        {coreNew && mods.length > 0 && <> {mods.length} module update{mods.length === 1 ? '' : 's'} too.</>}
        {coreNew && mods.length === 0 && stuck.length > 0 && (
          <> {stuck.length} module update{stuck.length === 1 ? '' : 's'} need a live
             subscription.</>
        )}
      </span>

      {done && <span className="upd-done"><Check size={13} /> {done}</span>}

      {!done && mods.length === 0 && stuck.length > 0 && (
        <button className="btn btn--sm upd-cmd" onClick={() => { dismiss(); window.location.assign('/modules') }}>
          See why
        </button>
      )}

      {!done && mods.length > 0 && (
        <button className="btn btn--primary btn--sm" onClick={updateModules} disabled={busy}>
          {busy ? 'Updating…' : 'Update modules'}
        </button>
      )}

      {coreNew && (
        <button className="btn btn--sm upd-cmd"
                title="Run this on the machine, then reload"
                onClick={() => {
                  navigator.clipboard?.writeText(cmd).then(() => setCopied(true))
                  setTimeout(() => setCopied(false), 1800)
                }}>
          {copied ? <><Check size={13} /> Copied</> : <><Copy size={13} /> Copy update command</>}
        </button>
      )}

      <button className="upd-x" onClick={dismiss} aria-label="Dismiss"><X size={15} /></button>
    </div>
  )
}
