import { useEffect, useState } from "react";
import { fetchAlerts } from "../api/alerts.js";
import { startPolling } from "../api/polling.js";
import AlertPanel from "../components/AlertPanel.jsx";
import { countUnusableActiveAlerts, toAlertRows } from "./alerts.js";

export default function ActiveAlerts({ apiBaseUrl }) {
  const [alerts, setAlerts] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    return startPolling({
      load: (signal) => fetchAlerts(apiBaseUrl, { signal }),
      onData: (result) => {
        setAlerts(result);
        setFailed(false);
      },
      onError: () => setFailed(true),
    });
  }, [apiBaseUrl]);

  return (
    <AlertPanel
      rows={toAlertRows(alerts)}
      loaded={alerts !== null}
      failed={failed}
      unusable={countUnusableActiveAlerts(alerts)}
    />
  );
}
