import { useEffect, useState } from 'react'
import { Network, Plus, Route, Trash2, RefreshCw, Check, X, Pencil } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import Dropdown from '../components/Dropdown.jsx'
import { confirmDialog } from '../components/AppDialog.jsx'
import * as api from '../services/api.js'

// Proxies the owner adds, and what goes through which. A site that blocks this server's address
// (a news source, a broker's trial server) is reached through another address instead. The
// routing happens where traffic leaves the app (backend/proxies.py), so every module is covered.
export default function Proxies() {
  const [d, setD] = useState(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [editing, setEditing] = useState(null)      // {id, name, url}

  useEffect(() => { api.getProxies().then(setD).catch((e) => setErr(e.message)) }, [])

  const run = async (key, fn) => {
    setBusy(key); setErr('')
    try { const r = await fn(); setD(r); return r } catch (e) { setErr(e.message); return null } finally { setBusy('') }
  }
  const add = async () => {
    const r = await run('add', () => api.addProxy({ name: name.trim(), url: url.trim() }))
    if (r) { setName(''); setUrl('') }
  }
  const remove = async (p) => {
    const carries = p.used_by.length ? ` What it carries goes direct again.` : ''
    if (!await confirmDialog({ title: `Remove ${p.name}?`, message: `It is deleted.${carries}`, confirm: 'Remove', danger: true })) return
    run(`rm:${p.id}`, () => api.removeProxy(p.id))
  }
  const save = async () => {
    const r = await run(`edit:${editing.id}`, () => api.editProxy(editing.id, { name: editing.name, url: editing.url }))
    if (r) setEditing(null)
  }

  const label = (key) => d?.routes.find((r) => r.key === key)?.label || key
  const options = [{ value: '', label: 'Direct, no proxy' },
    ...(d?.proxies || []).filter((p) => p.enabled).map((p) => ({ value: p.id, label: p.name }))]

  return (
    <DashboardLayout title="Proxies">
      <div className="settings-stack">
        {err && <div className="alert alert--danger">{err}</div>}

        <section className="card">
          <div className="card-head">
            <Network size={18} strokeWidth={1.75} />
            <div>
              <h2 className="card-title">Proxies</h2>
              <p className="card-sub">
                Some sites block this server&apos;s address. Add a proxy and send that traffic through
                it, so it reaches them from another address. Add as many as you like and choose
                below what goes through each.
              </p>
            </div>
          </div>
          <div className="card-body">
            {d === null && !err && <p className="muted">Loading…</p>}
            {d && d.proxies.length === 0 && <p className="muted proxy-empty">No proxies yet. Everything goes direct.</p>}
            <div className="proxy-list">
              {(d?.proxies || []).map((p) => (
                <div className={'proxy-row' + (p.enabled ? '' : ' is-off')} key={p.id}>
                  {editing?.id === p.id ? (
                    <div className="proxy-edit">
                      <input className="input" value={editing.name} aria-label="Name"
                             onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
                      <input className="input" value={editing.url} placeholder="New address, or leave blank to keep it"
                             aria-label="Address" onChange={(e) => setEditing({ ...editing, url: e.target.value })} />
                      <div className="proxy-actions">
                        <button className="btn btn--ghost btn--sm" onClick={() => setEditing(null)}>Cancel</button>
                        <button className="btn btn--primary btn--sm" disabled={!!busy || !editing.name.trim()} onClick={save}>Save</button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <div className="proxy-main">
                        <strong>{p.name}</strong>
                        <code>{p.address}</code>
                        <span className={'proxy-check' + (p.last_check_ok === false ? ' is-bad' : p.last_check_ok ? ' is-ok' : '')}>
                          {p.last_check_ok === true && <Check size={13} strokeWidth={2.4} />}
                          {p.last_check_ok === false && <X size={13} strokeWidth={2.4} />}
                          {p.last_check_note || 'Not tested yet'}
                        </span>
                        <span className="muted proxy-used">
                          {!p.enabled ? 'Switched off: carries nothing' : p.used_by.length
                            ? `Carries ${p.used_by.map(label).join(', ')}` : 'Not carrying anything yet'}
                        </span>
                      </div>
                      <div className="proxy-actions">
                        <button className="btn btn--ghost btn--sm" disabled={!!busy} onClick={() => run(`ck:${p.id}`, () => api.checkProxy(p.id))}>
                          <RefreshCw size={13} strokeWidth={2} className={busy === `ck:${p.id}` ? 'rk-spin' : ''} /> Test
                        </button>
                        <button className="btn btn--ghost btn--sm" disabled={!!busy}
                                onClick={() => run(`on:${p.id}`, () => api.editProxy(p.id, { enabled: !p.enabled }))}>
                          {p.enabled ? 'Switch off' : 'Switch on'}
                        </button>
                        <button className="btn btn--ghost btn--icon btn--sm" title="Edit" aria-label={`Edit ${p.name}`} disabled={!!busy}
                                onClick={() => setEditing({ id: p.id, name: p.name, url: '' })}><Pencil size={14} /></button>
                        <button className="btn btn--ghost btn--icon btn--sm" title="Remove" aria-label={`Remove ${p.name}`} disabled={!!busy}
                                onClick={() => remove(p)}><Trash2 size={14} /></button>
                      </div>
                    </>
                  )}
                </div>
              ))}
            </div>

            <div className="proxy-add">
              <input className="input" value={name} placeholder="Name, e.g. Home line" aria-label="Proxy name"
                     onChange={(e) => setName(e.target.value)} />
              <input className="input" value={url} placeholder="http://user:password@host:port" aria-label="Proxy address"
                     onChange={(e) => setUrl(e.target.value)}
                     onKeyDown={(e) => { if (e.key === 'Enter' && name.trim() && url.trim()) add() }} />
              <button className="btn btn--primary" disabled={!!busy || !name.trim() || !url.trim()} onClick={add}>
                <Plus size={15} strokeWidth={2} /> Add proxy
              </button>
            </div>
            <p className="card-sub proxy-hint">
              http:// or https:// proxies, with a username and password if yours needs one. SOCKS is not
              supported yet. Passwords are stored encrypted and never shown again.
            </p>
          </div>
        </section>

        <section className="card">
          <div className="card-head">
            <Route size={18} strokeWidth={1.75} />
            <div>
              <h2 className="card-title">What goes through which</h2>
              <p className="card-sub">
                Each kind of traffic goes direct unless you pick a proxy for it. Changes apply within
                a few seconds; a broker that is already connected switches on its next login.
              </p>
            </div>
          </div>
          <div className="card-body">
            <div className="proxy-routes">
              {(d?.routes || []).map((r) => (
                <div className="proxy-route" key={r.key}>
                  <div>
                    <strong>{r.label}</strong>
                    <span className="muted">{r.covers}</span>
                  </div>
                  <Dropdown className="proxy-route-pick" value={r.proxy_id || ''} disabled={!!busy || !d}
                            onChange={(v) => run(`rt:${r.key}`, () => api.setProxyRoute(r.key, v || null))}
                            options={r.proxy_id && !options.some((o) => o.value === r.proxy_id)
                              ? [...options, { value: r.proxy_id, label: 'A switched-off proxy (carries nothing)' }] : options} />
                </div>
              ))}
            </div>
            <p className="card-sub proxy-hint">
              Never sent through a proxy: this server and private networks, this site itself, payments
              and email.
            </p>
          </div>
        </section>
      </div>
    </DashboardLayout>
  )
}
