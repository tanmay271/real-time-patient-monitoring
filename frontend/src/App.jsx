import { getApiBaseUrl } from "./api/config.js";
import { useAuth } from "./auth/AuthProvider.jsx";
import { AUTH_STATUS } from "./auth/session.js";
import DisclaimerFooter from "./components/DisclaimerFooter.jsx";
import LoginForm from "./components/LoginForm.jsx";
import SignOutButton from "./components/SignOutButton.jsx";
import ActiveAlerts from "./pages/ActiveAlerts.jsx";
import PatientDetail from "./pages/PatientDetail.jsx";
import PatientOverview from "./pages/PatientOverview.jsx";

export default function App({ apiBaseUrl = getApiBaseUrl() }) {
  const { status, email, getIdToken, signOut } = useAuth();

  return (
    <main>
      <h1>Patient Monitoring Dashboard</h1>
      {status === AUTH_STATUS.CHECKING && <p role="status">Checking sign-in…</p>}
      {status === AUTH_STATUS.UNCONFIGURED && <p>Sign-in is not configured.</p>}
      {status === AUTH_STATUS.SIGNED_OUT && <LoginForm />}
      {status === AUTH_STATUS.SIGNED_IN && (
        <>
          <div className="session-bar">
            {email ? (
              <p>Signed in as <strong>{email}</strong></p>
            ) : (
              <p>Signed in</p>
            )}
            <SignOutButton />
          </div>
          {apiBaseUrl ? (
            <>
              {/* WEB-10: patients and active alerts first, so both fit the
                  first screen at presentation resolution; trends follow. */}
              <PatientOverview
                apiBaseUrl={apiBaseUrl}
                getIdToken={getIdToken}
                onUnauthorized={signOut}
              />
              <ActiveAlerts apiBaseUrl={apiBaseUrl} getIdToken={getIdToken} />
              <PatientDetail apiBaseUrl={apiBaseUrl} getIdToken={getIdToken} />
            </>
          ) : (
            <p>API base URL is not configured.</p>
          )}
        </>
      )}
      <DisclaimerFooter />
    </main>
  );
}
