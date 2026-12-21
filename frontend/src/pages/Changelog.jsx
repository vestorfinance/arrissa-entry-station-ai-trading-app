import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, History } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import * as api from '../services/api.js'

// Every release so far, newest first: the same notes the What's new window shows once after an
// update, kept here to read back at any time. The server cuts them to what this install can use
// (its edition, its modules) and never lists a version ahead of the app itself.
const longDay = (iso) => (iso
  ? new Date(iso).toLocaleDateString([], { day: 'numeric', month: 'long', year: 'numeric' })
  : '')
const monthOf = (iso) => (iso ? new Date(iso).toLocaleDateString([], { month: 'long', year: 'numeric' }) : 'Earlier')

export default function Changelog() {
  const [d, setD] = useState(null)
  const [err, setErr] = useState('')

  useEffect(() => {
    let alive = true
    api.getChangelog()
      .then((r) => { if (alive) setD(r) })
      .catch((e) => { if (alive) setErr(e?.message || 'Could not load the changelog.') })
    return () => { alive = false }
  }, [])

  // Releases grouped by the month they came out in, keeping newest first.
  const months = useMemo(() => {
    const out = []
    for (const r of d?.releases || []) {
      const m = monthOf(r.date)
      if (!out.length || out[out.length - 1].month !== m) out.push({ month: m, releases: [] })
      out[out.length - 1].releases.push(r)
    }
    return out
  }, [d])

  return (
    <DashboardLayout title="Changelog">
      <div className="settings-stack changelog">
        <section className="card changelog-intro">
          <div className="card-head">
            <History size={18} />
            <div>
              <h2 className="card-title">What changed, release by release</h2>
              <p className="card-sub">
                {d ? <>You are on version <strong>{d.current}</strong>. </> : null}
                Newest first, showing what you can use here.
              </p>
            </div>
          </div>
        </section>

        {err && <p className="muted">{err}</p>}
        {!d && !err && <p className="muted">Loading…</p>}
        {d && !d.releases.length && <p className="muted">Nothing to show yet.</p>}

        {months.map((m) => (
          <section key={m.month} className="changelog-month">
            <h2 className="changelog-month-title">{m.month}</h2>
            {m.releases.map((r) => (
              <article key={r.version} className="card changelog-release">
                <header className="changelog-release-head">
                  <span className="changelog-version">{r.version}</span>
                  <span className="changelog-date">{longDay(r.date)}</span>
                  {r.version === d.current && <span className="changelog-current">Your version</span>}
                </header>
                <div className="changelog-items">
                  {r.items.map((i, k) => (
                    <div key={k} className="changelog-item">
                      <h3>{i.title}</h3>
                      <p>{i.text}</p>
                      {i.link && (
                        <Link className="btn btn--ghost btn--sm changelog-open" to={i.link}>
                          Open <ArrowRight size={14} />
                        </Link>
                      )}
                    </div>
                  ))}
                </div>
              </article>
            ))}
          </section>
        ))}
      </div>
    </DashboardLayout>
  )
}
