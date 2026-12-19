import { useEffect } from 'react'
import { Link } from 'react-router-dom'
import { Phone, Mail, Wrench } from 'lucide-react'
import { useAppName } from '../services/appConfig.js'
import { SiteHeader, SiteFooter } from '../components/SiteChrome.jsx'
import { FOUNDER, SOCIALS, SocialIcon, telHref } from '../components/ContactDetails.jsx'
import './Contact.css'

// The public Contact page: the same phone, emails and social accounts as the Credits page
// inside the app, from the one copy in ContactDetails.jsx. Main site only (CloudOnly).

export default function Contact() {
  const name = useAppName()

  useEffect(() => {
    document.title = `Contact  ${name}`
    window.scrollTo(0, 0)
  }, [name])

  return (
    <div className="home hp con">
      <SiteHeader name={name} />

      <section className="hp-hero">
        <div className="hp-wrap">
          <h1 className="hp-h1 hp-h1--sm">Contact</h1>
          <p className="hp-sub">
            Questions about {name}, your account, a module or custom work. Call, write or message,
            and you reach the person who built it.
          </p>
        </div>
      </section>

      <section className="hp-sec con-sec">
        <div className="hp-wrap con-grid">
          <article className="con-card con-wide con-person">
            <img className="con-photo" src={FOUNDER.photo} alt={`${FOUNDER.name}, also known as ${FOUNDER.aka}`}
                 width="112" height="112" />
            <div>
              <h2>{FOUNDER.name}</h2>
              <span className="con-muted">also known as {FOUNDER.aka}</span>
              <span className="con-role">{FOUNDER.role}</span>
            </div>
          </article>

          <article className="con-card">
            <h3><Phone size={18} aria-hidden="true" /> Phone</h3>
            {FOUNDER.phones.map((p) => (
              <a key={p} className="con-line" href={telHref(p)}>{p}</a>
            ))}
          </article>

          <article className="con-card">
            <h3><Mail size={18} aria-hidden="true" /> Email</h3>
            {FOUNDER.emails.map((e) => (
              <a key={e} className="con-line" href={`mailto:${e}`}>{e}</a>
            ))}
          </article>

          <article className="con-card con-wide">
            <h3>Follow and message</h3>
            <div className="con-socials">
              {SOCIALS.map((s) => (
                <a key={s.id} className="con-social" href={s.href} target="_blank" rel="noopener noreferrer"
                   aria-label={`${s.label}: ${s.handle}`}>
                  <SocialIcon id={s.id} />
                  <span><b>{s.label}</b><small>{s.handle}</small></span>
                </a>
              ))}
            </div>
          </article>

          <article className="con-card con-wide con-hire">
            <Wrench size={20} aria-hidden="true" />
            <div>
              <h3>Custom work</h3>
              <p>
                Trading platforms, AI agents, broker integrations and data pipelines, built to order.
                Call or email with what you have in mind.
              </p>
            </div>
          </article>
        </div>
      </section>

      <section className="hp-sec con-last">
        <div className="hp-wrap">
          <p className="con-fine">
            Setting up your own install? The <Link to="/install">Install guide</Link> and
            {' '}<Link to="/resources">Resources</Link> answer most questions first.
          </p>
        </div>
      </section>

      <SiteFooter name={name} />
    </div>
  )
}
