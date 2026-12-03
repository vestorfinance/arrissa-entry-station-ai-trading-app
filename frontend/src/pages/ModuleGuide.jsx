import { useEffect, useState } from 'react'
import { KeyRound } from 'lucide-react'
import { Link, useParams } from 'react-router-dom'
import DashboardLayout from '../components/DashboardLayout.jsx'
import { ApiEndpoint, buildUrl } from '../components/ApiEndpoint.jsx'
import GuideSection, { GuideAction } from '../components/GuideSection.jsx'
import * as api from '../services/api.js'
import * as moduleBus from '../services/moduleBus.js'
import { GROUP_TINT, moduleIcon } from '../services/sections.js'
import Loader from '../components/Loader.jsx'

// One component, every module's guide page.
//
// This is what lets a ZIP add a page to a bundle that was built without it: the
// page is DATA: a guide.json inside the module, and this renders it. 16 of the
// 17 hand-written guides were already the same shape (an intro, a list of
// endpoints, their parameters), so almost nothing is lost by describing them
// instead of coding them, and a self-hoster needs no build step to gain a page.
//
// A module that genuinely needs bespoke UI ships its own component instead; this
// covers the ordinary case, which is nearly all of them.
//
// The page leads with the thing itself. Someone opening News wants the news, so
// the live sections are the first tab and the API reference (endpoints, parameters,
// the key) is the second, the same width, so switching tabs does not move the page.
// It used to be one narrow column that read like API documentation from the top, with
// the feed buried among it.
const LIVE_TYPES = new Set(['list', 'table'])

export default function ModuleGuide({ guide: given }) {
  const { id } = useParams()
  const [guide, setGuide] = useState(given || null)
  const [apiKey, setApiKey] = useState(null)
  const [keyLoaded, setKeyLoaded] = useState(false)
  const [loaded, setLoaded] = useState(!!given)
  const [tab, setTab] = useState('live')
  const base = window.location.origin

  useEffect(() => {
    api.primaryKey().then((r) => setApiKey(r.api_key)).catch(() => setApiKey(null))
      .finally(() => setKeyLoaded(true))
  }, [])

  // A different module's page starts on its own first tab.
  useEffect(() => { setTab('live') }, [id])

  // Fetched by id, so the page survives a deep link and a refresh rather than
  // working only when the sidebar happened to pass it in.
  useEffect(() => {
    if (given) { setGuide(given); setLoaded(true); return }
    const load = () => api.moduleGuides()
      .then((r) => setGuide((r.guides || []).find((g) => g.id === id) || null))
      .catch(() => setGuide(null))
      .finally(() => setLoaded(true))
    load()
    // Sitting on a guide when its module is switched off should say so, not keep
    // offering Run buttons against endpoints that now 404.
    return moduleBus.onChanged(load)
  }, [given, id])

  if (!loaded) return <DashboardLayout title="Loading…"><div className="guide"><Loader /></div></DashboardLayout>

  if (!guide) {
    return (
      <DashboardLayout title="Not found">
        <div className="guide">
          <div className="card"><div className="card-body">
            <h2 className="card-title">This page belongs to a module that is not installed</h2>
            <p className="card-sub">
              It was provided by a module that has since been removed or disabled.{' '}
              <Link to="/modules" style={{ textDecoration: 'underline' }}>Manage modules</Link>.
            </p>
          </div></div>
        </div>
      </DashboardLayout>
    )
  }

  const intro = Array.isArray(guide.intro) ? guide.intro : [guide.intro].filter(Boolean)
  const sections = guide.sections || []
  const endpoints = guide.endpoints || []
  const notes = guide.notes || []
  const hasApi = endpoints.length > 0 || notes.length > 0
  const tabs = sections.length > 0 && hasApi
  const showing = !tabs ? (sections.length ? 'live' : 'api') : tab
  // "Live" only when the first tab IS live data; a module whose sections are
  // setup steps or a connect form calls it what it is.
  const liveLabel = sections.every((s) => LIVE_TYPES.has(s.type)) ? 'Live' : 'Overview'
  const name = guide.nav?.label || guide.title || 'Module'
  const Icon = moduleIcon(guide.nav?.icon)
  const tint = GROUP_TINT[guide.nav?.group || 'modules'] || null

  const keyNote = keyLoaded && !apiKey && (
    <div className="guide-key-note">
      This page reads with your API key, and you do not have one yet.{' '}
      <Link to="/settings">Create one in Settings</Link>.
    </div>
  )

  return (
    <DashboardLayout title={name} mark={{ Icon, tint }}>
      <div className="guide guide--wide modguide">
        <header className="modguide-head" style={tint ? { '--tint': tint } : undefined}>
          <span className="modguide-mark" aria-hidden="true"><Icon size={22} strokeWidth={1.9} /></span>
          <div className="modguide-text">
            <h2 className="modguide-title">{name}</h2>
            {intro[0] && <p className="modguide-sub">{intro[0]}</p>}
          </div>
          {!!(guide.actions || []).length && (
            <div className="guide-actions modguide-actions">
              {guide.actions.map((a) => <GuideAction key={a.label} action={a} />)}
            </div>
          )}
        </header>

        {tabs && (
          <div className="pill-row modguide-tabs" role="tablist">
            <button role="tab" aria-selected={showing === 'live'}
                    className={'pill-opt' + (showing === 'live' ? ' pill-opt--on' : '')}
                    onClick={() => setTab('live')}>{liveLabel}</button>
            <button role="tab" aria-selected={showing === 'api'}
                    className={'pill-opt' + (showing === 'api' ? ' pill-opt--on' : '')}
                    onClick={() => setTab('api')}>API</button>
          </div>
        )}

        {showing === 'live' && (
          <>
            {keyNote}
            <div className="modguide-live">
              {sections.map((s, i) => (
                <GuideSection key={s.id || s.title || i} section={s} apiKey={apiKey} base={base} />
              ))}
            </div>
          </>
        )}

        {showing === 'api' && (
          <>
            {/* The rest of the introduction is about calling it, so it lives here. */}
            {(intro.length > 1 || guide.heading) && (
              <div className="card"><div className="card-body">
                {guide.heading && <h3 className="card-title">{guide.heading}</h3>}
                {intro.slice(1).map((p, i) => <p className="card-sub" key={i}>{p}</p>)}
              </div></div>
            )}
            {keyNote}
            {apiKey && (
              <div className="key-inline">
                <KeyRound size={15} strokeWidth={1.75} />
                <span>Using your active key</span>
                <code className="key-inline-val">{`${apiKey.slice(0, 12)}…${apiKey.slice(-4)}`}</code>
              </div>
            )}
            {endpoints.map((ep) => (
              <ApiEndpoint key={ep.id || ep.path} ep={ep} url={buildUrl(base, ep, apiKey)} base={base} apiKey={apiKey} />
            ))}
            {!!notes.length && (
              <div className="card"><div className="card-body">
                <h3 className="card-title">Worth knowing</h3>
                <ul className="guide-list">
                  {notes.map((n, i) => <li key={i}>{n}</li>)}
                </ul>
              </div></div>
            )}
          </>
        )}
      </div>
    </DashboardLayout>
  )
}
