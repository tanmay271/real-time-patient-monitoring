export const ACTIVE_STATUS = "active";

export async function fetchAlerts(
  baseUrl,
  { status = ACTIVE_STATUS, signal, fetchImpl = fetch } = {},
) {
  const response = await fetchImpl(
    `${baseUrl}/alerts?status=${encodeURIComponent(status)}`,
    { method: "GET", cache: "no-store", signal },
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
