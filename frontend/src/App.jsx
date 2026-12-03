import { getApiBaseUrl } from "./api/config.js";
import DisclaimerFooter from "./components/DisclaimerFooter.jsx";
import ActiveAlerts from "./pages/ActiveAlerts.jsx";
import PatientOverview from "./pages/PatientOverview.jsx";

export default function App() {
  const apiBaseUrl = getApiBaseUrl();

  return (
    <main>
      <h1>Patient Monitoring Dashboard</h1>
      {apiBaseUrl ? (
        <>
          <PatientOverview apiBaseUrl={apiBaseUrl} />
          <ActiveAlerts apiBaseUrl={apiBaseUrl} />
        </>
      ) : (
        <p>API base URL is not configured.</p>
      )}
      <DisclaimerFooter />
    </main>
  );
}
