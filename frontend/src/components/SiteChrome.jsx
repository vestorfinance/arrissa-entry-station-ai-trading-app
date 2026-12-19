import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { Menu, Moon, Sun, X } from 'lucide-react'
import { setThemePref } from '../services/theme.js'
import '../pages/Home.css'

// The header and footer the public pages share, so a person moving between the home page
// and the Self-host page stays in one site. A page using them needs `.home.hp` on its root.

const NAV = [
  ['how', 'How it works'],
  ['analysts', 'Analysts'],
  ['pricing', 'Pricing'],
  ['editions', 'Self-host'],
]

// The modules the footer names, in the order someone browsing would want them. Each is
// only shown if the live catalogue has it, so this can never link to something gone.
const FOOT_MODULES = ['news', 'economic-calendar', 'fedwatch', 'sentiment', 'truth-social']

let catalogue = null
export function storeCatalogue() {
  if (!catalogue) {
    catalogue = fetch('/api/store/catalog').then((r) => r.json()).catch(() => { catalogue = null; return null })
  }
  return catalogue
}

// A section of the home page, from anywhere: a plain anchor when already on it, because
// the page scrolls itself smoothly, and a route when coming from elsewhere.
function SectionLink({ to, children, ...rest }) {
  const { pathname } = useLocation()
  return pathname === '/'
    ? <a href={`#${to}`} {...rest}>{children}</a>
    : <Link to={`/#${to}`} {...rest}>{children}</Link>
}

// The logo always goes home. On the home page itself there is nowhere to navigate to, so
// it goes back to the top instead.
function Brand({ name, size = 26 }) {
  const { pathname } = useLocation()
  const toTop = (e) => {
    if (pathname !== '/') return
    e.preventDefault()
    document.querySelector('.home')?.scrollTo({ top: 0, behavior: 'smooth' })
  }
  return (
    <Link className="home-brand hp-brand" to="/" onClick={toTop} aria-label={`${name} home`}>
      <img src="/entry-station-mark.png" alt="" width={size} height={size} className="brand-mark" />
      {name}
    </Link>
  )
}

export function SiteHeader({ name }) {
  const [menu, setMenu] = useState(false)
  return (
    <header className={'home-nav' + (menu ? ' home-nav--open' : '')}>
      <div className="home-wrap home-nav-in hp-nav">
        <Brand name={name} />
        <nav className="home-nav-links">
          <Link to="/hexapus">Hexapus</Link>
          {NAV.map(([to, label]) => <SectionLink to={to} key={to}>{label}</SectionLink>)}
        </nav>
        <div className="home-nav-cta">
          <Link className="btn btn--ghost btn--sm" to="/login">Sign in</Link>
          <Link className="btn btn--primary btn--sm" to="/signup">Sign up</Link>
        </div>
        <button className="home-burger" onClick={() => setMenu((v) => !v)}
                aria-expanded={menu} aria-label={menu ? 'Close menu' : 'Open menu'}>
          {menu ? <X size={20} /> : <Menu size={20} />}
        </button>
      </div>
      {menu && (
        <div className="home-menu">
          <Link to="/hexapus" onClick={() => setMenu(false)}>Hexapus</Link>
          {NAV.map(([to, label]) => (
            <SectionLink to={to} key={to} onClick={() => setMenu(false)}>{label}</SectionLink>
          ))}
          <Link className="btn btn--ghost" to="/login">Sign in</Link>
          <Link className="btn btn--primary" to="/signup">Sign up</Link>
        </div>
      )}
    </header>
  )
}

const resolvedTheme = () => (document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark')

// Dark or light. Someone who has never chosen is following their device, and this shows
// whichever that resolved to. Choosing here is the same setting as Settings > Appearance,
// so it is still chosen after they sign in.
function ThemeSwitch() {
  const [theme, setTheme] = useState(resolvedTheme)

  // The attribute is the one source of truth, and the device can change it underneath
  // a visitor who has not chosen.
  useEffect(() => {
    const watch = new MutationObserver(() => setTheme(resolvedTheme()))
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    return () => watch.disconnect()
  }, [])

  return (
    <div className="hp-toggle hp-theme" role="group" aria-label="Theme">
      {[['dark', 'Dark', Moon], ['light', 'Light', Sun]].map(([key, label, Icon]) => (
        <button key={key} type="button" aria-pressed={theme === key}
                className={theme === key ? 'is-on' : ''} onClick={() => setThemePref(key)}>
          <Icon size={14} strokeWidth={2} /> {label}
        </button>
      ))}
    </div>
  )
}

export function SiteFooter({ name }) {
  const [store, setStore] = useState(null)
  useEffect(() => { storeCatalogue().then(setStore) }, [])
  const mods = store?.modules || []

  return (
    <footer className="hp-foot">
      <div className="hp-wrap">
        <div className="hp-foot-top">
          <div className="hp-foot-brand">
            <Brand name={name} />
            <p>Your trading intelligence and control platform. Not a broker and not a custodian. The
               account stays yours.</p>
            <div className="hp-cta hp-foot-cta">
              <Link className="btn btn--primary btn--sm" to="/signup">Sign up</Link>
              <Link className="btn btn--ghost btn--sm" to="/login">Sign in</Link>
            </div>
          </div>
          <nav className="hp-foot-links" aria-label="Footer">
            <div>
              <h4>Product</h4>
              <Link to="/hexapus">Hexapus</Link>
              <SectionLink to="how">How it works</SectionLink>
              <SectionLink to="autopilot">Autopilot</SectionLink>
              <SectionLink to="analysts">Analysts</SectionLink>
              <SectionLink to="pricing">Pricing</SectionLink>
              <Link to="/contact">Contact</Link>
            </div>
            <div>
              <h4>Modules</h4>
              {FOOT_MODULES.map((id) => mods.find((m) => m.id === id)).filter(Boolean).map((m) => (
                <Link to={`/modules/${m.id}`} key={m.id}>{m.name}</Link>
              ))}
            </div>
            <div>
              <h4>Self-host</h4>
              <SectionLink to="editions">Cloud or Community</SectionLink>
              <Link to="/install">Install guide</Link>
              <Link to="/resources">Resources</Link>
              <SectionLink to="connect">MCP and API</SectionLink>
            </div>
            <div>
              <h4>Legal</h4>
              <Link to="/terms">Terms of use</Link>
              <Link to="/privacy">Privacy policy</Link>
              <Link to="/licence">Software licence</Link>
              <Link to="/disclaimer">Third-party disclaimer</Link>
            </div>
          </nav>
        </div>

        {/* Trading is regulated and this audience is retail. Nothing on these pages promises
            a return, and this says plainly why. */}
        <div className="hp-foot-risk">
          <h4>Risk warning</h4>
          <p className="home-risk">
            Trading foreign exchange, indices and commodities on margin carries a high level of risk
            and can result in losses exceeding your deposit. {name} is an analysis and control tool,
            not a broker; it does not hold client funds and does not provide financial advice. Nothing
            here is a recommendation to trade, and no figure shown is a prediction of any future
            result. Trade only with money you can afford to lose.
          </p>
        </div>

        <div className="hp-foot-end">
          <p className="home-copy">© {new Date().getFullYear()} {name}</p>
          <ThemeSwitch />
        </div>
      </div>
      <div className="hp-foot-mark" aria-hidden="true">{name}</div>
    </footer>
  )
}
