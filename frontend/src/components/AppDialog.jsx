import { useEffect, useRef, useState } from 'react'
import { HelpCircle, ShieldAlert, X } from 'lucide-react'
import { backdrop } from '../services/backdrop.js'

// The app's own dialogs, in place of the browser's confirm, alert and prompt, which cannot be
// styled, say "entrystation.com says", and on a phone look like something went wrong.
//
//   if (!await confirmDialog({ title: 'Remove it?', message: '…', confirm: 'Remove', danger: true })) return
//   await alertDialog({ title: 'That did not work', message: e.message })
//   const v = await promptDialog({ title: 'Adjust credits', placeholder: '25000', validate })
//   const v = await choiceDialog({ title: '…', choices: [{ value, label, danger }] })
//
// Written as awaits so a call site reads the way the browser's versions did. One at a time:
// a second request waits its turn. DO NOT use window.confirm, alert or prompt in this app.
let enqueue = null
let nextId = 1

function open(spec) {
  return new Promise((resolve) => {
    // The host is mounted for the life of the app. Saying no is the safe answer if it is not.
    if (!enqueue) { resolve(spec.empty ?? null); return }
    enqueue({ ...spec, id: nextId++, resolve })
  })
}

/** Yes or no. Resolves true or false. A dangerous one starts on the safe button. */
export const confirmDialog = ({ title, message, confirm = 'Confirm', cancel = 'Cancel', danger = false }) =>
  open({ title, message, danger, cancel, empty: false, choices: [{ value: true, label: confirm, danger }] })

/** Something to read. Resolves when dismissed. */
export const alertDialog = ({ title = 'Something went wrong', message, button = 'OK', danger = true }) =>
  open({ title, message, danger, cancel: null, plainIcon: !danger, choices: [{ value: true, label: button, primary: true }] })

/** A typed answer. Resolves the text, or null. `validate` returns what is wrong with it, if anything. */
export const promptDialog = ({ title, message, placeholder = '', confirm = 'OK', cancel = 'Cancel', validate, inputMode }) =>
  open({ title, message, cancel, input: { placeholder, validate, inputMode }, choices: [{ value: true, label: confirm }] })

/** More than two ways out. Resolves the chosen value, or null if they backed out. */
export const choiceDialog = ({ title, message, choices, cancel = 'Cancel', danger = false }) =>
  open({ title, message, cancel, danger, choices })

export default function AppDialogHost() {
  const [queue, setQueue] = useState([])
  useEffect(() => {
    enqueue = (item) => setQueue((q) => [...q, item])
    return () => { enqueue = null }
  }, [])
  const cur = queue[0]
  if (!cur) return null
  return (
    <Box key={cur.id} spec={cur}
         onDone={(v) => { cur.resolve(v); setQueue((q) => q.slice(1)) }} />
  )
}

function Box({ spec, onDone }) {
  const box = useRef(null)
  const first = useRef(null)
  const [text, setText] = useState('')
  const [problem, setProblem] = useState('')
  const none = spec.empty ?? null
  const isAlert = spec.cancel === null

  // Focus goes in, stays in, and returns to wherever it was.
  useEffect(() => {
    const before = document.activeElement
    first.current?.focus()
    return () => { try { before?.focus?.() } catch { /* it has gone */ } }
  }, [])

  function press(c) {
    if (spec.input) {
      const why = spec.input.validate?.(text.trim())
      if (why) { setProblem(why); return }
      onDone(text.trim())
      return
    }
    onDone(c.value)
  }

  function onKey(e) {
    if (e.key === 'Escape') { e.stopPropagation(); onDone(isAlert ? true : none); return }
    if (e.key !== 'Tab') return
    const items = [...box.current.querySelectorAll('button:not(:disabled), input')]
    if (!items.length) return
    const at = items.indexOf(document.activeElement)
    const next = e.shiftKey ? (at <= 0 ? items.length - 1 : at - 1) : (at === items.length - 1 ? 0 : at + 1)
    e.preventDefault()
    items[next].focus()
  }

  const Icon = spec.danger ? ShieldAlert : HelpCircle
  // A dangerous question starts on the safe button, so Enter cannot do the damage.
  const safeFirst = spec.danger && !isAlert && !spec.input
  return (
    <div className="rk-backdrop app-dialog-backdrop" {...backdrop(() => onDone(isAlert ? true : none))}>
      <div ref={box} className="rk-modal app-dialog" role="alertdialog" aria-modal="true"
           aria-labelledby="app-dialog-title" onKeyDown={onKey}>
        <div className="rk-head">
          <Icon size={17} strokeWidth={1.9} className={spec.danger ? 'app-dialog-icon--danger' : 'app-dialog-icon'} />
          <div className="rk-head-main">
            <h3 className="rk-title" id="app-dialog-title">{spec.title}</h3>
          </div>
          <button type="button" className="rk-x" title="Close" onClick={() => onDone(isAlert ? true : none)}>
            <X size={16} strokeWidth={2} />
          </button>
        </div>
        {spec.message && <p className="app-dialog-msg">{spec.message}</p>}
        {spec.input && (
          <>
            <input ref={first} className="input app-dialog-input" value={text}
                   placeholder={spec.input.placeholder} inputMode={spec.input.inputMode}
                   aria-label={spec.title}
                   onChange={(e) => { setText(e.target.value); setProblem('') }}
                   onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); press(spec.choices[0]) } }} />
            {problem && <p className="app-dialog-problem">{problem}</p>}
          </>
        )}
        <div className="rk-foot">
          {!isAlert
            ? <button type="button" ref={safeFirst ? first : undefined} className="btn btn--ghost"
                      onClick={() => onDone(none)}>{spec.cancel}</button>
            : <span />}
          <div className="rk-foot-right">
            {spec.choices.map((c, i) => (
              <button type="button" key={String(c.value)}
                      ref={!safeFirst && !spec.input && i === spec.choices.length - 1 ? first : undefined}
                      className={'btn ' + (c.danger ? 'btn--danger' : c.ghost ? 'btn--ghost' : 'btn--primary')}
                      onClick={() => press(c)}>{c.label}</button>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
