import { Component } from 'react'

// A page that throws used to leave a blank white screen and no way forward. And since pages
// load on demand, a tab left open across a deploy can ask for a file that no longer exists;
// that one fixes itself by loading the current version, once.
const STALE_FILE = /dynamically imported module|importing a module script failed|error loading dynamically|failed to fetch/i
const TRIED = 'es.reloaded-for-missing-file'

function reloadOnce() {
  try {
    const last = Number(sessionStorage.getItem(TRIED) || 0)
    if (Date.now() - last < 60000) return false
    sessionStorage.setItem(TRIED, String(Date.now()))
  } catch { /* private mode: at worst this shows the message */ }
  window.location.reload()
  return true
}

export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { failed: false, reloading: false }
  }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidCatch(error) {
    if (STALE_FILE.test(String(error?.message || error))) {
      this.setState({ reloading: reloadOnce() })
    }
  }

  render() {
    if (!this.state.failed) return this.props.children
    if (this.state.reloading) return null
    return (
      <div className="page-failed" role="alert">
        <h1>This page could not load</h1>
        <p>Nothing was lost. Reload, and it should come back.</p>
        <button type="button" className="btn btn--primary" onClick={() => window.location.reload()}>Reload</button>
      </div>
    )
  }
}
