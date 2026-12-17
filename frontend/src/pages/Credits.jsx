import { Link } from 'react-router-dom'
import { Phone, Mail, ExternalLink, Film, ScrollText, Code2, Server, Database, Image as ImageIcon,
         Heart } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'

// Who made EntryStation, how to reach its founder for custom work, and everything it stands
// on: the open-source projects, the data, the marks and the borrowed name. Opened
// from the Settings group in the menu, like the Licence Terms and the Disclaimer.

const FOUNDER = {
  name: 'Ngonidzashe Jiji',
  aka: 'David Richchild',
  role: 'CEO and Founder, Arrissa (Pty) Ltd',
  photo: '/img/founder.jpg',
  phone: '+27 67 701 1284',
  emails: ['davidrichchild@gmail.com', 'arrissa.ai@gmail.com'],
}

const SOCIALS = [
  { id: 'github', label: 'GitHub', handle: 'vestorfinance', href: 'https://github.com/vestorfinance' },
  { id: 'youtube', label: 'YouTube', handle: '@davidrichchild', href: 'https://youtube.com/@davidrichchild' },
  { id: 'instagram', label: 'Instagram', handle: '@davidrichchild', href: 'https://www.instagram.com/davidrichchild' },
  { id: 'tiktok', label: 'TikTok', handle: '@arrissa.trade', href: 'https://www.tiktok.com/@arrissa.trade' },
  { id: 'telegram', label: 'Telegram', handle: 'arrissa_ai', href: 'https://t.me/arrissa_ai' },
]

// [name, what it does here, licence, link]
const OPEN_SOURCE = [
  {
    title: 'The interface',
    Icon: Code2,
    items: [
      ['React', 'The whole interface', 'MIT', 'https://react.dev'],
      ['React Router', 'Moving between pages', 'MIT', 'https://reactrouter.com'],
      ['React Flow', 'The Agents Builder canvas', 'MIT', 'https://reactflow.dev'],
      ['Lightweight Charts by TradingView', 'Every price chart', 'Apache 2.0', 'https://www.tradingview.com/lightweight-charts/'],
      ['Lucide', 'The icons', 'ISC', 'https://lucide.dev'],
      ['Marked', 'Formatting the assistant\'s replies', 'MIT', 'https://marked.js.org'],
      ['DOMPurify', 'Keeping that formatting safe', 'Apache 2.0 or MPL 2.0', 'https://github.com/cure53/DOMPurify'],
      ['Vite', 'Building the app', 'MIT', 'https://vitejs.dev'],
      ['Inter, by Rasmus Andersson', 'The typeface outside Apple devices', 'SIL Open Font License', 'https://rsms.me/inter/'],
      ['Circle Flags, by HatScripts', 'Country flags beside every instrument', 'MIT', 'https://github.com/HatScripts/circle-flags'],
    ],
  },
  {
    title: 'The engine',
    Icon: Server,
    items: [
      ['Python', 'The language everything behind the app is written in', 'PSF License', 'https://www.python.org'],
      ['FastAPI', 'The API', 'MIT', 'https://fastapi.tiangolo.com'],
      ['Starlette and Uvicorn', 'Serving it', 'BSD 3-Clause', 'https://www.uvicorn.org'],
      ['sse-starlette', 'Live streams to the browser', 'BSD 3-Clause', 'https://github.com/sysid/sse-starlette'],
      ['Pydantic', 'Checking every request', 'MIT', 'https://docs.pydantic.dev'],
      ['Psycopg', 'Talking to the database', 'LGPL 3.0', 'https://www.psycopg.org'],
      ['Requests and curl_cffi', 'Fetching market data', 'Apache 2.0 and MIT', 'https://github.com/lexiforest/curl_cffi'],
      ['Beautiful Soup', 'Reading web pages', 'MIT', 'https://www.crummy.com/software/BeautifulSoup/'],
      ['websockets', 'Live broker connections', 'BSD 3-Clause', 'https://github.com/python-websockets/websockets'],
      ['PyCryptodome and cryptography', 'Encryption and signatures', 'BSD and Apache 2.0', 'https://cryptography.io'],
      ['bcrypt and PyJWT', 'Passwords and sign-in', 'Apache 2.0 and MIT', 'https://github.com/pyca/bcrypt'],
      ['WeasyPrint and pypdfium2', 'Turning visuals into images', 'BSD 3-Clause and Apache 2.0', 'https://weasyprint.org'],
      ['Playwright', 'Browser sign-in where a broker needs one', 'Apache 2.0', 'https://playwright.dev'],
      ['OpenAI and Anthropic Python libraries', 'Connecting the AI providers you choose', 'Apache 2.0 and MIT', 'https://github.com/openai/openai-python'],
      ['email-validator, python-multipart, certifi, tzdata', 'The small things that matter', 'Unlicense, Apache 2.0, MPL 2.0', 'https://pypi.org'],
    ],
  },
  {
    title: 'Running it anywhere',
    Icon: Database,
    items: [
      ['Docker and Docker Compose', 'The one-command Community install', 'Apache 2.0', 'https://www.docker.com'],
      ['PostgreSQL', 'Where everything is kept', 'PostgreSQL License', 'https://www.postgresql.org'],
      ['Caddy', 'HTTPS for self-hosted installs', 'Apache 2.0', 'https://caddyserver.com'],
      ['Node.js', 'Building the interface', 'MIT', 'https://nodejs.org'],
      ['Chromium', 'The browser Playwright drives', 'BSD 3-Clause', 'https://www.chromium.org'],
      ['Ubuntu', 'The system inside the Docker image', 'Free software', 'https://ubuntu.com'],
    ],
  },
]

const DATA = [
  ['Central banks', 'Federal Reserve, Federal Reserve Bank of New York, European Central Bank, Bank of England, Bank of Japan, Bank of Canada, Reserve Bank of Australia, Reserve Bank of New Zealand, Swiss National Bank'],
  ['Governments', 'U.S. Department of the Treasury, Cabinet Office of Japan, GOV.UK'],
  ['Exchanges', 'CME Group (FedWatch, QuikStrike), ICE, Eurex, ASX, Montréal Exchange, Tokyo Financial Exchange'],
  ['Markets and news', 'Investing.com, TradingView, FXStreet, Yahoo Finance, Myfxbook, Truth Social'],
  ['Calendars', 'Nager.Date, Canada Holidays'],
  ['Brokers and platforms', 'Exness, TradeLocker, MetaQuotes MetaTrader 5, Telegram'],
  ['Open standards', 'Model Context Protocol'],
  ['AI model prices', 'OpenRouter\'s public model list'],
]

const MARKS = [
  ['AI providers', 'OpenAI, Anthropic, Google Gemini, xAI Grok, Groq, DeepSeek, OpenRouter', 'Each company\'s published brand assets and Wikimedia Commons. The Gemini mark via Freepik.'],
  ['Brokers and services', 'Exness, TradeLocker, MetaTrader 5, Myfxbook, Telegram', 'Each company\'s published brand assets.'],
  ['Payments', 'Visa, Mastercard, Paystack', 'The official files on Wikimedia Commons. Mastercard is shown exactly as issued.'],
  ['Self-hosting resources', 'Namecheap, Cloud.co.za, Hetzner, Contabo, DigitalOcean, Vultr, XM, JustMarkets, Axi, HeroFX, GatesFX', 'Each company\'s own website icon.'],
  ['The President\'s photo', 'Official portrait of Donald J. Trump', 'By Shealah Craighead, The White House. Public domain.'],
  ['Made for EntryStation', 'The EntryStation logo, Hexapus, the instrument marks for gold, oil, indices and crypto, and the alert sounds', 'Original work.'],
]

export default function Credits() {
  return (
    <DashboardLayout title="Credits">
      <div className="settings-stack credits">
        <Founder />

        <section className="card credits-card">
          <div className="card-head">
            <Film size={18} />
            <div>
              <h2 className="card-title">The name Continuum Transfunctioner</h2>
            </div>
          </div>
          <div className="credits-body">
            <p>
              The Continuum Transfunctioner is the mysterious device at the heart of the film
              <em> Dude, Where's My Car?</em> (2000), directed by Danny Leiner and released by
              20th Century Fox. In the film its mystery is only exceeded by its power. We borrowed
              the name, with affection, for the part of EntryStation that runs your Autopilot
              goals for you.
            </p>
            <p className="credits-note">EntryStation is not connected with the film or its makers.</p>
          </div>
        </section>

        <section className="card credits-card">
          <div className="card-head">
            <ScrollText size={18} />
            <div>
              <h2 className="card-title">The licence</h2>
            </div>
          </div>
          <div className="credits-body">
            <p>
              EntryStation is shared under the Sustainable Use License, written by n8n GmbH for
              <a href="https://n8n.io" target="_blank" rel="noopener noreferrer"> n8n</a>. Their
              licence showed how to keep software open to read, run and change while it still
              pays for its own development. Thank you to the n8n team for writing it and letting
              others use it.
            </p>
            <Link className="credits-link" to="/licence-terms">Read EntryStation's licence terms</Link>
          </div>
        </section>

        {OPEN_SOURCE.map((group) => (
          <section key={group.title} className="card credits-card">
            <div className="card-head">
              <group.Icon size={18} />
              <div>
                <h2 className="card-title">Open source: {group.title.toLowerCase()}</h2>
              </div>
            </div>
            <ul className="credits-list">
              {group.items.map(([name, role, licence, href]) => (
                <li key={name}>
                  <a href={href} target="_blank" rel="noopener noreferrer" className="credits-name">
                    {name} <ExternalLink size={12} aria-hidden="true" />
                  </a>
                  <span className="credits-role">{role}</span>
                  <span className="credits-licence">{licence}</span>
                </li>
              ))}
            </ul>
          </section>
        ))}

        <section className="card credits-card">
          <div className="card-head">
            <Database size={18} />
            <div>
              <h2 className="card-title">Data and connections</h2>
              <p className="card-sub">
                The market data, research and connections EntryStation and its modules read. Each
                belongs to its publisher.
              </p>
            </div>
          </div>
          <dl className="credits-defs">
            {DATA.map(([k, v]) => (
              <div key={k}><dt>{k}</dt><dd>{v}</dd></div>
            ))}
          </dl>
        </section>

        <section className="card credits-card">
          <div className="card-head">
            <ImageIcon size={18} />
            <div>
              <h2 className="card-title">Logos and images</h2>
              <p className="card-sub">
                Logos are trademarks of their owners, shown only to name the services EntryStation
                connects to. No endorsement is implied.
              </p>
            </div>
          </div>
          <dl className="credits-defs">
            {MARKS.map(([k, what, from]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{what}<span className="credits-from">{from}</span></dd>
              </div>
            ))}
          </dl>
        </section>

        <section className="card credits-card credits-thanks">
          <Heart size={18} aria-hidden="true" />
          <p>
            EntryStation exists because thousands of people gave their work away for free. To every
            maintainer, contributor and publisher above: thank you.
          </p>
        </section>
      </div>
    </DashboardLayout>
  )
}

function Founder() {
  return (
    <section className="card credits-founder">
      <img className="credits-photo" src={FOUNDER.photo} alt={`${FOUNDER.name}, also known as ${FOUNDER.aka}`}
           width="132" height="132" />
      <div className="credits-who">
        <span className="credits-eyebrow">Created and designed by</span>
        <h2 className="credits-founder-name">{FOUNDER.name}</h2>
        <span className="credits-aka">also known as {FOUNDER.aka}</span>
        <span className="credits-role-line">{FOUNDER.role}</span>
        <div className="credits-socials">
          {SOCIALS.map((s) => (
            <a key={s.id} className="credits-social" href={s.href} target="_blank" rel="noopener noreferrer"
               title={`${s.label}: ${s.handle}`} aria-label={`${s.label}: ${s.handle}`}>
              <SocialIcon id={s.id} />
              <span>{s.label}</span>
            </a>
          ))}
        </div>
      </div>
      <div className="credits-hire">
        <span className="credits-hire-title">For custom work</span>
        <p>Trading platforms, AI agents, broker integrations and data pipelines, built to order.</p>
        <a className="credits-contact" href={`tel:${FOUNDER.phone.replace(/\s/g, '')}`}>
          <Phone size={15} aria-hidden="true" /> {FOUNDER.phone}
        </a>
        {FOUNDER.emails.map((e) => (
          <a key={e} className="credits-contact" href={`mailto:${e}`}>
            <Mail size={15} aria-hidden="true" /> {e}
          </a>
        ))}
      </div>
    </section>
  )
}

// Brand marks drawn here: the icon set has none, and a module-free page should not
// fetch them from someone else's server.
function SocialIcon({ id }) {
  const common = { width: 16, height: 16, viewBox: '0 0 24 24', 'aria-hidden': true }
  if (id === 'github') return (
    <svg {...common} fill="currentColor"><path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12" /></svg>
  )
  if (id === 'youtube') return (
    <svg {...common} fill="currentColor"><path d="M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z" /></svg>
  )
  if (id === 'instagram') return (
    <svg {...common} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <rect x="2" y="2" width="20" height="20" rx="5" ry="5" />
      <path d="M16 11.37A4 4 0 1 1 12.63 8 4 4 0 0 1 16 11.37z" />
      <line x1="17.5" y1="6.5" x2="17.51" y2="6.5" />
    </svg>
  )
  if (id === 'tiktok') return (
    <svg {...common} fill="currentColor"><path d="M12.525.02c1.31-.02 2.61-.01 3.91-.02.08 1.53.63 3.09 1.75 4.17 1.12 1.11 2.7 1.62 4.24 1.79v4.03c-1.44-.05-2.89-.35-4.2-.97-.57-.26-1.1-.59-1.62-.93-.01 2.92.01 5.84-.02 8.75-.08 1.4-.54 2.79-1.35 3.94-1.31 1.92-3.58 3.17-5.91 3.21-1.43.08-2.86-.31-4.08-1.03-2.02-1.19-3.44-3.37-3.65-5.71-.02-.5-.03-1-.01-1.49.18-1.9 1.12-3.72 2.58-4.96 1.66-1.44 3.98-2.13 6.15-1.72.02 1.48-.04 2.96-.04 4.44-.99-.32-2.15-.23-3.02.37-.63.41-1.11 1.04-1.36 1.75-.21.51-.15 1.07-.14 1.61.24 1.64 1.82 3.02 3.5 2.87 1.12-.01 2.19-.66 2.77-1.61.19-.33.4-.67.41-1.06.1-1.79.06-3.57.07-5.36.01-4.03-.01-8.05.02-12.07z" /></svg>
  )
  if (id === 'telegram') return (
    <svg {...common} fill="currentColor"><path d="M11.944 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0a12 12 0 0 0-.056 0zm4.962 7.224c.1-.002.321.023.465.14a.506.506 0 0 1 .171.325c.016.093.036.306.02.472-.18 1.898-.962 6.502-1.36 8.627-.168.9-.499 1.201-.82 1.23-.696.065-1.225-.46-1.9-.902-1.056-.693-1.653-1.124-2.678-1.8-1.185-.78-.417-1.21.258-1.91.177-.184 3.247-2.977 3.307-3.23.007-.032.014-.15-.056-.212s-.174-.041-.249-.024c-.106.024-1.793 1.14-5.061 3.345-.48.33-.913.49-1.302.48-.428-.008-1.252-.241-1.865-.44-.752-.245-1.349-.374-1.297-.789.027-.216.325-.437.893-.663 3.498-1.524 5.83-2.529 6.998-3.014 3.332-1.386 4.025-1.627 4.476-1.635z" /></svg>
  )
  return null
}
