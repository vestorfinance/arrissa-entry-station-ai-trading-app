// No em dashes anywhere on screen, including in text this app did not write.
//
// The app's own copy has none, but what the AI says, news headlines, and agent
// descriptions saved in the database arrive with them, and those reach the page by
// a hundred different routes. So this watches what is actually rendered and fixes
// it there, in one place, instead of every one of those routes having to remember.
//
// React is not disturbed: it holds a reference to each text node and writes the
// whole value when it changes, which is simply seen and cleaned again. Fields are
// not touched (what someone types is theirs), and neither is code or a raw payload,
// where the point is to show exactly what came back.
const DASH = /\s*—\s*/g
const LEAVE = new Set(['PRE', 'CODE', 'TEXTAREA', 'SCRIPT', 'STYLE', 'INPUT'])

function clean(node) {
  const text = node.nodeValue
  if (!text || !text.includes('—')) return
  if (LEAVE.has(node.parentElement?.tagName) || node.parentElement?.closest?.('pre, code, [contenteditable]')) return
  if (text.trim() === '—') { node.nodeValue = '-'; return }
  let out = text.replace(DASH, ', ')
  if (!node.previousSibling) out = out.replace(/^,\s*/, '')
  if (!node.nextSibling) out = out.replace(/,\s*$/, '')
  node.nodeValue = out
}

function sweep(root) {
  if (root.nodeType === Node.TEXT_NODE) { clean(root); return }
  if (root.nodeType !== Node.ELEMENT_NODE || LEAVE.has(root.tagName)) return
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  while (walk.nextNode()) clean(walk.currentNode)
}

export function startDashSweep(root = document.body) {
  sweep(root)
  new MutationObserver((changes) => {
    for (const c of changes) {
      if (c.type === 'characterData') clean(c.target)
      else c.addedNodes.forEach(sweep)
    }
  }).observe(root, { subtree: true, childList: true, characterData: true })
}
