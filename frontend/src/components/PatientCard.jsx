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
          <dd>{patient.status}</dd>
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
