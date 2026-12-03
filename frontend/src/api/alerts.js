import { withIdToken } from "./auth.js";

export const ACTIVE_STATUS = "active";
export const ACKNOWLEDGED_STATUS = "acknowledged";

const ALERT_ID = /^a-[0-9a-f]{32}$/;
const RESULT_STATUS = new Map([
  ["acknowledge", ACKNOWLEDGED_STATUS],
  ["resolve", "resolved"],
]);

export function isAlertId(value) {
  return typeof value === "string" && ALERT_ID.test(value);
}

export async function fetchAlerts(
  baseUrl,
  { status = ACTIVE_STATUS, signal, fetchImpl = fetch, getIdToken } = {},
) {
  const response = await fetchImpl(
    `${baseUrl}/alerts?status=${encodeURIComponent(status)}`,
    await withIdToken({ method: "GET", cache: "no-store", signal }, getIdToken),
  );

  if (!response.ok) {
    throw new Error(`GET /alerts failed with status ${response.status}`);
  }

  const alerts = await response.json();
  if (!Array.isArray(alerts)) {
    throw new TypeError("GET /alerts response must be an array");
  }

  return alerts;
}

export async function updateAlert(baseUrl, alertId, action, { getIdToken, signal, fetchImpl = fetch }) {
  if (!isAlertId(alertId) || !RESULT_STATUS.has(action)) {
    throw new TypeError("Invalid alert update.");
  }
  if (typeof getIdToken !== "function") {
    throw new Error("A sign-in session is required for this request.");
  }

  const request = await withIdToken({
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action }),
    signal,
  }, getIdToken);
  const response = await fetchImpl(`${baseUrl}/alerts/${alertId}`, request);
  if (!response.ok) {
    const error = new Error("The alert could not be updated.");
    error.status = response.status;
    throw error;
  }

  const alert = await response.json();
  if (alert?.alert_id !== alertId || alert.status !== RESULT_STATUS.get(action)) {
    throw new TypeError("The alert update could not be confirmed.");
  }
  return alert;
}
