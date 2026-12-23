import { useEffect, useMemo, useState } from 'react'
import { Copy, Check } from 'lucide-react'
import AdminLayout from '../../components/AdminLayout.jsx'
import * as api from '../../services/api.js'
import Loader from '../../components/Loader.jsx'

// Every buyer's licence key: who holds it, what it unlocks, which payments bought
// it and which box it is bound to. Support's first question is "what is my key?".
// Cloud only: the route sits behind the console, which a Community box does not
// have, and the server refuses it there as well.

const money = (n) => (n || n === 0 ? `R ${Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '-')
const day = (t) => (t ? new Date(t).toLocaleDateString() : '-')

function Kpi({ label, value, sub, accent }) {
  return (
    <div className={'kpi' + (accent ? ' kpi--accent' : '')}>
      <span className="kpi-label">{label}</span>
      <span className="kpi-value">{value}</span>
      {sub && <span className="kpi-sub">{sub}</span>}
    </div>
  )
}

function StatusPill({ status }) {
  if (status === 'active') return <span className="pill pill--ok">active</span>
  if (status === 'expired') return <span className="pill pill--muted">expired</span>
  return <span className="pill pill--warn">{status}</span>
}

function KeyCell({ value }) {
  const [copied, setCopied] = useState(false)
  const copy = () => {
    navigator.clipboard?.writeText(value).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }).catch(() => {})
  }
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}>
      <code style={{ fontSize: 12 }}>{value}</code>
      <button className="btn btn--sm btn--ghost" onClick={copy} title="Copy key" aria-label="Copy key">
        {copied ? <Check size={14} /> : <Copy size={14} />}
      </button>
    </span>
  )
}

const modulesText = (m) => {
  const list = Array.isArray(m) ? m : []
  if (list.includes('*')) return 'Everything'
  return list.length ? list.join(', ') : '-'
}

export default function AdminLicences() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [q, setQ] = useState('')

  useEffect(() => {
    let dead = false
    api.adminLicenceKeys()
      .then((r) => { if (!dead) { setData(r); setErr(null) } })
      .catch((e) => { if (!dead) setErr(e.message) })
    return () => { dead = true }
  }, [])

  const rows = useMemo(() => {
    const all = data?.licences || []
    const s = q.trim().toLowerCase()
    if (!s) return all
    return all.filter((l) => [l.key, l.email, l.name, l.instance_id, modulesText(l.modules),
      ...(l.purchases || []).map((p) => `${p.product} ${p.reference}`)]
      .some((v) => (v || '').toLowerCase().includes(s)))
  }, [data, q])

  const t = data?.totals

  return (
    <AdminLayout title="Licence keys">
      {err && <div className="alert alert--danger">{err}</div>}

      {t && (
        <div className="kpi-grid">
          <Kpi label="Keys" value={t.count} sub={`${t.bought} from purchases`} accent />
          <Kpi label="Active" value={t.active} />
          <Kpi label="Expired" value={t.expired} />
          <Kpi label="Revoked" value={t.revoked} />
        </div>
      )}

      <div style={{ marginBottom: 12, maxWidth: 420 }}>
        <input className="input" placeholder="Search email, name, key, instance or module..."
               value={q} onChange={(e) => setQ(e.target.value)} />
      </div>

      <section className="card">
        <div className="card-body" style={{ paddingTop: 12 }}>
          {!data ? (err ? null : <Loader />)
            : rows.length === 0 ? <p className="muted">{q ? 'No key matches.' : 'No licence keys yet.'}</p> : (
            <div className="admin-table-wrap">
              <table className="admin-table admin-table--rows">
                <thead>
                  <tr>
                    <th>Buyer</th><th>Licence key</th><th>Unlocks</th><th>Bought</th>
                    <th>Instance</th><th>Expires</th><th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((l) => (
                    <tr key={l.key}>
                      <td style={{ fontSize: 13 }}>
                        {l.name ? <>{l.name}<br /></> : null}
                        <span className="muted" style={{ fontSize: 12 }}>{l.email || '-'}</span>
                      </td>
                      <td><KeyCell value={l.key} /></td>
                      <td style={{ fontSize: 12 }}>{modulesText(l.modules)}</td>
                      <td style={{ fontSize: 12 }}>
                        {(l.purchases || []).length === 0
                          ? <span className="muted">{l.note ? `issued: ${l.note}` : 'issued by hand'}</span>
                          : l.purchases.map((p) => (
                            <div key={p.reference} style={{ whiteSpace: 'nowrap' }}>
                              {p.product} <span className="muted">{money(p.amount_zar)} {day(p.paid_at)}</span>
                              {p.mode === 'test' && <span className="pill pill--warn" style={{ marginLeft: 6 }}>test</span>}
                              {p.status !== 'paid' && <span className="pill pill--muted" style={{ marginLeft: 6 }}>{p.status}</span>}
                            </div>
                          ))}
                      </td>
                      <td className="muted" style={{ fontSize: 12 }}>{l.instance_id || 'not bound yet'}</td>
                      <td className="muted" style={{ fontSize: 12, whiteSpace: 'nowrap' }}>{l.expires_at ? day(l.expires_at) : 'never'}</td>
                      <td><StatusPill status={l.status} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
    </AdminLayout>
  )
}
