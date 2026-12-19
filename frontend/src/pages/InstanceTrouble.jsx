import { useEffect, useState } from 'react'
import { Check, Copy, LoaderCircle } from 'lucide-react'
import * as api from '../services/api.js'
import { useAppName } from '../services/appConfig.js'
import { DB_SYNC, DB_SYNC_INSIDE, HOME_DIR, WIN_DIR } from '../services/selfHostFixes.js'

// What a self-hosted box shows when it cannot be used yet, instead of the page it
// would otherwise guess at.
//
// It used to guess. A Docker install opened while the app was still starting got
// the entrystation.com landing page, and one whose database refused its password
// got a sign-in form for an account that did not exist; the owner had no way to
// tell that the database was the trouble, or that the set-up was waiting behind
// it. So this says what is wrong in plain words, gives the command that fixes it,
// and keeps asking the server, so it moves on by itself the moment it is fixed.

function Code({ children }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const t = setTimeout(() => setCopied(false), 1600)
    return () => clearTimeout(t)
  }, [copied])
  return (
    <div className="trouble-code">
      <button className="trouble-copy"
              onClick={() => { navigator.clipboard?.writeText(children).then(() => setCopied(true)) }}>
        {copied ? <><Check size={13} /> Copied</> : <><Copy size={13} /> Copy</>}
      </button>
      <pre><code>{children}</code></pre>
    </div>
  )
}

function explain(problem, windows, name) {
  const cd = `cd ${windows ? WIN_DIR : HOME_DIR}`
  if (problem === 'password') {
    return {
      title: 'It cannot open its database',
      lead: `${name} is running, but its database refuses the password it was given. That happens `
          + 'when the database was made by an earlier install with another password, and this '
          + 'install wrote a new one. Nothing is lost.',
      items: windows
        ? [
            { p: 'Set the database to the new password. This opens a shell inside the database:' },
            { code: `${cd}\ndocker compose exec db bash` },
            { p: 'Paste this inside it:' },
            { code: DB_SYNC_INSIDE },
            { p: 'Then leave it and restart the app:' },
            { code: 'exit\ndocker compose restart app' },
          ]
        : [
            { p: 'Set the database to the new password and restart the app:' },
            { code: `${cd}\n${DB_SYNC}\ndocker compose restart app` },
          ],
    }
  }
  if (problem === 'schema') {
    return {
      title: 'Its database is not set up yet',
      lead: 'The database answers, but the app has not made its tables. That happens when the '
          + 'database was not ready while the app started. Restart the app and it makes them:',
      items: [{ code: `${cd}\ndocker compose restart app` }],
    }
  }
  if (problem === 'unreachable') {
    return {
      title: 'It cannot reach its database',
      lead: `${name} is running, but its database is not answering. Start everything again, then `
          + 'restart the app:',
      items: [
        { code: `${cd}\ndocker compose up -d\ndocker compose restart app` },
        { p: 'If it stays here, the database\'s own log says why:' },
        { code: `${cd}\ndocker compose logs db --tail 40` },
      ],
    }
  }
  return {
    title: 'Starting up',
    lead: `The page is here, but ${name} behind it is not answering yet. On a first start that can `
        + 'take a minute or two while its database is made.',
    items: [
      { p: 'If it is still here after a few minutes, its log says why:' },
      { code: `${cd}\ndocker compose logs app --tail 40` },
      { p: 'A line saying "password authentication failed" means the database is left from an '
          + 'earlier install. The installation guide has the fix.' },
    ],
  }
}

export default function InstanceTrouble({ problem: initial }) {
  const name = useAppName()
  const [problem, setProblem] = useState(initial)
  const windows = /windows/i.test(navigator.userAgent || '')

  // Keep asking. The moment the server answers with nothing wrong, load the page
  // again so it opens where it should (the set-up on a fresh install). A server
  // that answers with a different problem shows that one instead.
  useEffect(() => {
    let alive = true
    const t = setInterval(() => {
      api.appConfig()
        .then((c) => {
          if (!alive) return
          if (c?.db_problem) setProblem(c.db_problem)
          else window.location.reload()
        })
        .catch(() => { if (alive) setProblem('starting') })
    }, 4000)
    return () => { alive = false; clearInterval(t) }
  }, [])

  const e = explain(problem, windows, name)
  return (
    <div className="auth-wrap">
      <span className="auth-topbrand">{name}</span>
      <div className="auth-card trouble-card">
        <div className="auth-head">
          <h1 className="auth-title">{e.title}</h1>
          <p className="auth-subtitle">{e.lead}</p>
        </div>
        <div className="trouble-body">
          <p className="trouble-p">These are for the Docker install, in the folder you installed into.</p>
          {e.items.map((it, i) => (it.code
            ? <Code key={i}>{it.code}</Code>
            : <p key={i} className="trouble-p">{it.p}</p>))}
        </div>
        <p className="trouble-wait">
          <LoaderCircle size={15} className="trouble-spin" />
          This page moves on by itself once it is fixed.
        </p>
        <a className="trouble-link" href="https://entrystation.com/install#trouble" target="_blank" rel="noreferrer">Installation guide: when it goes wrong</a>
      </div>
    </div>
  )
}
