import DashboardLayout from '../components/DashboardLayout.jsx'
import { LicenceText } from './Legal.jsx'

// The software licence inside the app, opened from the Settings menu. The same
// text as the public /licence page (LicenceText reads the shipped LICENSE.md),
// shown with the sidebar still there, so reading it does not leave the app.
export default function LicenceTerms() {
  return (
    <DashboardLayout title="Licence Terms">
      <div className="settings-stack legal-main">
        <LicenceText />
      </div>
    </DashboardLayout>
  )
}
