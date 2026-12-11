// Dismissing a toast should also clear it from the bell, and the two components
// are unrelated in the tree. A window event rather than shared state because
// neither needs the other's data, only the news that something changed.
const EVENT = 'entrystation:alerts-changed'

export const alertsChanged = () => window.dispatchEvent(new Event(EVENT))

export function onAlertsChanged(fn) {
  window.addEventListener(EVENT, fn)
  return () => window.removeEventListener(EVENT, fn)
}

// One place for every toast. HMR notices used to stack in their own corner while
// market alerts stacked in another; now anything that wants a card hands it here
// and MarketAlerts shows it, grouped with others of its kind.
const TOAST = 'entrystation:toast'

export const pushToast = (toast) => window.dispatchEvent(new CustomEvent(TOAST, { detail: toast }))

export function onToast(fn) {
  const h = (e) => fn(e.detail)
  window.addEventListener(TOAST, h)
  return () => window.removeEventListener(TOAST, h)
}

// A scheduled action reported back into a chat. MarketAlerts hears it with the
// notice; the chat page, if that chat is open, picks the report up at once.
const REPORT = 'entrystation:chat-report'

export const chatReported = (chatId) => window.dispatchEvent(new CustomEvent(REPORT, { detail: chatId }))

export function onChatReport(fn) {
  const h = (e) => fn(e.detail)
  window.addEventListener(REPORT, h)
  return () => window.removeEventListener(REPORT, h)
}

// Something is due to run at `at` (ms): look for its notice often around then,
// rather than up to half a minute late on the ordinary poll.
const EXPECT = 'entrystation:expect-alert'

export const expectAlert = (at) => window.dispatchEvent(new CustomEvent(EXPECT, { detail: at }))

export function onExpectAlert(fn) {
  const h = (e) => fn(e.detail)
  window.addEventListener(EXPECT, h)
  return () => window.removeEventListener(EXPECT, h)
}
