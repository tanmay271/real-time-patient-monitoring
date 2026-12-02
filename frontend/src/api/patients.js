export const PATIENT_IDS = ["P001", "P002", "P003"];

export async function fetchPatients(
  baseUrl,
  { signal, fetchImpl = fetch } = {},
) {
  const response = await fetchImpl(`${baseUrl}/patients`, {
    method: "GET",
    cache: "no-store",
    signal,
  });

  if (!response.ok) {
    throw new Error(`GET /patients failed with status ${response.status}`);
  }

  const patients = await response.json();
  if (!Array.isArray(patients)) {
    throw new TypeError("GET /patients response must be an array");
  }

  return patients;
}
