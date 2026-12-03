import { useEffect, useState } from "react";
import { PATIENT_IDS } from "../api/patients.js";
import { startPolling } from "../api/polling.js";
import { fetchPatientReadings } from "../api/readings.js";
import TrendChart from "../components/TrendChart.jsx";
import { toTrendCharts } from "./detail.js";

export default function PatientDetail({ apiBaseUrl }) {
  const [patientId, setPatientId] = useState(PATIENT_IDS[0]);
  const [response, setResponse] = useState(null);

  useEffect(() => {
    setResponse(null);
    return startPolling({
      load: (signal) => fetchPatientReadings(apiBaseUrl, patientId, { signal }),
      onData: (readings) => setResponse({ patientId, readings }),
    });
  }, [apiBaseUrl, patientId]);

  const readings = response?.patientId === patientId ? response.readings : null;

  return (
    <section aria-label="Patient detail">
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
      {toTrendCharts(readings, patientId).charts.map((chart) => (
        <TrendChart key={chart.key} chart={chart} />
      ))}
    </section>
  );
}
