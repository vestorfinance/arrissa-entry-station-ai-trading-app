import DashboardLayout from '../components/DashboardLayout.jsx'
import { LicenceText } from './Legal.jsx'

// A shipped legal document inside the app, opened from the Settings menu: the
// licence (LICENSE.md) or the Third-Party Disclaimer (DISCLAIMER.md). The same
// text as the public /licence and /disclaimer pages, shown with the sidebar
// still there, so reading it does not leave the app.
const TITLES = { licence: 'Licence Terms', disclaimer: 'Disclaimer' }

export default function LicenceTerms({ doc = 'licence' }) {
  return (
    <DashboardLayout title={TITLES[doc] || TITLES.licence}>
      <div className="settings-stack legal-main">
        <LicenceText doc={doc} />
      </div>
    </DashboardLayout>
  )
}
