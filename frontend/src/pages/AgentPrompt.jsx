import { useEffect, useRef, useState } from 'react'
import { confirmDialog } from '../components/AppDialog.jsx'
import { Bot, Check, Lock, Pencil, RotateCcw, ScrollText, ShieldAlert, X } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import * as api from '../services/api.js'

// What the assistant is told, and all of it that a user may change.
//
// The whole prompt is theirs to rewrite, but not by accident. It is read-only until they
// press Edit and read what can go wrong, because this text runs an assistant that places
// real trades. It was built once and removed for that reason; the user asked for it back
// with this gate. Reset puts the original back in one press, with an undo on that.
// What must hold whatever the prompt says (the accounts it may touch, their risk settings,
// memory, goals) is added by the server after this text and is not in it.
export default function AgentPrompt() {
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
    api.getAgentPrompt().then((r) => {
      setD(r); setPrompt(r.prompt || ''); setInstructions(r.instructions || '')
    }).catch((e) => setErr(e.message))
  }, [])

  async function save(patch, note) {
    setBusy(true); setErr(null); setMsg(null); setUndo(null)
    try {
      const r = await api.saveAgentPrompt(patch)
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

  return (
    <DashboardLayout title="Chat Agent Prompt">
      <div className="settings-stack settings-stack--wide">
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
              <p className="card-sub">
                What Hexapus is told about how to work, in chat and on Telegram. It is locked so it
                cannot be changed by accident. For most changes, Your instructions below is the
                safer place.
              </p>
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
                            onClick={() => save({ prompt }, 'Main prompt saved. It applies from your next message.')}>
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
            <p className="card-sub prompt-note">
              Always added after this, and not editable: the accounts it may act on, your risk
              settings, your memory, your running goals, your analysis agents and what your
              installed modules can do. Autopilot goals work from their own prompt, so this does
              not change how a goal trades.
            </p>
          </div>
        </section>

        <section className="card">
          <div className="card-head">
            <Bot size={18} strokeWidth={1.75} />
            <div>
              <h2 className="card-title">Your instructions</h2>
              <p className="card-sub">
                Standing instructions for the assistant, on every conversation: the markets you care
                about, how cautious to be, how to format an answer. These go last, so where they
                disagree with the prompt above, yours win, and they stay when you reset it.
              </p>
            </div>
          </div>
          <div className="card-body">
            <textarea
              ref={yours}
              className="input prompt-box"
              rows={10}
              value={instructions}
              placeholder={'e.g. I trade gold and the majors only, do not suggest crypto.\n'
                + 'Always give me the invalidation level before the target.\n'
                + 'Keep answers short; I will ask if I want the reasoning.'}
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
                <p className="rk-sub">This text controls how Hexapus behaves on your trading accounts.</p>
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
              <div className="rk-issue">
                <b>A bad edit can lose you money</b>
                <span>Hexapus places real trades. Weaker wording can make it enter, size or close
                  trades carelessly, and on a real-money account that loss is real.</span>
              </div>
              <div className="rk-issue rk-issue--warn">
                <b>Its safety habits are written here</b>
                <span>Respecting the margin check, working out lot size from your risk instead of
                  guessing, and reporting money in your account&apos;s currency are all in this
                  text. Remove them and it stops following them.</span>
              </div>
              <div className="rk-issue rk-issue--warn">
                <b>Features can quietly stop working</b>
                <span>This is also how it knows when to use each tool and how to write a trade card.
                  Remove those parts and cards, charts or analysis may stop, with no error.</span>
              </div>
              <div className="rk-issue rk-issue--warn">
                <b>You stop getting improvements</b>
                <span>While you use your own version, updates to the default do not reach you until
                  you reset.</span>
              </div>
              <p className="rk-hint prompt-warn-note">
                The accounts it may act on, your risk settings and Autopilot&apos;s limits are not
                part of this text, so an edit cannot change them. Reset to default puts the original
                back at any time.
              </p>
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
    </DashboardLayout>
  )
}
