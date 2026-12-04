import { withIdToken } from "./auth.js";
import { PATIENT_IDS } from "./patients.js";

export const TREND_READING_LIMIT = 100;

export async function fetchPatientReadings(
  baseUrl,
  patientId,
  { limit = TREND_READING_LIMIT, signal, fetchImpl = fetch, getIdToken } = {},
) {
  if (!PATIENT_IDS.includes(patientId)) {
    throw new RangeError("Unknown patient ID");
  }
  if (!Number.isInteger(limit) || limit < 1 || limit > 500) {
    throw new RangeError("Reading limit must be an integer between 1 and 500");
  }

  const response = await fetchImpl(
    `${baseUrl}/patients/${encodeURIComponent(patientId)}/readings?limit=${limit}`,
    await withIdToken({ method: "GET", cache: "no-store", signal }, getIdToken),
  );

  if (!response.ok) {
    throw new Error(`GET patient readings failed with status ${response.status}`);
  }

  const readings = await response.json();
  if (!Array.isArray(readings)) {
    throw new TypeError("GET patient readings response must be an array");
  }

  return readings;
}
