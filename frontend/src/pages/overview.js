import { PATIENT_IDS } from "../api/patients.js";

export const MISSING_VALUE = "—";

const CONNECTION_LABELS = new Map([
  ["connected", "Connected"],
  ["delayed", "Delayed"],
  ["disconnected", "Disconnected"],
]);

const VITAL_FIELDS = [
  { field: "heart_rate", label: "Heart rate", format: (value) => `${value} bpm` },
  { field: "spo2", label: "SpO2", format: (value) => `${value}%` },
  {
    field: "temperature_c",
    label: "Temperature",
    format: (value) => `${value.toFixed(1)} °C`,
  },
  { field: "systolic_bp", label: "Systolic BP", format: (value) => `${value} mmHg` },
  {
    field: "diastolic_bp",
    label: "Diastolic BP",
    format: (value) => `${value} mmHg`,
  },
];

function validString(value) {
  return typeof value === "string";
}

function readingTime(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(value)) {
    return null;
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toISOString().replace(".000Z", "Z") === value ? value : null;
}

function validVital(field, value) {
  if (field === "temperature_c") {
    return typeof value === "number" && Number.isFinite(value);
  }
  return Number.isInteger(value);
}

export function toOverviewCards(patients) {
  const byPatientId = new Map();
  if (Array.isArray(patients)) {
    for (const patient of patients) {
      if (
        patient !== null &&
        typeof patient === "object" &&
        PATIENT_IDS.includes(patient.patient_id) &&
        !byPatientId.has(patient.patient_id)
      ) {
        byPatientId.set(patient.patient_id, patient);
      }
    }
  }

  return PATIENT_IDS.map((patient_id) => {
    const patient = byPatientId.get(patient_id);
    return {
      patient_id,
      device_id: validString(patient?.device_id)
        ? patient.device_id
        : MISSING_VALUE,
      status: validString(patient?.status) ? patient.status : MISSING_VALUE,
      connection_state: CONNECTION_LABELS.get(patient?.connection_state) ?? MISSING_VALUE,
      latest_reading_at: readingTime(patient?.latest_reading_at),
      vitals: VITAL_FIELDS.map(({ field, label, format }) => ({
        field,
        label,
        value: validVital(field, patient?.[field])
          ? format(patient[field])
          : MISSING_VALUE,
      })),
    };
  });
}
