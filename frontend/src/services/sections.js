import {
  Rocket, Bot, Timer, Brain, MessageSquareText, Wallet, ShieldCheck, Plug, CreditCard,
  Settings, Shield, Puzzle, BookOpen, SlidersHorizontal, Boxes, CalendarClock,
  CandlestickChart, Calculator, Code2, Landmark, Gauge, Newspaper, Percent, Megaphone,
  ShieldAlert, Radar, Send, Image as ImageIcon, Images, Search, Plus, Activity, MessageSquare,
  MessagesSquare, Building2, Network, Infinity as InfinityIcon, ScrollText, TriangleAlert,
  KeyRound, Award, Clock, HeartPulse, Scale, History,
} from 'lucide-react'

// Every part of the app wears one of Hexapus's six arm colours: the same arm the
// /hexapus page gives that job, so the colour means something rather than
// decorating. Defined as CSS variables (theme.css) so each theme can pick a
// shade that reads on its own background.
//
//   market  arm 1  reads the market     cyan     News, calendar, every data feed
//   view    arm 2  forms a view         green    Agents
//   risk    arm 3  sizes the risk       amber    Risk settings
//   trade   arm 4  places the trade     pink     Accounts, trading guides
//   manage  arm 5  manages it           violet   Autopilot, scheduled actions
//   learn   arm 6  learns               indigo   Memory, its prompt
//
// Settings-type pages have no arm and stay in plain ink.
export const TINT = {
  market: 'var(--tint-market)',
  view: 'var(--tint-view)',
  risk: 'var(--tint-risk)',
  trade: 'var(--tint-trade)',
  manage: 'var(--tint-manage)',
  learn: 'var(--tint-learn)',
}

export const PAGES = {
  autopilot: { to: '/goals', label: 'Autopilot', Icon: Rocket, tint: 'manage' },
  continuum: { to: '/continuum', label: 'Continuum', Icon: InfinityIcon, tint: 'manage' },
  life: { to: '/life-tokens', label: 'Life Tokens', Icon: HeartPulse, tint: 'manage' },
  agents: { to: '/analysis-agents', label: 'Agents Builder', Icon: Bot, tint: 'view' },
  scheduled: { to: '/scheduled-actions', label: 'Scheduled Actions', Icon: Timer, tint: 'manage' },
  memory: { to: '/memory', label: 'Memory', Icon: Brain, tint: 'learn' },
  prompt: { to: '/agent-prompt', label: 'Chat Agent Prompt', Icon: MessageSquareText, tint: 'learn' },
  accounts: { to: '/accounts', label: 'Accounts', Icon: Wallet, tint: 'trade' },
  risk: { to: '/risk-settings', label: 'Risk Settings', Icon: ShieldCheck, tint: 'risk' },
  settings: { to: '/settings', label: 'General', Icon: Settings },
  connections: { to: '/connections', label: 'Connections', Icon: Plug },
  proxies: { to: '/proxies', label: 'Proxies', Icon: Network },
  billing: { to: '/billing', label: 'Plans & Billing', Icon: CreditCard },
  modules: { to: '/modules', label: 'Module Store', Icon: Puzzle },
  admin: { to: '/admin', label: 'Admin', Icon: Shield },
  licence: { to: '/licence-terms', label: 'Licence Terms', Icon: ScrollText },
  disclaimer: { to: '/disclaimer-terms', label: 'Disclaimer', Icon: TriangleAlert },
  credits: { to: '/credits', label: 'Credits', Icon: Award },
  changelog: { to: '/changelog', label: 'Changelog', Icon: History },
}

// Guides nested under the "Trade API" heading.
export const TRADE_GUIDES = [
  { label: 'Orders', to: '/orders-guide', Icon: BookOpen },
  { label: 'Order Management', to: '/order-management-guide', Icon: SlidersHorizontal },
  { label: 'Account Info', to: '/account-guide', Icon: Wallet },
  { label: 'Instruments', to: '/instruments-guide', Icon: Boxes },
  { label: 'Scheduled Orders', to: '/scheduled-guide', Icon: CalendarClock },
  { label: 'Scheduled Actions', to: '/scheduled-actions-guide', Icon: Timer },
]

// CORE analysis guides only. Everything a module provides arrives from
// /api/modules/guides and joins the menu by its `nav.group`.
export const ANALYSIS_GUIDES = [
  { label: 'Analysis Agents API', to: '/analysis-api-guide', Icon: Bot },
  { label: 'Market Data', to: '/market-data-guide', Icon: CandlestickChart },
  { label: 'SL/TP Calculator', to: '/sltp-calculator', Icon: Calculator },
]

export const DEVELOPERS = { label: 'Developers', Icon: Code2 }

// The mark a page shows beside its title: the icon it has in the menu, in its
// arm's colour. Longest matching path wins, so /goals/123 is still Autopilot.
const MARKS = [
  ...Object.values(PAGES),
  ...TRADE_GUIDES.map((g) => ({ ...g, tint: 'trade' })),
  ...ANALYSIS_GUIDES.map((g) => ({ ...g, tint: 'market' })),
]

export function markFor(pathname) {
  let best = null
  for (const p of MARKS) {
    if (pathname === p.to || pathname.startsWith(p.to + '/')) {
      if (!best || p.to.length > best.to.length) best = p
    }
  }
  return best ? { Icon: best.Icon, tint: best.tint ? TINT[best.tint] : null } : null
}

// A module's guide joins the arm of the group it declares.
export const GROUP_TINT = { analysis: TINT.market, trade: TINT.trade, modules: null }

// Icons a module may name in its guide.json or module.json. A module cannot ship
// a React component, so it names one of these; anything unrecognised falls back
// to the generic module mark rather than rendering nothing.
//
// A list, not `import * as Icons`: looking an icon up by name in the whole
// library stops the bundler leaving any of it out, which put all of lucide (well
// over a thousand icons) into the public home page. Every icon a module names
// today is here; a new one shows the fallback until it is added.
const MODULE_ICONS = {
  CalendarClock, Landmark, Gauge, Newspaper, CandlestickChart, Percent, Megaphone, ShieldAlert,
  Calculator, Bot, Timer, Brain, Radar, Puzzle, Send, Image: ImageIcon, Images, Plug, BookOpen, Boxes,
  Search, Plus, ShieldCheck, Wallet, Activity, MessageSquare, MessagesSquare, Building2,
  KeyRound, Clock, HeartPulse, Scale,
}
export const moduleIcon = (name, fallback = Puzzle) => MODULE_ICONS[name] || fallback
