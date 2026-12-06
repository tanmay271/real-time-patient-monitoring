import { useState } from "react";
import { getApiBaseUrl } from "./api/config.js";
import { PATIENT_IDS } from "./api/patients.js";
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
  const [selectedPatientId, setSelectedPatientId] = useState(PATIENT_IDS[0]);

  function showPatientTrends(patientId) {
    setSelectedPatientId(patientId);
    document.getElementById("patient-trends")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  return (
    <main className="app-shell">
      <header className="site-header">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 40 40" fill="none">
              <path d="M5 21h8l4-9 6 17 4-8h8" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </span>
          <span className="brand-copy"><strong>Patient Monitoring</strong><small>Telemetry dashboard</small></span>
        </div>
        <span className="environment-badge">Educational prototype</span>
      </header>
      {status !== AUTH_STATUS.SIGNED_IN && (
        <section className="login-layout" aria-label="Sign in">
          <div className="login-intro">
            <p className="eyebrow">Synthetic patient telemetry</p>
            <h1>Patient Monitoring Dashboard</h1>
            <p>Review current readings, follow trends, and manage alerts from one authenticated view.</p>
            <div className="login-intro-detail">
              <span className="login-intro-number">03</span>
              <span>Simulated patients<br />P001 · P002 · P003</span>
            </div>
          </div>
          <div className="login-panel">
            <p className="eyebrow">Access</p>
            <h2>Sign in</h2>
            <p>Use your project account to open the monitoring dashboard.</p>
            {status === AUTH_STATUS.CHECKING && <p role="status">Checking sign-in…</p>}
            {status === AUTH_STATUS.UNCONFIGURED && <p role="status">Sign-in is not configured.</p>}
            {status === AUTH_STATUS.SIGNED_OUT && <LoginForm />}
          </div>
        </section>
      )}
      {status === AUTH_STATUS.SIGNED_IN && (
        <>
          <div className="page-heading">
            <div>
              <p className="eyebrow">Live overview</p>
              <h1>Patient Monitoring Dashboard</h1>
              <p className="page-subtitle">Current state and trends for three synthetic patients.</p>
            </div>
            <div className="session-bar">
              <span className="session-identity">{email ?? "Signed in"}</span>
              <SignOutButton />
            </div>
          </div>
          {apiBaseUrl ? (
            <>
              <PatientOverview
                apiBaseUrl={apiBaseUrl}
                getIdToken={getIdToken}
                onUnauthorized={signOut}
                selectedPatientId={selectedPatientId}
                onSelectPatient={showPatientTrends}
              />
              <ActiveAlerts apiBaseUrl={apiBaseUrl} getIdToken={getIdToken} />
              <PatientDetail apiBaseUrl={apiBaseUrl} getIdToken={getIdToken} patientId={selectedPatientId} onSelectPatient={setSelectedPatientId} />
            </>
          ) : (
            <p className="notice">API base URL is not configured.</p>
          )}
        </>
      )}
      <DisclaimerFooter />
    </main>
  );
}
