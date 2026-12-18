import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'
import DashboardLayout from '../components/DashboardLayout.jsx'
import PromptEditor from '../components/PromptEditor.jsx'
import * as api from '../services/api.js'

// What a Continuum desk is told, and all of it the client may change: the same gate as Hexapus's
// prompt (owner, 18 Dec: "a Continuum level prompt a user can edit, just like Hexapus"). One per
// desk, like its mandate. What must hold whatever the text says (it never trades, the client's
// settings and limits, its answer format) is added by the server after it.
const TEXT = {
  mainSub: 'What Continuum is told about how to run this account: when to start a goal, what to aim it at '
    + 'and when to end one. It is locked so it cannot be changed by accident. For most changes, Your '
    + 'instructions below is the safer place. Each account it runs has its own.',
  savedNote: 'Main prompt saved. It applies from its next look.',
  afterNote: 'Always added after this, and not editable: that it never trades itself, that your settings '
    + '(each goal\'s target, loss limit, style and period, goals at once, working time, what it may trade, '
    + 'the daily and drawdown limits) are enforced in code, and the form its answers take. The board it '
    + 'reads, with the markets, sessions, its record and its questions, comes with every look.',
  instructionsSub: 'Standing instructions for Continuum on this account, read on every look: what you want '
    + 'it to favour or avoid, how patient to be, when not to start a goal. These go last, so where they '
    + 'disagree with the prompt above, yours win inside your settings, and they stay when you reset it.',
  instructionsPlaceholder: 'e.g. Keep crypto for the weekends.\n'
    + 'Do not start a goal in the 30 minutes before high-impact news.\n'
    + 'End a goal that has not traded in two hours.',
  warning: {
    sub: 'This text controls how Continuum runs your account: which goals it starts, where it aims them '
      + 'and when it ends them.',
    issues: [
      { title: 'A bad edit can lose you money',
        text: 'Continuum starts the goals that trade your account. Weaker wording can make it start goals '
          + 'carelessly, aim them badly or end good ones, and on a real-money account that loss is real.' },
      { title: 'How it reads its board is written here',
        text: 'What the session numbers, its record and its questions mean, and that it acts on its own '
          + 'conclusions, are all in this text. Remove them and it misreads what it sees, with no error.' },
      { title: 'You stop getting improvements',
        text: 'While this account uses your own version, updates to the default do not reach it until '
          + 'you reset.' },
    ],
    hint: 'Your settings and limits are enforced in code, not by this text, so an edit cannot change '
      + 'them. Reset to default puts the original back at any time.',
  },
}

export default function ContinuumPrompt() {
  const [params] = useSearchParams()
  const desk = params.get('desk') || ''
  const [account, setAccount] = useState(null)
  const load = () => api.getContinuumPrompt(desk).then((r) => { setAccount(r.account); return r })
  const head = (
    <div className="prompt-desk-head">
      <Link to={`/continuum${desk ? `?desk=${encodeURIComponent(desk)}` : ''}`} className="btn btn--ghost btn--sm">
        <ArrowLeft size={14} strokeWidth={2} /> Continuum
      </Link>
      {account && <span className="muted">Account {account}</span>}
    </div>
  )
  return (
    <DashboardLayout title="Continuum Prompt">
      <PromptEditor load={load} save={(body) => api.saveContinuumPrompt(body, desk)} text={TEXT}
                    head={head} reloadKey={desk} />
    </DashboardLayout>
  )
}
