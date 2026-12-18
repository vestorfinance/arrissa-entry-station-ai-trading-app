import { useEffect, useRef, useState } from 'react'
import { confirmDialog } from './AppDialog.jsx'
import { Bot, Check, Lock, Pencil, RotateCcw, ScrollText, ShieldAlert, X } from 'lucide-react'

// A prompt the user may rewrite, and standing instructions read after it: Hexapus's and each
// Continuum desk's. The main prompt is read-only until they press Edit and read what can go
// wrong, because the text runs something that trades real money. Reset puts the default back
// in one press, with an undo. What must hold whatever the prompt says is added by the server
// after it and is not in it. Every word on the page comes from `text`, so each owner says it in
// its own terms.
export default function PromptEditor({ load, save: send, text, head = null, reloadKey }) {
  const [d, setD] = useState(null)
  const [prompt, setPrompt] = useState('')
  const [instructions, setInstructions] = useState('')
  const [editing, setEditing] = useState(false)
  const [warning, setWarning] = useState(false)
  const [undo, setUndo] = useState(null)     // the edited prompt a reset just replaced
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState(null)
  const [err, setErr] = useState(null)
  const yours = useRef(null)            // Your instructions, where additions belong

  // Most people opening the warning only want to add something. That has a safe place.
  function addInstead() {
    setWarning(false)
    requestAnimationFrame(() => {
      yours.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      yours.current?.focus({ preventScroll: true })
    })
  }

  useEffect(() => {
    setD(null); setEditing(false); setMsg(null); setUndo(null)
    load().then((r) => {
      setD(r); setPrompt(r.prompt || ''); setInstructions(r.instructions || '')
    }).catch((e) => setErr(e.message))
  }, [reloadKey]) // eslint-disable-line react-hooks/exhaustive-deps

  async function save(patch, note) {
    setBusy(true); setErr(null); setMsg(null); setUndo(null)
    try {
      const r = await send(patch)
      setD(r)
      if (patch.prompt !== undefined || patch.reset_prompt) {
        setPrompt(r.prompt)
        setEditing(false)
      }
      setMsg(note)
      return true
    } catch (e) {
      setErr(e.message)
      return false
    } finally { setBusy(false) }
  }

  async function reset() {
    if (!d) return
    const was = prompt
    if (!await confirmDialog({ title: 'Put the default prompt back?',
                               message: 'Your edited version is replaced. You can undo this straight after.',
                               confirm: 'Reset to default' })) return
    if (await save({ reset_prompt: true }, 'Back to the default prompt.')) {
      if (was !== d.default_prompt) setUndo(was)
    }
  }

  function stopEditing() {
    setPrompt(d?.prompt || '')
    setEditing(false)
  }

  const max = d?.max_chars || 40000
  const promptDirty = d && prompt !== d.prompt
  const promptOk = prompt.trim().length > 0 && prompt.trim().length <= max
  const instructionsDirty = d && instructions !== (d.instructions || '')
  const w = text.warning

  return (
    <>
      <div className="settings-stack settings-stack--wide">
        {head}
        {err && <div className="alert alert--danger">{err}</div>}
        {msg && (
          <div className="alert alert--ok">
            <Check size={14} strokeWidth={2} /> {msg}
            {undo && (
              <button className="alert-retry" disabled={busy}
                      onClick={() => save({ prompt: undo }, 'Your edited prompt is back.')}>Undo</button>
            )}
          </div>
        )}

        <section className="card">
          <div className="card-head">
            <ScrollText size={18} strokeWidth={1.75} />
            <div>
              <h2 className="card-title">Main prompt</h2>
              <p className="card-sub">{text.mainSub}</p>
            </div>
            {d && (
              <span className={'pill prompt-state ' + (d.edited ? 'pill--warn' : 'pill--ok')}>
                {d.edited ? 'Edited' : 'Default'}
              </span>
            )}
          </div>
          <div className="card-body">
            <textarea
              className={'memory-editor prompt-editor' + (editing ? '' : ' prompt-editor--locked')}
              value={prompt}
              readOnly={!editing}
              disabled={!d}
              placeholder={d ? '' : 'Loading…'}
              spellCheck={false}
              aria-label="Main prompt"
              onChange={(e) => { setPrompt(e.target.value); setUndo(null) }} />
            <div className="memory-foot">
              <span className={'muted prompt-count' + (prompt.trim().length > max ? ' prompt-over' : '')}>
                {!editing && <Lock size={13} strokeWidth={2} />}
                {editing
                  ? `${prompt.trim().length.toLocaleString()} of ${max.toLocaleString()} characters`
                  : 'Read-only'}
              </span>
              <div className="memory-foot-actions">
                {editing ? (
                  <>
                    <button className="btn btn--ghost" disabled={busy} onClick={stopEditing}>Cancel</button>
                    <button className="btn btn--primary" disabled={busy || !promptDirty || !promptOk}
                            onClick={() => save({ prompt }, text.savedNote)}>
                      {busy ? 'Saving…' : 'Save prompt'}
                    </button>
                  </>
                ) : (
                  <>
                    {d?.edited && (
                      <button className="btn btn--ghost" disabled={busy} onClick={reset}>
                        <RotateCcw size={14} strokeWidth={2} /> Reset to default
                      </button>
                    )}
                    <button className="btn" disabled={busy || !d} onClick={() => setWarning(true)}>
                      <Pencil size={14} strokeWidth={2} /> Edit
                    </button>
                  </>
                )}
              </div>
            </div>
            <p className="card-sub prompt-note">{text.afterNote}</p>
          </div>
        </section>

        <section className="card">
          <div className="card-head">
            <Bot size={18} strokeWidth={1.75} />
            <div>
              <h2 className="card-title">Your instructions</h2>
              <p className="card-sub">{text.instructionsSub}</p>
            </div>
          </div>
          <div className="card-body">
            <textarea
              ref={yours}
              className="input prompt-box"
              rows={10}
              value={instructions}
              placeholder={text.instructionsPlaceholder}
              onChange={(e) => setInstructions(e.target.value)} />

            <div className="guide-actions">
              <button className="btn btn--primary" disabled={busy || !instructionsDirty}
                      onClick={() => save({ instructions }, 'Instructions saved.')}>
                {busy ? 'Saving…' : 'Save'}
              </button>
              {!!(d?.instructions) && (
                <button className="btn btn--ghost" disabled={busy}
                        onClick={() => { setInstructions(''); save({ instructions: '' }, 'Instructions cleared.') }}>
                  <RotateCcw size={14} strokeWidth={2} /> Clear
                </button>
              )}
            </div>
          </div>
        </section>
      </div>

      {warning && (
        <div className="rk-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) setWarning(false) }}>
          <div className="rk-modal" role="dialog" aria-modal="true" aria-label="Edit the main prompt?">
            <div className="rk-head">
              <ShieldAlert size={17} strokeWidth={1.9} />
              <div className="rk-head-main">
                <h3 className="rk-title">Edit the main prompt?</h3>
                <p className="rk-sub">{w.sub}</p>
              </div>
              <button className="rk-x" onClick={() => setWarning(false)} title="Cancel"><X size={16} strokeWidth={2} /></button>
            </div>
            <div className="rk-body">
              <div className="prompt-add-instead">
                <b>Only want to add something?</b>
                <span>Put it in Your instructions below instead. It is read after this prompt and wins where
                  they disagree, it cannot break anything, and it stays when the default improves.</span>
                <button type="button" className="btn btn--primary btn--sm" onClick={addInstead}>
                  Add to Your instructions
                </button>
              </div>
              {w.issues.map((i, n) => (
                <div key={i.title} className={'rk-issue' + (n > 0 ? ' rk-issue--warn' : '')}>
                  <b>{i.title}</b>
                  <span>{i.text}</span>
                </div>
              ))}
              <p className="rk-hint prompt-warn-note">{w.hint}</p>
            </div>
            <div className="rk-foot">
              <button className="btn btn--ghost" onClick={() => setWarning(false)}>Cancel</button>
              <div className="rk-foot-right">
                <button className="btn btn--danger"
                        onClick={() => { setWarning(false); setMsg(null); setEditing(true) }}>
                  I understand, let me edit
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
