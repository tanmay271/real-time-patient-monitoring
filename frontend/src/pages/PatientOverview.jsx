import { useEffect, useState } from "react";
import { fetchPatients } from "../api/patients.js";
import { startPolling } from "../api/polling.js";
import PatientCard from "../components/PatientCard.jsx";
import { toOverviewCards } from "./overview.js";

export default function PatientOverview({ apiBaseUrl, getIdToken, onUnauthorized }) {
  const [patients, setPatients] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    return startPolling({
      load: async (signal) => {
        try {
          return await fetchPatients(apiBaseUrl, { signal, getIdToken });
        } catch (error) {
          if (error?.status === 401 && !signal.aborted) onUnauthorized?.();
          throw error;
        }
      },
      onData: (result) => {
        setPatients(result);
        setFailed(false);
      },
      onError: () => setFailed(true),
    });
  }, [apiBaseUrl, getIdToken, onUnauthorized]);

  return (
    <section aria-label="Patient overview" className="patient-overview">
      {failed && (
        <p role="status">
          {patients === null
            ? "Patient data is unavailable. Retrying automatically."
            : "Patient data could not be refreshed. Showing the last available data."}
        </p>
      )}
      {!failed && patients === null && <p role="status">Loading patient data.</p>}
      {!failed && patients?.length === 0 && <p role="status">No patient data available.</p>}
      {toOverviewCards(patients).map((patient) => (
        <PatientCard key={patient.patient_id} patient={patient} />
      ))}
    </section>
  );
}
