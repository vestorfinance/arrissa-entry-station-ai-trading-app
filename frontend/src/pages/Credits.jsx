import { Link } from 'react-router-dom'
import { Phone, Mail, ExternalLink, Film, ScrollText, Code2, Server, Database, Image as ImageIcon,
         Heart } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import { FOUNDER, SOCIALS, SocialIcon, telHref } from '../components/ContactDetails.jsx'

// Who made EntryStation, how to reach its founder for custom work, and everything it stands
// on: the open-source projects, the data, the marks and the borrowed name. Opened
// from the Settings group in the menu, like the Licence Terms and the Disclaimer.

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
        {FOUNDER.phones.map((p) => (
          <a key={p} className="credits-contact" href={telHref(p)}>
            <Phone size={15} aria-hidden="true" /> {p}
          </a>
        ))}
        {FOUNDER.emails.map((e) => (
          <a key={e} className="credits-contact" href={`mailto:${e}`}>
            <Mail size={15} aria-hidden="true" /> {e}
          </a>
        ))}
      </div>
    </section>
  )
}
