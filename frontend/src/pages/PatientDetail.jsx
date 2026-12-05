import { useEffect, useState } from "react";
import { PATIENT_IDS } from "../api/patients.js";
import { startPolling } from "../api/polling.js";
import { fetchPatientReadings } from "../api/readings.js";
import TrendChart from "../components/TrendChart.jsx";
import { toTrendCharts } from "./detail.js";

export default function PatientDetail({ apiBaseUrl, getIdToken }) {
  const [patientId, setPatientId] = useState(PATIENT_IDS[0]);
  const [response, setResponse] = useState(null);
  const [failedPatientId, setFailedPatientId] = useState(null);

  useEffect(() => {
    setResponse(null);
    setFailedPatientId(null);
    return startPolling({
      load: (signal) => fetchPatientReadings(apiBaseUrl, patientId, { signal, getIdToken }),
      onData: (readings) => {
        setResponse({ patientId, readings });
        setFailedPatientId(null);
      },
      onError: () => setFailedPatientId(patientId),
    });
  }, [apiBaseUrl, patientId, getIdToken]);

  const readings = response?.patientId === patientId ? response.readings : null;
  const failed = failedPatientId === patientId;

  return (
    <section aria-label="Patient detail" className="patient-detail">
      <label htmlFor="trend-patient">Patient</label>{" "}
      <select
        id="trend-patient"
        value={patientId}
        onChange={(event) => setPatientId(event.target.value)}
      >
        {PATIENT_IDS.map((id) => (
          <option key={id} value={id}>{id}</option>
        ))}
      </select>
      {failed && (
        <p role="status">
          {readings === null
            ? "Patient readings are unavailable. Retrying automatically."
            : "Patient readings could not be refreshed. Showing the last available result."}
        </p>
      )}
      {!failed && readings === null && <p role="status">Loading patient readings.</p>}
      {!failed && readings?.length === 0 && <p role="status">No readings for this patient.</p>}
      {readings?.length > 0 && (
        <div className="trend-charts">
          {toTrendCharts(readings, patientId).charts.map((chart) => (
            <TrendChart key={chart.key} chart={chart} />
          ))}
        </div>
      )}
    </section>
  );
}
