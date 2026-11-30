import { useEffect, useState } from "react";
import { fetchPatients } from "../api/patients.js";
import { startPolling } from "../api/polling.js";
import PatientCard from "../components/PatientCard.jsx";
import { toOverviewCards } from "./overview.js";

export default function PatientOverview({ apiBaseUrl }) {
  const [patients, setPatients] = useState(null);

  useEffect(() => {
    return startPolling({
      load: (signal) => fetchPatients(apiBaseUrl, { signal }),
      onData: setPatients,
    });
  }, [apiBaseUrl]);

  return (
    <section aria-label="Patient overview" className="patient-overview">
      {toOverviewCards(patients).map((patient) => (
        <PatientCard key={patient.patient_id} patient={patient} />
      ))}
    </section>
  );
}
