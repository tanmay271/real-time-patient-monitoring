import { useEffect, useRef, useState } from "react";
import { ACKNOWLEDGED_STATUS, ACTIVE_STATUS, fetchAlerts, isAlertId, updateAlert } from "../api/alerts.js";
import { REQUEST_TIMEOUT_MS, startPolling } from "../api/polling.js";
import AlertPanel from "../components/AlertPanel.jsx";
import { countUnusableAlerts, toAlertRows } from "./alerts.js";

export default function ActiveAlerts({ apiBaseUrl, getIdToken }) {
  const [status, setStatus] = useState(ACTIVE_STATUS);
  const [snapshot, setSnapshot] = useState(null);
  const [failed, setFailed] = useState(false);
  const [pendingId, setPendingId] = useState(null);
  const [feedback, setFeedback] = useState("");
  const [updatedStatuses, setUpdatedStatuses] = useState(() => new Map());
  const pending = useRef(null);

  useEffect(() => () => {
    const controller = pending.current;
    pending.current = null;
    controller?.abort();
  }, []);

  useEffect(() => {
    setFailed(false);
    return startPolling({
      load: (signal) => fetchAlerts(apiBaseUrl, { status, signal, getIdToken }),
      onData: (alerts) => {
        setSnapshot({ status, alerts });
        setFailed(false);
      },
      onError: () => setFailed(true),
    });
  }, [apiBaseUrl, getIdToken, status]);

  const alerts = snapshot?.status === status ? snapshot.alerts : null;
  const rows = toAlertRows(alerts, status).filter(({ alert_id }) => (
    !updatedStatuses.has(alert_id) || updatedStatuses.get(alert_id) === status
  ));
  const action = status === ACTIVE_STATUS ? "acknowledge" : "resolve";
  const label = action === "acknowledge" ? "Acknowledge" : "Resolve";

  async function save(row) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setPendingId(row.alert_id);
    setFeedback("");
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

    try {
      const updated = await updateAlert(apiBaseUrl, row.alert_id, action, {
        getIdToken, signal: controller.signal,
      });
      if (pending.current !== controller) return;
      setUpdatedStatuses((previous) => new Map(previous).set(row.alert_id, updated.status));
      setFeedback(action === "acknowledge" ? "Alert acknowledged." : "Alert resolved.");
    } catch (error) {
      if (pending.current !== controller) return;
      const denied = error?.status === 401 || error?.status === 403;
      setFeedback(denied
        ? "Your session or permissions prevented the alert update."
        : "The alert update could not be confirmed. Check its current status before retrying.");
    } finally {
      clearTimeout(timeout);
      if (pending.current === controller) {
        pending.current = null;
        setPendingId(null);
      }
    }
  }

  return (
    <section className="alert-workspace" aria-label="Alert queue">
      <div className="section-heading">
        <div><p className="eyebrow">Respond</p><h2>Alert queue</h2></div>
        <label className="select-field" htmlFor="alert-list">Alert list
          <select id="alert-list" value={status} onChange={(event) => setStatus(event.target.value)}>
            <option value={ACTIVE_STATUS}>Active</option>
            <option value={ACKNOWLEDGED_STATUS}>Acknowledged</option>
          </select>
        </label>
      </div>
      {feedback && <p className="action-feedback" role="status">{feedback}</p>}
      <AlertPanel
        rows={rows}
        loaded={alerts !== null}
        failed={failed}
        unusable={countUnusableAlerts(alerts, status)}
        acknowledged={status === ACKNOWLEDGED_STATUS}
        renderAction={(row) => isAlertId(row.alert_id) && (
          <button
            type="button"
            aria-label={`${label} ${row.rule} alert for ${row.patient_id}`}
            disabled={pendingId !== null}
            onClick={() => save(row)}
          >
            {pendingId === row.alert_id ? "Saving…" : label}
          </button>
        )}
      />
    </section>
  );
}
