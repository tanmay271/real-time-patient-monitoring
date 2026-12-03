import { useEffect, useState } from "react";
import { fetchAlerts } from "../api/alerts.js";
import { startPolling } from "../api/polling.js";
import AlertPanel from "../components/AlertPanel.jsx";
import { countUnusableActiveAlerts, toAlertRows } from "./alerts.js";

export default function ActiveAlerts({ apiBaseUrl }) {
  const [alerts, setAlerts] = useState(null);

  useEffect(() => {
    return startPolling({
      load: (signal) => fetchAlerts(apiBaseUrl, { signal }),
      onData: setAlerts,
    });
  }, [apiBaseUrl]);

  return (
    <AlertPanel
      rows={toAlertRows(alerts)}
      loaded={alerts !== null}
      unusable={countUnusableActiveAlerts(alerts)}
    />
  );
}
