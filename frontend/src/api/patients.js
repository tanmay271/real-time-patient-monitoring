import { withIdToken } from "./auth.js";

export const PATIENT_IDS = ["P001", "P002", "P003"];

export async function fetchPatients(
  baseUrl,
  { signal, fetchImpl = fetch, getIdToken } = {},
) {
  const response = await fetchImpl(
    `${baseUrl}/patients`,
    await withIdToken({ method: "GET", cache: "no-store", signal }, getIdToken),
  );

  if (!response.ok) {
    const error = new Error(`GET /patients failed with status ${response.status}`);
    error.status = response.status;
    throw error;
  }

  const patients = await response.json();
  if (!Array.isArray(patients)) {
    throw new TypeError("GET /patients response must be an array");
  }

  return patients;
}
