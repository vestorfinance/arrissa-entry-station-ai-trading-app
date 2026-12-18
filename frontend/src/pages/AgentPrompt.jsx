import DashboardLayout from '../components/DashboardLayout.jsx'
import PromptEditor from '../components/PromptEditor.jsx'
import * as api from '../services/api.js'

// What the assistant is told, and all of it that a user may change.
//
// The whole prompt is theirs to rewrite, but not by accident. It is read-only until they
// press Edit and read what can go wrong, because this text runs an assistant that places
// real trades. It was built once and removed for that reason; the user asked for it back
// with this gate. Reset puts the original back in one press, with an undo on that.
// What must hold whatever the prompt says (the accounts it may touch, their risk settings,
// memory, goals) is added by the server after this text and is not in it.
const TEXT = {
  mainSub: 'What Hexapus is told about how to work, in chat and on Telegram. It is locked so it '
    + 'cannot be changed by accident. For most changes, Your instructions below is the safer place.',
  savedNote: 'Main prompt saved. It applies from your next message.',
  afterNote: 'Always added after this, and not editable: the accounts it may act on, your risk '
    + 'settings, your memory, your running goals, your analysis agents and what your installed '
    + 'modules can do. Autopilot goals work from their own prompt, so this does not change how a '
    + 'goal trades.',
  instructionsSub: 'Standing instructions for the assistant, on every conversation: the markets you care '
    + 'about, how cautious to be, how to format an answer. These go last, so where they disagree with '
    + 'the prompt above, yours win, and they stay when you reset it.',
  instructionsPlaceholder: 'e.g. I trade gold and the majors only, do not suggest crypto.\n'
    + 'Always give me the invalidation level before the target.\n'
    + 'Keep answers short; I will ask if I want the reasoning.',
  warning: {
    sub: 'This text controls how Hexapus behaves on your trading accounts.',
    issues: [
      { title: 'A bad edit can lose you money',
        text: 'Hexapus places real trades. Weaker wording can make it enter, size or close trades '
          + 'carelessly, and on a real-money account that loss is real.' },
      { title: 'Its safety habits are written here',
        text: 'Respecting the margin check, working out lot size from your risk instead of guessing, '
          + 'and reporting money in your account\'s currency are all in this text. Remove them and it '
          + 'stops following them.' },
      { title: 'Features can quietly stop working',
        text: 'This is also how it knows when to use each tool and how to write a trade card. Remove '
          + 'those parts and cards, charts or analysis may stop, with no error.' },
      { title: 'You stop getting improvements',
        text: 'While you use your own version, updates to the default do not reach you until you reset.' },
    ],
    hint: 'The accounts it may act on, your risk settings and Autopilot\'s limits are not part of this '
      + 'text, so an edit cannot change them. Reset to default puts the original back at any time.',
  },
}

export default function AgentPrompt() {
  return (
    <DashboardLayout title="Chat Agent Prompt">
      <PromptEditor load={api.getAgentPrompt} save={api.saveAgentPrompt} text={TEXT} reloadKey="agent" />
    </DashboardLayout>
  )
}
