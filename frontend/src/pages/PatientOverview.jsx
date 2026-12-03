import { useEffect, useState } from "react";
import { fetchPatients } from "../api/patients.js";
import { startPolling } from "../api/polling.js";
import PatientCard from "../components/PatientCard.jsx";
import { toOverviewCards } from "./overview.js";

export default function PatientOverview({ apiBaseUrl, getIdToken, onUnauthorized }) {
  const [patients, setPatients] = useState(null);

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
      onData: setPatients,
    });
  }, [apiBaseUrl, getIdToken, onUnauthorized]);

  return (
    <section aria-label="Patient overview" className="patient-overview">
      {toOverviewCards(patients).map((patient) => (
        <PatientCard key={patient.patient_id} patient={patient} />
      ))}
    </section>
  );
}
