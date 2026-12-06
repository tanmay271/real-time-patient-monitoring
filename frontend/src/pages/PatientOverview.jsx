import { useEffect, useState } from "react";
import { fetchPatients } from "../api/patients.js";
import { startPolling } from "../api/polling.js";
import PatientCard from "../components/PatientCard.jsx";
import { toOverviewCards } from "./overview.js";

export default function PatientOverview({ apiBaseUrl, getIdToken, onUnauthorized, selectedPatientId, onSelectPatient }) {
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

  const cards = toOverviewCards(patients);
  const flagged = cards.filter(({ status }) => status === "warning" || status === "critical").length;

  return (
    <section aria-label="Patient overview" className="overview-section">
      <div className="section-heading">
        <div><p className="eyebrow">Monitor</p><h2>Patient overview</h2></div>
        <div className="section-meta">
          <span>3 tracked</span>
          {patients !== null && <span>{flagged} flagged</span>}
          <span>Refreshes every 3 s</span>
        </div>
      </div>
      {failed && (
        <p className="notice" role="status">
          {patients === null
            ? "Patient data is unavailable. Retrying automatically."
            : "Patient data could not be refreshed. Showing the last available data."}
        </p>
      )}
      {!failed && patients === null && <p className="notice" role="status">Loading patient data.</p>}
      {!failed && patients?.length === 0 && <p className="notice" role="status">No patient data available.</p>}
      <div className="patient-overview">
        {cards.map((patient) => <PatientCard key={patient.patient_id} patient={patient} selected={patient.patient_id === selectedPatientId} onSelect={() => onSelectPatient?.(patient.patient_id)} />)}
      </div>
    </section>
  );
}
