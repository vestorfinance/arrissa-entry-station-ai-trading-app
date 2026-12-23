import { useState, useEffect, lazy, Suspense } from 'react'
import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import Login from './pages/Login.jsx'
const Signup = lazy(() => import('./pages/Signup.jsx'))
const InviteOnly = lazy(() => import('./pages/InviteOnly.jsx'))
const Buy = lazy(() => import('./pages/Buy.jsx'))
import Home from './pages/Home.jsx'
const Legal = lazy(() => import('./pages/Legal.jsx'))
const Licence = lazy(() => import('./pages/Legal.jsx').then((m) => ({ default: m.Licence })))
const Disclaimer = lazy(() => import('./pages/Legal.jsx').then((m) => ({ default: m.Disclaimer })))
const Install = lazy(() => import('./pages/Install.jsx'))
const Resources = lazy(() => import('./pages/Resources.jsx'))
const Hexapus = lazy(() => import('./pages/Hexapus.jsx'))
const Contact = lazy(() => import('./pages/Contact.jsx'))
import * as api from './services/api.js'
import { useAppConfig, instanceTrouble, isCloudHost } from './services/appConfig.js'
import InstanceTrouble from './pages/InstanceTrouble.jsx'
import { useAuth } from './context/AuthContext.jsx'

// /signup shows the form only when the SERVER says registration is reachable,
// open, or the URL carries a valid private invite (/signup?invite=CODE).
// Otherwise the invite-only wall.
//
// The server is asked every time, with or without a code, because whether
// signup is reachable is a fact only it holds. A Community instance is
// single-user: the first account may be created, since somebody has to be able
// to get in, and from the moment that user exists registration is shut for
// good. This page used to decide with a hardcoded constant and only called the
// server when a code was present, which got BOTH ends of that wrong, a fresh
// Community install could not create its own first account without an invite
// code it had no way to know, and the page's idea of "open" could disagree with
// the server's for as long as the constant went unedited.
//
// The wall is cosmetic either way: /api/signup/start applies the same rule and
// refuses regardless of what the page decided to render.
function SignupGate() {
  const invite = new URLSearchParams(useLocation().search).get('invite') || ''
  const [state, setState] = useState('checking')
  const cfg = useAppConfig()
  useEffect(() => {
    api.checkInvite(invite)
      .then((r) => setState(r.valid ? 'allow' : 'block'))
      .catch(() => setState('block'))   // unreachable server ⇒ never open by accident
  }, [invite])
  if (state === 'checking' || cfg === null) return null
  if (state === 'allow') return <Signup invite={invite} />
  // Refused because the box cannot answer, not because sign-up is closed: an
  // "invite only" wall would send a first-time owner to ask us for an invite.
  const trouble = instanceTrouble(cfg)
  return trouble ? <InstanceTrouble problem={trouble} /> : <InviteOnly />
}
const Dashboard = lazy(() => import('./pages/Dashboard.jsx'))
const Settings = lazy(() => import('./pages/Settings.jsx'))
const Billing = lazy(() => import('./pages/Billing.jsx'))
const AgentPrompt = lazy(() => import('./pages/AgentPrompt.jsx'))
const ContinuumPrompt = lazy(() => import('./pages/ContinuumPrompt.jsx'))
const Connections = lazy(() => import('./pages/Connections.jsx'))
const Proxies = lazy(() => import('./pages/Proxies.jsx'))
const LicenceTerms = lazy(() => import('./pages/LicenceTerms.jsx'))
const Credits = lazy(() => import('./pages/Credits.jsx'))
const Changelog = lazy(() => import('./pages/Changelog.jsx'))
const LifeTokens = lazy(() => import('./pages/LifeTokens.jsx'))
import { useCapabilities } from './services/capabilities.js'

// Who gets the front door.
//
// A member opening the app every morning wants their dashboard, not the pitch,
// so anyone holding a token goes straight through, exactly as `/` did before
// there was a homepage. And a Community instance has one user who already owns
// the software: marketing to them would be advertising a decision they have
// made, so their `/` stays the way in rather than a shop window.
//
// It waits for the answer instead of guessing, because guessing means the wrong
// page paints first and is then snatched away, which is what the capabilities
// cache exists to stop elsewhere in this file.
function HomeOrApp() {
  const { isAuthed } = useAuth()
  const cfg = useAppConfig()
  if (isAuthed) return <Navigate to="/dashboard" replace />
  if (cfg === null) return null
  // A self-hosted box that is still starting, or cannot read its database, says
  // so: guessing sent its owner to the landing page or a sign-in that cannot work.
  const trouble = instanceTrouble(cfg)
  if (trouble) return <InstanceTrouble problem={trouble} />
  // Nobody has an account on this box yet, so the front door is the sign-up.
  if (cfg.setup) return <Navigate to="/signup" replace />
  return cfg.edition === 'community' ? <Navigate to="/login" replace /> : <Home />
}

// The main site's own pages (the pitch, the install guide, the shop, our legal texts) belong to
// entrystation.com only. A Community box serves its owner's app and nothing of the main site:
// those pages there are stale copies at best, and an advert for what they already run.
// Legal texts have in-app copies on Community, so those go there; the rest go to the front door.
function CloudOnly({ children, community = '/' }) {
  const cfg = useAppConfig()
  if (cfg === null) return null
  const isCommunity = cfg.edition ? cfg.edition === 'community' : !isCloudHost()
  if (isCommunity) return <Navigate to={community} replace />
  return children
}

// Plans and credits exist on the hosted service. On a Community instance nobody
// is billed, so the page has nothing to say, and a link that lands on "this
// does not apply to you" is worse than no link. Existing bookmarks and the
// "Choose a plan" links go to Settings instead of a dead end.
// The instance owner: the operator on the cloud, the only user on a community box.
function OwnerOnly({ children }) {
  const caps = useCapabilities()
  if (caps && caps.owner === false) return <Navigate to="/settings" replace />
  return children
}

function ConsoleOnly({ children }) {
  const caps = useCapabilities()
  if (caps && caps.admin === false) return <Navigate to="/settings" replace />
  return children
}

function BillingOnlyWhereItApplies() {
  const caps = useCapabilities()
  if (caps && caps.billing === false) return <Navigate to="/settings" replace />
  return <Billing />
}
const Accounts = lazy(() => import('./pages/Accounts.jsx'))
const RiskSettings = lazy(() => import('./pages/RiskSettings.jsx'))
import HmrNotifier from './components/HmrNotifier.jsx'
import MarketAlerts from './components/MarketAlerts.jsx'
import TruthPill from './components/TruthPill.jsx'
import AppDialogHost from './components/AppDialog.jsx'
import ErrorBoundary from './components/ErrorBoundary.jsx'
import FreshnessWatcher from './components/FreshnessWatcher.jsx'
import WhatsNew from './components/WhatsNew.jsx'
const Memory = lazy(() => import('./pages/Memory.jsx'))
const OrdersGuide = lazy(() => import('./pages/OrdersGuide.jsx'))
const OrderManagementGuide = lazy(() => import('./pages/OrderManagementGuide.jsx'))
const AccountGuide = lazy(() => import('./pages/AccountGuide.jsx'))
const InstrumentsGuide = lazy(() => import('./pages/InstrumentsGuide.jsx'))
const ScheduledGuide = lazy(() => import('./pages/ScheduledGuide.jsx'))
const ScheduledActionsGuide = lazy(() => import('./pages/ScheduledActionsGuide.jsx'))
const ScheduledActions = lazy(() => import('./pages/ScheduledActions.jsx'))
const AnalysisApiGuide = lazy(() => import('./pages/AnalysisApiGuide.jsx'))
const Modules = lazy(() => import('./pages/Modules.jsx'))
const ModuleGuide = lazy(() => import('./pages/ModuleGuide.jsx'))
const MarketDataGuide = lazy(() => import('./pages/MarketDataGuide.jsx'))
const SltpCalculatorGuide = lazy(() => import('./pages/SltpCalculatorGuide.jsx'))
const MobileSimulator = lazy(() => import('./pages/MobileSimulator.jsx'))
const AnalysisAgents = lazy(() => import('./pages/AnalysisAgents.jsx'))
const Goals = lazy(() => import('./pages/Goals.jsx'))
const Continuum = lazy(() => import('./pages/Continuum.jsx'))
const GoalDetail = lazy(() => import('./pages/GoalDetail.jsx'))
const AnalysisAgentFlow = lazy(() => import('./pages/AnalysisAgentFlow.jsx'))
const AdminOverview = lazy(() => import('./pages/admin/AdminOverview.jsx'))
const AdminUsers = lazy(() => import('./pages/admin/AdminUsers.jsx'))
const AdminSettings = lazy(() => import('./pages/admin/AdminSettings.jsx'))
const AdminAudit = lazy(() => import('./pages/admin/AdminAudit.jsx'))
const AdminInstances = lazy(() => import('./pages/admin/AdminInstances.jsx'))
const AdminTransactions = lazy(() => import('./pages/admin/AdminTransactions.jsx'))
const AdminLicences = lazy(() => import('./pages/admin/AdminLicences.jsx'))
import ProtectedRoute from './components/ProtectedRoute.jsx'

// Once somebody is signed in, the pages they move between are fetched in the
// background, so opening one is not a blank moment while its file arrives.
// Nobody on the public pages downloads them.
const APP_PAGES = [
  () => import('./pages/Dashboard.jsx'), () => import('./pages/Goals.jsx'),
  () => import('./pages/GoalDetail.jsx'), () => import('./pages/AnalysisAgents.jsx'),
  () => import('./pages/Accounts.jsx'), () => import('./pages/RiskSettings.jsx'),
  () => import('./pages/Settings.jsx'), () => import('./pages/Connections.jsx'),
  () => import('./pages/Billing.jsx'), () => import('./pages/Memory.jsx'),
  () => import('./pages/AgentPrompt.jsx'), () => import('./pages/ScheduledActions.jsx'),
  () => import('./pages/ContinuumPrompt.jsx'),
  () => import('./pages/ModuleGuide.jsx'), () => import('./pages/Modules.jsx'),
]
function PrefetchApp() {
  const { isAuthed } = useAuth()
  useEffect(() => {
    if (!isAuthed) return undefined
    const idle = window.requestIdleCallback || ((f) => setTimeout(f, 1200))
    const cancel = window.cancelIdleCallback || clearTimeout
    const h = idle(() => APP_PAGES.forEach((load) => load().catch(() => {})))
    return () => cancel(h)
  }, [isAuthed])
  return null
}

// Real client-side routes. Add new protected pages here as the app grows.
//
// Every page except the front door and the login is loaded when it is first
// opened, not up front. The app used to be one 2 MB file, so somebody reading
// the home page on a phone downloaded the chart library and the flow builder to
// see it. Home and Login stay in the first file because they are the two pages
// people arrive on.
export default function App() {
  return (
    <>
    <ErrorBoundary>
    <Suspense fallback={null}>
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/signup" element={<SignupGate />} />
      {/* Public, and reachable without an account: somebody deciding whether to
          create one has to be able to read what they would be agreeing to. */}
      <Route path="/terms" element={<CloudOnly><Legal /></CloudOnly>} />
      <Route path="/privacy" element={<CloudOnly><Legal /></CloudOnly>} />
      <Route path="/licence" element={<CloudOnly community="/licence-terms"><Licence /></CloudOnly>} />
      <Route path="/license" element={<Navigate to="/licence" replace />} />
      <Route path="/disclaimer" element={<CloudOnly community="/disclaimer-terms"><Disclaimer /></CloudOnly>} />
      {/* Public: the buyer has no account here and is not being asked to make one. */}
      {/* The Community install guide: public, like everything else somebody
          reads before they have an account. */}
      <Route path="/install" element={<CloudOnly><Install /></CloudOnly>} />
      <Route path="/resources" element={<CloudOnly><Resources /></CloudOnly>} />
      <Route path="/hexapus" element={<CloudOnly><Hexapus /></CloudOnly>} />
      <Route path="/contact" element={<CloudOnly community="/credits"><Contact /></CloudOnly>} />
      <Route path="/modules/:id" element={<CloudOnly community="/modules"><Buy /></CloudOnly>} />
      <Route path="/buy/:id" element={<CloudOnly community="/modules"><Buy /></CloudOnly>} />
      <Route
        path="/dashboard"
        element={
          <ProtectedRoute>
            <Dashboard />
          </ProtectedRoute>
        }
      />
      <Route
        path="/dashboard/:chatId"
        element={
          <ProtectedRoute>
            <Dashboard />
          </ProtectedRoute>
        }
      />
      <Route
        path="/orders-guide"
        element={
          <ProtectedRoute>
            <OrdersGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/instruments-guide"
        element={
          <ProtectedRoute>
            <InstrumentsGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/scheduled-guide"
        element={
          <ProtectedRoute>
            <ScheduledGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/scheduled-actions-guide"
        element={
          <ProtectedRoute>
            <ScheduledActionsGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/scheduled-actions"
        element={
          <ProtectedRoute>
            <ScheduledActions />
          </ProtectedRoute>
        }
      />
      <Route
        path="/analysis-api-guide"
        element={
          <ProtectedRoute>
            <AnalysisApiGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/market-data-guide"
        element={
          <ProtectedRoute>
            <MarketDataGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/sltp-calculator"
        element={
          <ProtectedRoute>
            <SltpCalculatorGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/analysis-agents"
        element={
          <ProtectedRoute>
            <AnalysisAgents />
          </ProtectedRoute>
        }
      />
      <Route
        path="/analysis-agents/:id"
        element={
          <ProtectedRoute>
            <AnalysisAgentFlow />
          </ProtectedRoute>
        }
      />
      <Route
        path="/order-management-guide"
        element={
          <ProtectedRoute>
            <OrderManagementGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/account-guide"
        element={
          <ProtectedRoute>
            <AccountGuide />
          </ProtectedRoute>
        }
      />
      <Route
        path="/accounts"
        element={
          <ProtectedRoute>
            <Accounts />
          </ProtectedRoute>
        }
      />
      <Route
        path="/risk-settings"
        element={
          <ProtectedRoute>
            <RiskSettings />
          </ProtectedRoute>
        }
      />
      <Route
        path="/settings"
        element={
          <ProtectedRoute>
            <Settings />
          </ProtectedRoute>
        }
      />
      <Route
        path="/billing"
        element={
          <ProtectedRoute>
            <BillingOnlyWhereItApplies />
          </ProtectedRoute>
        }
      />
      <Route
        path="/memory"
        element={
          <ProtectedRoute>
            <Memory />
          </ProtectedRoute>
        }
      />
      {/* These guides became modules. The paths stay so old links, bookmarks and
          anything the assistant once linked to still land somewhere real. */}
      <Route path="/analysis-guide" element={<Navigate to="/module/truth-social" replace />} />
      <Route path="/fedwatch-guide" element={<Navigate to="/module/fedwatch" replace />} />
      <Route path="/sentiment-guide" element={<Navigate to="/module/sentiment" replace />} />
      <Route path="/bonds-guide" element={<Navigate to="/module/bond-yields" replace />} />
      <Route path="/news-guide" element={<Navigate to="/module/news" replace />} />
      <Route path="/hmr-guide" element={<Navigate to="/module/hmr" replace />} />
      {/* Autopilot: goals that run themselves. See automation-agent-plan.md. */}
      <Route path="/goals" element={<ProtectedRoute><Goals /></ProtectedRoute>} />
      <Route path="/goals/:id" element={<ProtectedRoute><GoalDetail /></ProtectedRoute>} />
      <Route path="/continuum" element={<ProtectedRoute><Continuum /></ProtectedRoute>} />
      <Route path="/continuum/prompt" element={<ProtectedRoute><ContinuumPrompt /></ProtectedRoute>} />
      <Route path="/connections" element={<ProtectedRoute><Connections /></ProtectedRoute>} />
      <Route path="/proxies" element={<ProtectedRoute><OwnerOnly><Proxies /></OwnerOnly></ProtectedRoute>} />
      <Route path="/licence-terms" element={<ProtectedRoute><LicenceTerms /></ProtectedRoute>} />
      <Route path="/disclaimer-terms" element={<ProtectedRoute><LicenceTerms doc="disclaimer" /></ProtectedRoute>} />
      <Route path="/credits" element={<ProtectedRoute><Credits /></ProtectedRoute>} />
      <Route path="/changelog" element={<ProtectedRoute><Changelog /></ProtectedRoute>} />
      <Route path="/life-tokens" element={<ProtectedRoute><LifeTokens /></ProtectedRoute>} />
      <Route path="/agent-prompt" element={<ProtectedRoute><AgentPrompt /></ProtectedRoute>} />
      <Route path="/modules" element={<ProtectedRoute><Modules /></ProtectedRoute>} />
      {/* Every page an installed module contributes, behind ONE static route.
          Router needs its routes at build time, so the module's identity travels
          in the URL and the page itself is fetched at runtime, which is how a
          ZIP adds a page to a bundle that was built without it. */}
      <Route path="/module/:id" element={<ProtectedRoute><ModuleGuide /></ProtectedRoute>} />
      {/* The console manages other people. Where there is nobody else it does
          not exist server-side either, every /api/admin route 404s, so a page
          reached by URL would only mount to fire failing requests at it. */}
      <Route path="/admin" element={<ProtectedRoute><ConsoleOnly><AdminOverview /></ConsoleOnly></ProtectedRoute>} />
      <Route path="/admin/users" element={<ProtectedRoute><ConsoleOnly><AdminUsers /></ConsoleOnly></ProtectedRoute>} />
      <Route path="/admin/settings" element={<ProtectedRoute><ConsoleOnly><AdminSettings /></ConsoleOnly></ProtectedRoute>} />
      <Route path="/admin/transactions" element={<ProtectedRoute><ConsoleOnly><AdminTransactions /></ConsoleOnly></ProtectedRoute>} />
      <Route path="/admin/licences" element={<ProtectedRoute><ConsoleOnly><CloudOnly community="/settings"><AdminLicences /></CloudOnly></ConsoleOnly></ProtectedRoute>} />
      <Route path="/admin/audit" element={<ProtectedRoute><ConsoleOnly><AdminAudit /></ConsoleOnly></ProtectedRoute>} />
      <Route path="/admin/instances" element={<ProtectedRoute><ConsoleOnly><AdminInstances /></ConsoleOnly></ProtectedRoute>} />
      {/* Dev tool: renders the app inside a phone-sized frame on any screen.
          Deliberately unprotected so /login and /signup can be previewed too,
          the page inside the frame still enforces its own auth. */}
      <Route path="/mobile-simulator" element={<MobileSimulator />} />
      {/* The front door, and only for people standing outside it. A member who
          opens the app every morning wants their dashboard, not the pitch; and a
          Community box has one user who already owns it, so selling to them
          there would be advertising a decision they have made. Both go straight
          through, exactly as before. */}
      <Route path="/" element={<HomeOrApp />} />
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
    </Suspense>
    </ErrorBoundary>
    <PrefetchApp />
    <FreshnessWatcher />
    <WhatsNew />
    <HmrNotifier />
    <MarketAlerts />
    <TruthPill />
    <AppDialogHost />
    </>
  )
}
