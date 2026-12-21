import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Sparkles, X, ArrowRight } from 'lucide-react'
import { useAuth } from '../context/AuthContext.jsx'
import * as api from '../services/api.js'

// After an update, what the user can now do, once. The server decides what is new for this
// person (since the last version they were shown, only what their install can use); closing it
// in any way counts as seen. Never inside the mobile simulator's frame, which is the same app twice.
const day = (iso) => (iso ? new Date(iso).toLocaleDateString([], { day: 'numeric', month: 'short' }) : '')

export default function WhatsNew() {
  const { user } = useAuth()
  const [d, setD] = useState(null)
  const nav = useNavigate()

  useEffect(() => {
    if (!user || window.self !== window.top) return undefined
    let alive = true
    api.getWhatsNew().then((r) => { if (alive && r?.releases?.length) setD(r) }).catch(() => {})
    return () => { alive = false }
  }, [user])

  const close = () => {
    if (!d) return
    api.whatsNewSeen(d.current).catch(() => {})
    setD(null)
  }
  useEffect(() => {
    if (!d) return undefined
    const esc = (e) => { if (e.key === 'Escape') close() }
    window.addEventListener('keydown', esc)
    return () => window.removeEventListener('keydown', esc)
  }) // eslint-disable-line react-hooks/exhaustive-deps

  if (!d) return null
  const several = d.releases.length > 1
  return (
    <div className="modal-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) close() }}>
      <div className="modal wn" role="dialog" aria-modal="true" aria-labelledby="wn-title">
        <div className="wn-head">
          <div className="wn-icon"><Sparkles size={20} strokeWidth={1.9} /></div>
          <div className="wn-head-text">
            <h2 className="modal-title" id="wn-title">What&apos;s new</h2>
            <p className="muted">The app was updated. Here is what you can do now.</p>
          </div>
          <button type="button" className="btn btn--ghost btn--sm wn-close" aria-label="Close" onClick={close}><X size={16} /></button>
        </div>
        <div className="wn-body">
          {d.releases.map((r) => (
            <section key={r.version} className="wn-release">
              {several && <p className="wn-date">{day(r.date)}</p>}
              {r.items.map((i, k) => (
                <div key={k} className="wn-item">
                  <h3>{i.title}</h3>
                  <p>{i.text}</p>
                  {i.link && (
                    <button type="button" className="btn btn--ghost btn--sm wn-open" onClick={() => { close(); nav(i.link) }}>
                      Open <ArrowRight size={14} />
                    </button>
                  )}
                </div>
              ))}
            </section>
          ))}
        </div>
        <div className="modal-actions">
          <button type="button" className="btn btn--ghost" onClick={() => { close(); nav('/changelog') }}>All changes</button>
          <button type="button" className="btn btn--primary" onClick={close}>Got it</button>
        </div>
      </div>
    </div>
  )
}
