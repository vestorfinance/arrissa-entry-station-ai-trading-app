import { useState, useEffect, useLayoutEffect, useRef } from 'react'
import InstrumentFlag from './InstrumentFlag.jsx'
import EntryBot from './EntryBot.jsx'
import { detectSymbol } from '../data/flags.js'
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom'
import {
  Settings, ChevronRight, Plus, Trash2, LogOut, Radar, PanelLeft, PanelLeftClose,
} from 'lucide-react'
import { useChats } from '../context/ChatsContext.jsx'
import { useAuth } from '../context/AuthContext.jsx'
import { useAppName } from '../services/appConfig.js'
import * as api from '../services/api.js'
import * as moduleBus from '../services/moduleBus.js'
import { cachedCapabilities, forgetCapabilities } from '../services/capabilities.js'
import { PAGES, TINT, TRADE_GUIDES, ANALYSIS_GUIDES, DEVELOPERS, GROUP_TINT, moduleIcon } from '../services/sections.js'
import Loader from './Loader.jsx'

// The menu, most-used first.
//
//   New chat, then what a trader comes here to do: Autopilot, the Agents, and
//   (with developer access) the live Markets feeds. Then the conversations.
//   At the foot, grouped so the column stays short: Hexapus's own memory, prompt
//   and schedule; the developer guides; Accounts and Risk, which are visited
//   often enough to stay one click away; and Settings with everything about the
//   account itself.
//
// A group opens to the right of the sidebar on a desktop, the same panel the old
// "More…" used, and opens in place inside the phone drawer, where there is no
// "right of the sidebar" to open into.
export default function Sidebar({ onNavigate, collapsed = false, onToggleCollapse }) {
  const location = useLocation()
  const navigate = useNavigate()
  const go = () => onNavigate?.()    // close the mobile drawer on navigation
  const { chats, chatsLoaded, activeId, setActiveId, refresh, newChat } = useChats()
  const { user, logout } = useAuth()
  const appName = useAppName()
  const [profile, setProfile] = useState(() => api.peekMe())
  useEffect(() => { api.me().then(setProfile).catch(() => {}) }, [])
  // What this user may reach, decided by the SERVER. Working it out here from
  // the billing state was a cloud assumption: on a Community instance nobody
  // has a plan, and the menu came up empty on software the user installed
  // themselves.
  // Always an object: never null. A nullable `caps` needs `?.` at every single
  // use, and the one place that missed it took the whole sidebar down.
  const caps = profile?.capabilities || cachedCapabilities() || {}
  const isElite = !!caps.guides
  const canModules = !!caps.modules
  // Asked once when the sidebar mounts, and again on the hour, module releases
  // are not a thing that happens every few seconds.
  const [updates, setUpdates] = useState(0)
  const [updatesBlocked, setUpdatesBlocked] = useState(0)
  useEffect(() => {
    if (!canModules) return
    let live = true
    const ask = () => api.moduleUpdates()
      .then((r) => { if (live) { setUpdates(r.count || 0); setUpdatesBlocked(r.blocked || 0) } })
      .catch(() => {})
    ask()
    const t = setInterval(ask, 60 * 60 * 1000)
    return () => { live = false; clearInterval(t) }
  }, [canModules])
  // How many goals are working right now, shown beside Autopilot like the bell's count.
  const [running, setRunning] = useState(() => api.peekGoalsRunning()?.running || 0)
  useEffect(() => {
    let live = true
    const ask = () => api.goalsRunning().then((r) => { if (live) setRunning(r.running || 0) }).catch(() => {})
    ask()
    const t = setInterval(ask, 60 * 1000)
    window.addEventListener('goals-changed', ask)
    return () => { live = false; clearInterval(t); window.removeEventListener('goals-changed', ask) }
  }, [])
  // Unknown means HIDDEN, not shown. A menu entry that appears a moment late is
  // survivable; one that appears and is taken away looks broken, and on a
  // Community instance Plans & Billing was doing exactly that on every refresh.
  const showBilling = caps.billing === true
  const first = (profile?.first_name || '').trim()
  const last = (profile?.last_name || '').trim()
  const displayName = [first, last].filter(Boolean).join(' ')
    || (profile?.email || user?.email || '').split('@')[0]
  const initials = ((first[0] || '') + (last[0] || '')).toUpperCase()
    || (displayName[0] || '?').toUpperCase()
  function onLogout() {
    forgetCapabilities()          // the next person may not be the same person
    logout(); navigate('/login', { replace: true })
  }

  // One group open at a time.
  const [open, setOpen] = useState(null)
  const toggle = (key) => setOpen((o) => (o === key ? null : key))
  const goClose = () => { setOpen(null); go() }   // navigate + close the group (and drawer)

  // Collapsed, the label is gone, so the tooltip is the only thing left that
  // says what a row is. Expanded, the word is right there and a tooltip
  // repeating it is just noise.
  const tip = (label) => (collapsed ? label : undefined)

  // Pages installed modules contribute. Fetched rather than compiled in, so a
  // module installed from a ZIP appears here without the bundle knowing it exists.
  const [moduleGuides, setModuleGuides] = useState([])
  useEffect(() => {
    const load = () => api.moduleGuides()
      .then((r) => setModuleGuides(r.guides || []))
      .catch(() => setModuleGuides([]))
    load()
    // A module switched off elsewhere in the app must not leave its page listed
    // here until the next reload, the link would open a guide for something
    // that has gone.
    return moduleBus.onChanged(load)
  }, [])

  // A module's page joins the group it belongs in. `nav.order` gives an author a
  // say in where; ties fall back to the label.
  const guidesIn = (group) => moduleGuides
    .filter((g) => (g.nav?.group || 'modules') === group)
    .sort((a, b) => (a.nav?.order ?? 100) - (b.nav?.order ?? 100) ||
                    String(a.nav?.label || a.id).localeCompare(String(b.nav?.label || b.id)))
    .map((g) => ({ label: g.nav?.label || g.title || g.id,
                   to: `/module/${g.id}`,
                   Icon: moduleIcon(g.nav?.icon),
                   tint: GROUP_TINT[group] || null }))

  // The live data feeds a module brings (news, the calendar, sentiment...) are
  // somewhere a trader goes to LOOK, so they get their own group at the top.
  // Their pages lead with the feed and keep the API underneath.
  const markets = isElite ? guidesIn('analysis') : []
  const devGroups = isElite ? [
    { key: 'trade', label: 'Trade API', items: [...TRADE_GUIDES.map((g) => ({ ...g, tint: TINT.trade })), ...guidesIn('trade')] },
    { key: 'analysis', label: 'Analysis API', items: ANALYSIS_GUIDES.map((g) => ({ ...g, tint: TINT.market })) },
    { key: 'modules', label: 'Modules', items: guidesIn('modules') },
  ].filter((g) => g.items.length) : []
  const settingsItems = [
    PAGES.settings,
    PAGES.connections,
    caps.owner && PAGES.proxies,
    showBilling && PAGES.billing,
    canModules && PAGES.modules,
    caps.admin && PAGES.admin,
    PAGES.licence,
    PAGES.disclaimer,
    PAGES.changelog,
    PAGES.credits,
  ].filter(Boolean)

  const here = (items) => items.some((g) => location.pathname === g.to || location.pathname.startsWith(g.to + '/'))
  const updateBadge = updates > 0 && (
    <span className={'nav-badge' + (updatesBlocked >= updates ? ' nav-badge--muted' : '')}
          title={updatesBlocked >= updates
            ? `${updates} update(s) available: needs a live subscription`
            : `${updates} update(s) available`}>
      {updates}
    </span>
  )

  function openChat(id) {
    setActiveId(id)
    navigate('/dashboard/' + id)   // permanent per-chat link (survives refresh)
    go()
  }

  function startNewChat() {
    newChat()
    navigate('/dashboard')
    go()
  }

  async function removeChat(e, id) {
    e.stopPropagation()
    try {
      await api.deleteChat(id)
      if (id === activeId) { newChat(); navigate('/dashboard') }   // don't leave a dead link in the URL
      refresh()
    } catch { /* ignore */ }
  }

  // A plain function rather than a component, so the rows are not remounted on
  // every render of the sidebar.
  const item = (page, { badge = null, child = false, onClick = go } = {}) => (
    <NavLink key={page.to} to={page.to} onClick={onClick} title={child ? undefined : tip(page.label)}
      style={page.tint ? { '--tint': TINT[page.tint] || page.tint } : undefined}
      className={({ isActive }) => 'nav-item' + (page.tint ? ' nav-item--tint' : '')
        + (child ? ' nav-child' : '') + (isActive ? ' nav-item--active' : '')}>
      <page.Icon className="nav-icon" size={child ? 16 : 18} strokeWidth={1.75} />
      <span>{page.label}</span>
      {badge}
    </NavLink>
  )

  return (
    <aside className="sidebar">
      <div className="brand">
        {/* The mark is the way home. Every app puts it there, so a user who is
            lost clicks it before they look for a menu item. */}
        <Link className="brand-home" to="/dashboard" onClick={go} title={appName}>
          <img src="/entry-station-mark.png" alt={appName} width={31} height={31} className="brand-mark" />
          <span className="brand-name">{appName}</span>
        </Link>
        {/* Collapse to an icon-only rail. Desktop only: on a phone the sidebar
            is already a drawer that closes, so a second way to hide it would
            just be a button that does nothing you can see. */}
        <button
          type="button"
          className="sidebar-toggle"
          onClick={onToggleCollapse}
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          aria-expanded={!collapsed}
          title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {collapsed ? <PanelLeft size={20} strokeWidth={1.75} /> : <PanelLeftClose size={20} strokeWidth={1.75} />}
        </button>
      </div>

      <button type="button" className="new-chat" onClick={startNewChat} title={tip('New chat')}>
        <Plus size={18} strokeWidth={2} />
        <span>New chat</span>
      </button>

      <nav className="nav nav--main">
        {item(PAGES.autopilot, {
          badge: running > 0 && (
            <span className="nav-badge nav-badge--count"
                  title={`${running} Autopilot goal${running === 1 ? '' : 's'} running`}>
              {running > 9 ? '9+' : running}
            </span>
          ),
        })}
        {item(PAGES.continuum)}
        {(caps.active_modules || []).includes('life-tokens') && item(PAGES.life)}
        {item(PAGES.agents)}
        {markets.length > 0 && (
          <NavGroup id="markets" label="Markets" open={open === 'markets'} onToggle={toggle}
                    onClose={() => setOpen(null)} active={here(markets)} tip={tip}
                    icon={<Radar className="nav-icon" size={18} strokeWidth={1.75} />} tint={TINT.market}>
            {markets.map((g) => item(g, { child: true, onClick: goClose }))}
          </NavGroup>
        )}
      </nav>

      <div className="chat-history">
        <div className="history-label">Recents</div>
        {!chatsLoaded ? (
          <Loader compact label="" />
        ) : chats.length === 0 ? (
          <p className="history-empty">No conversations yet</p>
        ) : (
          chats.map((c) => (
            <button
              key={c.id}
              className={'history-item' + (c.id === activeId ? ' history-item--active' : '')}
              onClick={() => openChat(c.id)}
              title={c.title}
            >
              <InstrumentFlag symbol={detectSymbol(c.title)} size="sm" />
              <span className="history-title">{c.title}</span>
              <span className="history-del" onClick={(e) => removeChat(e, c.id)} title="Delete">
                <Trash2 size={14} strokeWidth={1.75} />
              </span>
            </button>
          ))
        )}
      </div>

      <nav className="nav nav--foot">
        {/* Hexapus's own things: what it remembers, how it is told to behave, and
            what it has been asked to do later. Its face is the icon. */}
        <NavGroup id="hexapus" label="Hexapus" open={open === 'hexapus'} onToggle={toggle}
                  onClose={() => setOpen(null)} tip={tip}
                  active={here([PAGES.memory, PAGES.prompt, PAGES.scheduled])}
                  icon={<span className="nav-icon nav-icon--bot"><EntryBot size={20} headOnly /></span>}>
          {item(PAGES.memory, { child: true, onClick: goClose })}
          {item(PAGES.prompt, { child: true, onClick: goClose })}
          {item(PAGES.scheduled, { child: true, onClick: goClose })}
        </NavGroup>

        {devGroups.length > 0 && (
          <NavGroup id="developers" label={DEVELOPERS.label} open={open === 'developers'} onToggle={toggle}
                    onClose={() => setOpen(null)} tip={tip}
                    active={here(devGroups.flatMap((g) => g.items))}
                    icon={<DEVELOPERS.Icon className="nav-icon" size={18} strokeWidth={1.75} />}>
            {devGroups.map(({ key, label, items }) => (
              <div key={key}>
                <div className="more-group-label">{label}</div>
                {items.map((g) => item(g, { child: true, onClick: goClose }))}
              </div>
            ))}
          </NavGroup>
        )}

        {item(PAGES.accounts)}
        {item(PAGES.risk)}

        <NavGroup id="settings" label="Settings" open={open === 'settings'} onToggle={toggle}
                  onClose={() => setOpen(null)} tip={tip} active={here(settingsItems)}
                  badge={canModules ? updateBadge : null}
                  icon={<Settings className="nav-icon" size={18} strokeWidth={1.75} />}>
          {settingsItems.map((p) => item(p, { child: true, onClick: goClose,
                                              badge: p === PAGES.modules ? updateBadge : null }))}
        </NavGroup>
      </nav>

      {/* Account + logout: shown only in the mobile drawer (hidden on desktop,
          where the topbar carries them). */}
      <div className="sidebar-user">
        <span className="sidebar-user-av" aria-hidden="true">{initials}</span>
        <span className="sidebar-user-name">{displayName}</span>
        <button type="button" className="sidebar-user-logout" onClick={onLogout} title="Logout">
          <LogOut size={17} strokeWidth={1.75} />
        </button>
      </div>
    </aside>
  )
}

// A row that opens a group of pages. On a desktop the group is a panel beside
// the sidebar, level with the row that opened it and kept on screen; in the
// phone drawer it opens in place under the row.
function NavGroup({ id, label, icon, tint, open, onToggle, onClose, active, badge = null, tip, children }) {
  const wrap = useRef(null)
  const btn = useRef(null)
  const pop = useRef(null)
  const [top, setTop] = useState(null)

  useLayoutEffect(() => {
    if (!open) { setTop(null); return undefined }
    const place = () => {
      if (!btn.current || !pop.current) return
      const r = btn.current.getBoundingClientRect()
      const h = pop.current.offsetHeight
      setTop(Math.max(10, Math.min(r.top - 8, window.innerHeight - h - 10)))
    }
    place()
    window.addEventListener('resize', place)
    return () => window.removeEventListener('resize', place)
  }, [open])

  // A click anywhere else closes it, on a desktop. In the drawer the group is
  // part of the column, and scrolling the column should not fold it away.
  useEffect(() => {
    if (!open) return undefined
    const onDoc = (e) => {
      if (window.matchMedia('(max-width: 860px)').matches) return
      if (wrap.current && !wrap.current.contains(e.target)) onClose()
    }
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDoc); document.removeEventListener('keydown', onKey) }
  }, [open, onClose])

  return (
    <div className="nav-group" ref={wrap}>
      <button ref={btn} type="button" title={tip(label)} aria-expanded={open}
              style={tint ? { '--tint': tint } : undefined}
              className={'nav-item nav-group-btn' + (tint ? ' nav-item--tint' : '') + (active ? ' nav-item--active' : '')
                + (open ? ' nav-group-btn--open' : '')}
              onClick={() => onToggle(id)}>
        {icon}
        <span>{label}</span>
        {!open && badge}
        <ChevronRight className={'nav-chevron-r' + (open ? ' open' : '')} size={16} strokeWidth={2} />
      </button>
      {open && (
        <div ref={pop} className="more-popup nav-flyout"
             style={top == null ? { visibility: 'hidden' } : { '--fly-top': `${top}px` }}>
          <div className="nav-flyout-title">{label}</div>
          {children}
        </div>
      )}
    </div>
  )
}
