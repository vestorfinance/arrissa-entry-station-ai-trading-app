import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { LogOut, Menu, ChevronDown, Settings, CreditCard } from 'lucide-react'
import { useAuth } from '../context/AuthContext.jsx'
import * as api from '../services/api.js'
import { forgetCapabilities, useCapabilities } from '../services/capabilities.js'
import { markFor } from '../services/sections.js'
import Notifications from './Notifications.jsx'
import CalendarPanel from './CalendarPanel.jsx'

// `mark` lets a page give its own icon and colour (a module's guide knows its
// icon; the route alone does not). Otherwise it comes from the menu's map.
export default function Topbar({ title, titleExtra = null, onMenu, mark = null }) {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const caps = useCapabilities()
  const [profile, setProfile] = useState(() => api.peekMe())   // {first_name, last_name, email}
  const [menuOpen, setMenuOpen] = useState(false)
  const menuRef = useRef(null)

  useEffect(() => {
    api.me().then(setProfile).catch(() => {})
  }, [])

  useEffect(() => {
    if (!menuOpen) return undefined
    const onDoc = (e) => { if (menuRef.current && !menuRef.current.contains(e.target)) setMenuOpen(false) }
    const onKey = (e) => { if (e.key === 'Escape') setMenuOpen(false) }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDoc); document.removeEventListener('keydown', onKey) }
  }, [menuOpen])

  const first = (profile?.first_name || '').trim()
  const last = (profile?.last_name || '').trim()
  const displayName = [first, last].filter(Boolean).join(' ')
    || (profile?.email || user?.email || '').split('@')[0]
  const initials = ((first[0] || '') + (last[0] || '')).toUpperCase()
    || (displayName[0] || '?').toUpperCase()
  const email = profile?.email || user?.email || ''

  // The account picker now lives in the chat composer + the Accounts page. We keep
  // this silent effect only to persist a DEFAULT active account the first time, so
  // trading API actions always have a target even if the user never picks one.
  useEffect(() => {
    api.getTradableAccounts().then(({ accounts, active }) => {
      if (active?.account) return
      const chosen = accounts[0]
      // Name the broker: with more than one installed, the server cannot guess
      // which, and an account picked here must not land on the wrong protocol.
      if (chosen) api.setActiveAccountUnified(chosen.broker, chosen.account_number)
        .catch(() => {})
    }).catch(() => {})
  }, [])

  function onLogout() {
    forgetCapabilities()          // the next person may not be the same person
    logout()
    navigate('/login', { replace: true })
  }

  // The chat has no mark beside its title.
  const isChat = pathname === '/dashboard' || pathname.startsWith('/dashboard/')
  const m = mark || markFor(pathname)

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button className="topbar-menu" onClick={onMenu} title="Menu" aria-label="Menu">
          <Menu size={20} strokeWidth={2} />
        </button>
        {/* No mark beside "Chat": the user took Hexapus's face off the title. */}
        {!isChat && m && (
          <span className="topbar-mark" style={m.tint ? { '--tint': m.tint } : undefined} aria-hidden="true">
            <m.Icon size={16} strokeWidth={2} />
          </span>
        )}
        <h1 className="topbar-title">{title}</h1>
        {titleExtra}
      </div>
      <div className="topbar-right">
        {/* Before the account, not after it: it is the only thing up here that
            can be waiting on you. */}
        <CalendarPanel />
        <Notifications />
        {/* The account is a menu now. "Logout" sat in the bar as a button of its
            own, the loudest word up here for the thing done least. */}
        <div className="topbar-user-wrap" ref={menuRef}>
          <button type="button" className={'topbar-user' + (menuOpen ? ' topbar-user--open' : '')}
                  title={displayName} aria-haspopup="menu" aria-expanded={menuOpen}
                  onClick={() => setMenuOpen((o) => !o)}>
            <span className="topbar-avatar" aria-hidden="true">{initials}</span>
            <span className="topbar-user-name">{displayName}</span>
            <ChevronDown size={15} strokeWidth={2} className={'topbar-user-caret' + (menuOpen ? ' open' : '')} />
          </button>
          {menuOpen && (
            <div className="topbar-menu-pop" role="menu">
              <div className="topbar-menu-who">
                <strong>{displayName}</strong>
                {email && <span>{email}</span>}
              </div>
              <Link role="menuitem" className="topbar-menu-item" to="/settings" onClick={() => setMenuOpen(false)}>
                <Settings size={16} strokeWidth={1.8} /> Settings
              </Link>
              {caps?.billing === true && (
                <Link role="menuitem" className="topbar-menu-item" to="/billing" onClick={() => setMenuOpen(false)}>
                  <CreditCard size={16} strokeWidth={1.8} /> Plans &amp; Billing
                </Link>
              )}
              <button role="menuitem" type="button" className="topbar-menu-item" onClick={onLogout}>
                <LogOut size={16} strokeWidth={1.8} /> Log out
              </button>
            </div>
          )}
        </div>
      </div>
    </header>
  )
}
