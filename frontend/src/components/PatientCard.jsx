import { MISSING_VALUE } from "../pages/overview.js";
import { utcLabel } from "./display.js";
import StatusLabel from "./StatusLabel.jsx";

export default function PatientCard({ patient, selected = false, onSelect }) {
  const vital = (field) => patient.vitals.find((item) => item.field === field)?.value ?? MISSING_VALUE;
  const statusClass = ["normal", "warning", "critical"].includes(patient.status)
    ? `patient-card--${patient.status}` : "patient-card--unknown";

  return (
    <article className={`patient-card ${statusClass}${selected ? " patient-card--selected" : ""}`} aria-labelledby={`heading-${patient.patient_id}`}>
      <div className="patient-card__top">
        <div><span className="card-kicker">Patient</span><h3 id={`heading-${patient.patient_id}`}><button className="patient-card__select" type="button" aria-label={`View trends for ${patient.patient_id}`} aria-pressed={selected} onClick={onSelect}>{patient.patient_id}<span aria-hidden="true">↗</span></button></h3></div>
        <StatusLabel status={patient.status} />
      </div>
      <div className="patient-card__device">
        <span>{patient.device_id}</span>
        <span className="patient-card__connection">{patient.connection_state}</span>
      </div>
      <dl className="patient-card__primary">
        <div><dt>SpO2</dt><dd>{vital("spo2")}</dd></div>
        <div><dt>Heart rate</dt><dd>{vital("heart_rate")}</dd></div>
      </dl>
      <dl className="patient-card__secondary">
        <div><dt>Temperature</dt><dd>{vital("temperature_c")}</dd></div>
        <div><dt>Systolic BP</dt><dd>{vital("systolic_bp")}</dd></div>
        <div><dt>Diastolic BP</dt><dd>{vital("diastolic_bp")}</dd></div>
      </dl>
      <div className="patient-card__reading"><span>Last reading</span><time dateTime={patient.latest_reading_at ?? undefined}>{utcLabel(patient.latest_reading_at)}</time></div>
    </article>
  );
}
