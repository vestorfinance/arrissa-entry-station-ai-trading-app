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
