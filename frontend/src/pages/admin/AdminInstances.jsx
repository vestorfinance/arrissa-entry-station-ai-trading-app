import { Fragment, useEffect, useState } from 'react'
import { RefreshCw, ChevronRight } from 'lucide-react'
import AdminLayout from '../../components/AdminLayout.jsx'
import * as api from '../../services/api.js'
import Loader from '../../components/Loader.jsx'

// Self-hosted instances, from their hourly heartbeat (backend/heartbeat.py).
// One row per box, identified by a one-way hash of its installation id. Nothing
// here names a person; the licence column only fills when a licence we issued is
// bound to that box.

const ago = (s) => {
  if (s == null) return '-'
  if (s < 90) return `${s}s ago`
  if (s < 5400) return `${Math.round(s / 60)}m ago`
  if (s < 172800) return `${Math.round(s / 3600)}h ago`
  return `${Math.round(s / 86400)}d ago`
}
const dur = (s) => {
  if (s == null) return '-'
  if (s < 3600) return `${Math.round(s / 60)}m`
  if (s < 172800) return `${Math.round(s / 3600)}h`
  return `${Math.round(s / 86400)}d`
}
const gb = (mb) => (mb == null ? '-' : `${(mb / 1024).toFixed(1)} GB`)

export default function AdminInstances() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const [open, setOpen] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = () => {
    setBusy(true)
    api.adminInstances()
      .then((r) => { setData(r); setErr(null) })
      .catch((e) => setErr(e.message))
      .finally(() => setBusy(false))
  }
  useEffect(load, [])

  const list = data?.instances || []
  const every = data?.expected_every_s || 3600
  const alive = (r) => r.ago_s != null && r.ago_s < every * 2.5
  const live = list.filter(alive).length
  const versions = {}
  list.filter(alive).forEach((r) => { versions[r.core || '?'] = (versions[r.core || '?'] || 0) + 1 })

  return (
    <AdminLayout title="Instances">
      {err && <div className="alert alert--danger">{err}</div>}
      <section className="card">
        <div className="card-body" style={{ paddingTop: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
            <span className="pill pill--ok">{live} online</span>
            <span className="pill pill--muted">{list.length} seen</span>
            {Object.entries(versions).sort().reverse().map(([v, n]) => (
              <span key={v} className={'pill ' + (v === data?.latest_core ? 'pill--ok' : 'pill--warn')}>
                {v} × {n}
              </span>
            ))}
            <button type="button" className="btn btn--ghost btn--sm" style={{ marginLeft: 'auto' }}
                    onClick={load} disabled={busy}>
              <RefreshCw size={14} /> Refresh
            </button>
          </div>
          <p className="muted" style={{ fontSize: 12.5, margin: '0 0 12px' }}>
            Self-hosted installs ping about once an hour. Online means seen in the last
            {' '}{Math.round((every * 2.5) / 60)} minutes. Click a row for its modules and details.
          </p>

          {!data ? <Loader /> : list.length === 0 ? <p className="muted">No instance has pinged yet.</p> : (
            <div className="admin-table-wrap">
              <table className="admin-table admin-table--rows">
                <thead><tr>
                  <th></th><th>Instance</th><th>Last seen</th><th>Version</th><th>System</th>
                  <th>Machine</th><th>Up</th><th>Modules</th><th>Licence</th>
                </tr></thead>
                <tbody>
                  {list.map((r) => {
                    const p = r.payload || {}
                    const os = p.os || {}
                    const m = p.machine || {}
                    const mods = p.modules || []
                    const failed = mods.filter((x) => !['loaded', 'disabled'].includes(x.status)).length
                    const isOpen = open === r.id
                    return (
                      <Fragment key={r.id}>
                        <tr onClick={() => setOpen(isOpen ? null : r.id)} style={{ cursor: 'pointer' }}>
                          <td><ChevronRight size={14} style={{ transform: isOpen ? 'rotate(90deg)' : 'none' }} /></td>
                          <td style={{ fontFamily: 'ui-monospace, Menlo, monospace', fontSize: 12.5 }}>{r.id.slice(0, 10)}</td>
                          <td style={{ whiteSpace: 'nowrap' }}>
                            <span className={'pill ' + (alive(r) ? 'pill--ok' : 'pill--muted')}>{ago(r.ago_s)}</span>
                          </td>
                          <td><span className={'pill ' + (r.core === data.latest_core ? 'pill--muted' : 'pill--warn')}>{r.core || '?'}</span></td>
                          <td className="muted" style={{ fontSize: 12.5 }}>
                            {os.distro || os.system || '?'} · {os.arch || '?'}{os.docker ? ' · Docker' : ''}
                          </td>
                          <td className="muted" style={{ fontSize: 12.5, whiteSpace: 'nowrap' }}>
                            {m.cpus ?? '?'} CPU · {gb(m.ram_mb)} RAM · {m.disk_free_gb ?? '?'} GB free
                          </td>
                          <td className="muted" style={{ whiteSpace: 'nowrap' }}>{dur(p.uptime_s)}</td>
                          <td style={{ whiteSpace: 'nowrap' }}>
                            {mods.length}{failed > 0 && <span className="pill pill--warn" style={{ marginLeft: 6 }}>{failed} failing</span>}
                          </td>
                          <td className="muted" style={{ fontSize: 12.5 }}>
                            {r.licences?.length ? r.licences.map((l) => l.email || l.key).join(', ') : '-'}
                          </td>
                        </tr>
                        {isOpen && (
                          <tr>
                            <td></td>
                            <td colSpan={8}><InstanceDetail r={r} /></td>
                          </tr>
                        )}
                      </Fragment>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
    </AdminLayout>
  )
}

function InstanceDetail({ r }) {
  const p = r.payload || {}
  const [raw, setRaw] = useState(false)
  const facts = [
    ['Instance', r.id],
    ['First seen', new Date(r.first_seen).toLocaleString()],
    ['Pings', r.pings],
    ['Edition', p.edition],
    ['Build', [p.build?.sha && String(p.build.sha).slice(0, 10), p.build?.date].filter(Boolean).join(' · ') || '-'],
    ['OS', [p.os?.system, p.os?.release].filter(Boolean).join(' ')],
    ['Python', p.os?.python],
    ['App up', dur(p.uptime_s)],
    ['Host up', dur(p.host_uptime_s)],
    ['Memory', `${gb(p.machine?.ram_free_mb)} free of ${gb(p.machine?.ram_mb)}`],
    ['Disk', `${p.machine?.disk_free_gb ?? '?'} GB free of ${p.machine?.disk_gb ?? '?'} GB`],
    ['Load', (p.machine?.load || []).join(' / ') || '-'],
    ['PostgreSQL', p.database?.postgres ? `${p.database.postgres} · ${p.database.size_mb} MB` : (p.database?.error || '-')],
    ['Users', p.counts?.users ?? '-'],
    ['MT5 accounts', p.counts?.mt5_accounts ?? '-'],
    ['Goals trading', p.counts?.goals_live ?? '-'],
    ['Store licence set', p.licensed == null ? '-' : p.licensed ? 'yes' : 'no'],
  ]
  return (
    <div style={{ padding: '6px 0 12px' }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))', gap: '6px 18px', fontSize: 12.5 }}>
        {facts.map(([k, v]) => (
          <div key={k}><span className="muted">{k}</span><br /><span style={{ wordBreak: 'break-all' }}>{String(v ?? '-')}</span></div>
        ))}
      </div>
      <table className="admin-table admin-table--rows" style={{ marginTop: 12 }}>
        <thead><tr><th>Module</th><th>Version</th><th>Status</th><th>Error</th></tr></thead>
        <tbody>
          {(p.modules || []).map((m) => (
            <tr key={m.id}>
              <td>{m.id}</td>
              <td className="muted">{m.version || '-'}</td>
              <td><span className={'pill ' + (m.status === 'loaded' ? 'pill--ok' : m.status === 'disabled' ? 'pill--muted' : 'pill--warn')}>{m.status}</span></td>
              <td className="muted" style={{ fontSize: 12 }}>{m.error || '-'}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <button type="button" className="btn btn--ghost btn--sm" style={{ marginTop: 10 }} onClick={() => setRaw(!raw)}>
        {raw ? 'Hide' : 'Show'} everything it sent
      </button>
      {raw && <pre style={{ fontSize: 11.5, whiteSpace: 'pre-wrap', marginTop: 8 }}>{JSON.stringify(p, null, 2)}</pre>}
    </div>
  )
}
