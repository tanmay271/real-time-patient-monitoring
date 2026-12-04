export const PATIENT_IDS = ["P001", "P002", "P003"];

export async function fetchPatients(
  baseUrl,
  { signal, fetchImpl = fetch, getIdToken } = {},
) {
  const request = {
    method: "GET",
    cache: "no-store",
    signal,
  };

  if (getIdToken !== undefined) {
    const idToken = await getIdToken();
    if (typeof idToken !== "string" || !idToken.trim()) {
      throw new Error("A sign-in session is required to fetch patients.");
    }
    signal?.throwIfAborted();
    request.headers = { Authorization: "Bearer " + idToken };
  }

  const response = await fetchImpl(`${baseUrl}/patients`, request);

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
