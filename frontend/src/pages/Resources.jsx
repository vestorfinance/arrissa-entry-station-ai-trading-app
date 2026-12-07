import { useEffect } from 'react'
import { Link } from 'react-router-dom'
import { ExternalLink, Power, Zap, Globe, Check } from 'lucide-react'
import { useAppName } from '../services/appConfig.js'
import { SiteHeader, SiteFooter } from '../components/SiteChrome.jsx'
import './Resources.css'

// Resources for self-hosting: a domain, a VPS, a broker. Modelled on the
// arrissadata.com/get pages (VPS providers, brokers), with EntryStation's own
// requirements (the Install guide's Ubuntu VPS path) and its own Exness link.
//
// Logos live in /public/res-logos (not /resources: a folder named like the page can be served instead of it), fetched once from each company's own site
// icon, so this page asks no third party for anything when it is opened.
// Partner links carry rel="sponsored", and the page says which links are.

const EXNESS_SIGNUP = 'https://one.toexness.com/boarding/sign-up/a/entrystati'

const DOMAIN = {
  name: 'Namecheap', logo: '/res-logos/namecheap.png', href: 'https://www.namecheap.com/',
}

const TOP_VPS = {
  name: 'Cloud.co.za', logo: '/res-logos/cloudcoza.png',
  href: 'https://control.cloud.co.za/aff.php?aff=124', partner: true,
  blurb: 'South African cloud hosting: Ubuntu VPS on SSD storage, plans that grow with you, '
       + 'and excellent uptime. A good home for EntryStation close to your broker.',
  features: ['Ubuntu 22.04 / 24.04', 'SSD storage', 'Full root access', 'IPv4 + IPv6',
             'DDoS protection', 'Instant deploy', 'Web console', 'Scalable plans', 'SA data centre'],
}

const VPS = [
  { name: 'Cloud.co.za', logo: '/res-logos/cloudcoza.png', from: '~R55/mo', where: 'South Africa',
    href: 'https://control.cloud.co.za/aff.php?aff=124', site: 'cloud.co.za', pick: true, partner: true },
  { name: 'Hetzner', logo: '/res-logos/hetzner.png', from: '~€4.51/mo', where: 'Germany, Finland, US',
    href: 'https://www.hetzner.com/cloud', site: 'hetzner.com' },
  { name: 'Contabo', logo: '/res-logos/contabo.png', from: '~€5.99/mo', where: 'Germany, US, Asia',
    href: 'https://contabo.com/', site: 'contabo.com' },
  { name: 'DigitalOcean', logo: '/res-logos/digitalocean.png', from: '$6/mo', where: 'Global',
    href: 'https://www.digitalocean.com/', site: 'digitalocean.com' },
  { name: 'Vultr', logo: '/res-logos/vultr.png', from: '$6/mo', where: 'Global',
    href: 'https://www.vultr.com/', site: 'vultr.com' },
]

const WHY = [
  { Icon: Power, title: 'Always on',
    text: 'Autopilot, Continuum, price watches and Telegram keep working when your computer is off.' },
  { Icon: Zap, title: 'Close to your broker',
    text: 'A data-centre line reaches your broker’s servers faster and steadier than a home connection.' },
  { Icon: Globe, title: 'Fixed address, HTTPS',
    text: 'A static IP takes your domain, and Caddy gives it HTTPS for the app, the API and MCP.' },
]

const SPECS = [
  ['2 vCPU', 'minimum'], ['4 GB RAM', 'memory'], ['25 GB SSD', 'storage'],
  ['Ubuntu 22.04+', 'operating system'], ['Static IPv4', 'address'], ['Ports 80 & 443', 'open'],
]

// `gateway`: how the account connects to EntryStation. Exness uses the free,
// bundled Exness MT5 Gateway; every other MT5 broker needs the MT5 Gateway module.
const BROKERS = [
  { name: 'Exness', logo: '/res-logos/exness.png', href: EXNESS_SIGNUP, partner: true,
    tags: ['Regulated', 'FCA · CySEC'],
    blurb: 'One of the world’s largest brokers by trading volume. Founded in 2008, with raw '
         + 'spreads, instant withdrawals around the clock and account types for every level.',
    stats: [['Deposit', '$10'], ['Spread', '0.0 pips'], ['Leverage', '1:2000']],
    gateway: 'Free Exness MT5 Gateway' },
  { name: 'XM', logo: '/res-logos/xm.png', href: 'https://www.xm.com/',
    tags: ['Regulated', 'CySEC · ASIC · FSC'],
    blurb: 'Global broker since 2009 serving clients in over 190 countries, with MT4 and MT5, '
         + 'fast execution and a low minimum deposit across several account types.',
    stats: [['Deposit', '$5'], ['Platform', 'MT5'], ['Leverage', '1:1000']],
    gateway: 'MT5 Gateway module' },
  { name: 'JustMarkets', logo: '/res-logos/justmarkets.png',
    href: 'https://one.justmarkets.link/a/u1t760v8ma', partner: true,
    tags: ['Regulated', 'FSC'],
    blurb: 'Multi-asset broker for forex, metals, indices and crypto. Tight spreads, built-in '
         + 'copy trading and fast MT5 execution for new and experienced traders.',
    stats: [['Deposit', '$1'], ['Spread', '0.0 pips'], ['Leverage', '1:3000']],
    gateway: 'MT5 Gateway module' },
  { name: 'Axi', logo: '/res-logos/axi.png',
    href: 'https://www.axi.com/int/live-account?promocode=4737724', partner: true,
    tags: ['Regulated', 'ASIC · FCA'],
    blurb: 'Award-winning ECN broker regulated by ASIC and FCA. Raw spreads from 0.0 pips, no '
         + 'minimum deposit on standard accounts and strong MT4 and MT5 execution.',
    stats: [['Deposit', '$0'], ['Spread', '0.0 pips'], ['Leverage', '1:500']],
    gateway: 'MT5 Gateway module' },
  { name: 'HeroFX', logo: '/res-logos/herofx.png', href: 'https://herofx.co/?partner_code=8138744',
    partner: true, tags: ['MT5'],
    blurb: 'Commission-free trading with leverage up to 1:2000. Instant deposits and withdrawals, '
         + 'support around the clock in many languages, and account types for every style.',
    stats: [['Deposit', '$5'], ['Commission', '$0'], ['Leverage', '1:2000']],
    gateway: 'MT5 Gateway module' },
  { name: 'GatesFX', logo: '/res-logos/gatesfx.png', href: 'https://secure.gatesfx.com/links/go/2489',
    partner: true, tags: ['STP · ECN'],
    blurb: 'STP and ECN broker with account types for every level. Tight spreads from 0.0 pips, '
         + 'MT4 and MT5, low-latency execution and a low minimum deposit.',
    stats: [['Deposit', '$10'], ['Spread', '0.0 pips'], ['Leverage', '1:500']],
    gateway: 'MT5 Gateway module' },
  { name: 'IC Markets', logo: '/res-logos/icmarkets.png', href: 'https://icmarkets.com/?camp=72520',
    partner: true, tags: ['Regulated', 'ASIC · CySEC'],
    blurb: 'True ECN broker known for execution under a millisecond and raw spreads from 0.0 pips. '
         + 'A favourite of algorithmic and high-frequency traders.',
    stats: [['Deposit', '$200'], ['Spread', '0.0 pips'], ['Execution', '<1ms']],
    gateway: 'MT5 Gateway module' },
]

function Out({ href, partner, className, children }) {
  return (
    <a className={className} href={href} target="_blank"
       rel={partner ? 'noopener noreferrer sponsored' : 'noopener noreferrer'}>
      {children}
    </a>
  )
}

const Logo = ({ src, name, size }) => (
  <span className={'res-logo' + (size ? ` res-logo--${size}` : '')}>
    <img src={src} alt={`${name} logo`} loading="lazy" />
  </span>
)

export default function Resources() {
  const name = useAppName()

  useEffect(() => {
    document.title = `Resources  ${name}`
    window.scrollTo(0, 0)
  }, [name])

  return (
    <div className="home hp res">
      <SiteHeader name={name} />

      <section className="hp-hero">
        <div className="hp-wrap">
          <span className="hp-news hp-news--plain">
            <strong>Self-host</strong> Everything around your install
          </span>
          <h1 className="hp-h1 hp-h1--sm">Resources</h1>
          <p className="hp-sub">
            A domain for your address, a server that never sleeps, and a broker to trade with. The
            places we recommend for running {name} yourself, in one page.
          </p>
          <div className="res-jump">
            <a href="#domain">Domain</a>
            <a href="#vps">VPS hosting</a>
            <a href="#brokers">Brokers</a>
            <Link to="/install">Install guide</Link>
          </div>
        </div>
      </section>

      {/* ── domain ─────────────────────────────────────────────────────── */}
      <section className="hp-sec" id="domain">
        <div className="hp-wrap">
          <div className="res-domain">
            <Logo src={DOMAIN.logo} name={DOMAIN.name} size="lg" />
            <div className="res-domain-text">
              <h2>Need a domain for your API?</h2>
              <p>
                A domain gives your instance a proper HTTPS address for the app, the API and the
                MCP server, such as <code>trade.yourdomain.com</code>. Buy it, point one A record
                at your server, and the <Link to="/install">Install guide</Link> does the rest.
              </p>
            </div>
            <Out className="btn btn--primary res-domain-btn" href={DOMAIN.href}>
              Buy a domain at Namecheap <ExternalLink size={15} />
            </Out>
          </div>
        </div>
      </section>

      {/* ── VPS ────────────────────────────────────────────────────────── */}
      <section className="hp-sec" id="vps">
        <div className="hp-wrap">
          <h2 className="hp-h2">VPS hosting</h2>
          <p className="hp-lead">
            Run {name} around the clock on a server of your own, instead of depending on your
            computer being on.
          </p>

          <div className="res-pick">
            <div className="res-pick-head">
              <Logo src={TOP_VPS.logo} name={TOP_VPS.name} size="lg" />
              <div>
                <span className="res-badge res-badge--pick">Top pick</span>
                <h3>{TOP_VPS.name}</h3>
              </div>
            </div>
            <p className="res-pick-blurb">{TOP_VPS.blurb}</p>
            <div className="res-chips">
              {TOP_VPS.features.map((f) => <span key={f} className="res-chip"><Check size={13} /> {f}</span>)}
            </div>
            <div className="res-pick-cta">
              <Out className="btn btn--primary" href={TOP_VPS.href} partner>
                Get a VPS at {TOP_VPS.name} <ExternalLink size={15} />
              </Out>
              <span className="res-fine">Partner link, it supports {name}</span>
            </div>
          </div>

          <div className="res-why">
            {WHY.map(({ Icon, title, text }) => (
              <div className="res-why-cell" key={title}>
                <Icon size={20} strokeWidth={1.8} />
                <b>{title}</b>
                <p>{text}</p>
              </div>
            ))}
          </div>

          <h3 className="res-h3">Compare providers</h3>
          <div className="res-table-wrap">
            <table className="res-table">
              <thead>
                <tr><th>Provider</th><th>Smallest plan from</th><th>Locations</th><th></th></tr>
              </thead>
              <tbody>
                {VPS.map((v) => (
                  <tr key={v.name}>
                    <td>
                      <span className="res-prov">
                        <Logo src={v.logo} name={v.name} size="sm" />
                        <b>{v.name}</b>
                        {v.pick && <span className="res-badge res-badge--pick">Recommended</span>}
                      </span>
                    </td>
                    <td>{v.from}</td>
                    <td className="res-muted">{v.where}</td>
                    <td className="res-right">
                      <Out className="res-link" href={v.href} partner={v.partner}>
                        {v.site} <ExternalLink size={13} />
                      </Out>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="res-fine">
            Prices are approximate, for each provider’s smallest plan. A plan that meets the
            specs below costs more; check the provider for today’s price.
          </p>

          <h3 className="res-h3">What {name} needs</h3>
          <div className="res-specs">
            {SPECS.map(([big, small]) => (
              <div className="res-spec" key={big}><b>{big}</b><span>{small}</span></div>
            ))}
          </div>
          <p className="res-fine">
            The same as the <Link to="/install">Install guide</Link>’s Ubuntu VPS path. Running
            other things on the same server? Add their memory on top.
          </p>
        </div>
      </section>

      {/* ── brokers ────────────────────────────────────────────────────── */}
      <section className="hp-sec" id="brokers">
        <div className="hp-wrap">
          <h2 className="hp-h2">Brokers</h2>
          <p className="hp-lead">
            Brokers that work with {name} on MetaTrader 5. Open a live or demo account, then connect
            it on the Accounts page.
          </p>
          <div className="res-brokers">
            {BROKERS.map((b) => (
              <article className="res-broker" key={b.name}>
                <div className="res-broker-head">
                  <Logo src={b.logo} name={b.name} />
                  <div>
                    <h3>{b.name}</h3>
                    <div className="res-tags">
                      {b.tags.map((t) => <span key={t} className="res-badge">{t}</span>)}
                    </div>
                  </div>
                </div>
                <p className="res-broker-blurb">{b.blurb}</p>
                <div className="res-stats">
                  {b.stats.map(([k, v]) => (
                    <div key={k}><span>{k}</span><b>{v}</b></div>
                  ))}
                </div>
                <p className="res-gateway">
                  Connects through the <b>{b.gateway}</b>
                </p>
                <Out className="btn btn--primary res-broker-btn" href={b.href} partner={b.partner}>
                  Open an account <ExternalLink size={15} />
                </Out>
              </article>
            ))}
          </div>
        </div>
      </section>

      <section className="hp-sec res-last">
        <div className="hp-wrap">
          <p className="res-fine res-disclose">
            Some links on this page are partner links: opening an account or a server through them
            supports {name} at no cost to you. Deposits, spreads, leverage, prices and regulation are
            each company’s own, depend on where you live, and can change, so check theirs before you
            sign up. Trading carries a high risk of loss. See the <Link to="/disclaimer">third-party
            disclaimer</Link>.
          </p>
        </div>
      </section>

      <SiteFooter name={name} />
    </div>
  )
}
