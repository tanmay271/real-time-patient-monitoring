import { MISSING_VALUE } from "../pages/overview.js";
import StatusLabel from "./StatusLabel.jsx";

export default function PatientCard({ patient }) {
  return (
    <article className="patient-card" aria-labelledby={`heading-${patient.patient_id}`}>
      <h2 id={`heading-${patient.patient_id}`}>{patient.patient_id}</h2>
      <dl>
        <div>
          <dt>Device</dt>
          <dd>{patient.device_id}</dd>
        </div>
        <div>
          <dt>Status</dt>
          <dd><StatusLabel status={patient.status} /></dd>
        </div>
        <div>
          <dt>Device connection</dt>
          <dd>{patient.connection_state}</dd>
        </div>
        <div>
          <dt>Last reading (UTC)</dt>
          <dd>
            {patient.latest_reading_at ? (
              <time dateTime={patient.latest_reading_at}>{patient.latest_reading_at}</time>
            ) : MISSING_VALUE}
          </dd>
        </div>
        {patient.vitals.map(({ field, label, value }) => (
          <div key={field}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </article>
  );
}
