import { getApiBaseUrl } from "./api/config.js";
import DisclaimerFooter from "./components/DisclaimerFooter.jsx";

export default function App() {
  const apiBaseUrl = getApiBaseUrl();

  return (
    <main>
      <h1>Patient Monitoring Dashboard</h1>
      <p>
        API base URL is {apiBaseUrl ? "configured" : "not configured"}.
      </p>
      <DisclaimerFooter />
    </main>
  );
}
