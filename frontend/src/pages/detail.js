import { PATIENT_IDS } from "../api/patients.js";

export const TREND_CHARTS = [
  {
    key: "spo2",
    label: "SpO2",
    unit: "%",
    series: [{ field: "spo2", label: "SpO2" }],
  },
  {
    key: "heart_rate",
    label: "Heart rate",
    unit: "bpm",
    series: [{ field: "heart_rate", label: "Heart rate" }],
  },
  {
    key: "temperature_c",
    label: "Temperature",
    unit: "°C",
    series: [{ field: "temperature_c", label: "Temperature" }],
  },
  {
    key: "blood_pressure",
    label: "Blood pressure",
    unit: "mmHg",
    series: [
      { field: "systolic_bp", label: "Systolic" },
      { field: "diastolic_bp", label: "Diastolic", dashed: true },
    ],
  },
];

const READING_ID_PATTERN = /^r-[0-9a-f]{32}$/;
const TIMESTAMP_PATTERN = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;

function isUtcTimestamp(timestamp) {
  if (typeof timestamp !== "string" || !TIMESTAMP_PATTERN.test(timestamp)) {
    return false;
  }

  const instant = new Date(timestamp);
  return (
    Number.isFinite(instant.getTime()) &&
    instant.toISOString() === `${timestamp.slice(0, 19)}.000Z`
  );
}

function isIntegerInRange(value, min, max) {
  return Number.isInteger(value) && value >= min && value <= max;
}

function isUsableReading(reading, patientId) {
  if (reading === null || typeof reading !== "object" || Array.isArray(reading)) {
    return false;
  }

  const {
    patient_id,
    reading_id,
    device_id,
    timestamp,
    heart_rate,
    spo2,
    temperature_c,
    systolic_bp,
    diastolic_bp,
  } = reading;

  return (
    patient_id === patientId &&
    typeof reading_id === "string" && READING_ID_PATTERN.test(reading_id) &&
    typeof device_id === "string" && device_id.length > 0 &&
    isUtcTimestamp(timestamp) &&
    isIntegerInRange(heart_rate, 30, 220) &&
    isIntegerInRange(spo2, 50, 100) &&
    Number.isFinite(temperature_c) && temperature_c >= 34 && temperature_c <= 41 &&
    isIntegerInRange(systolic_bp, 70, 200) &&
    isIntegerInRange(diastolic_bp, 40, 120) &&
    diastolic_bp < systolic_bp
  );
}

function filterReadings(readings, patientId) {
  const items = Array.isArray(readings) ? readings : [];
  const usable = PATIENT_IDS.includes(patientId)
    ? items.filter((reading) => isUsableReading(reading, patientId))
    : [];

  return { usable, unusableCount: items.length - usable.length };
}

export function countUnusableReadings(readings, patientId) {
  return filterReadings(readings, patientId).unusableCount;
}

export function toTrendCharts(readings, patientId) {
  const { usable, unusableCount } = filterReadings(readings, patientId);
  const byReadingId = new Map();
  for (const reading of usable) {
    if (!byReadingId.has(reading.reading_id)) {
      byReadingId.set(reading.reading_id, reading);
    }
  }

  const ordered = [...byReadingId.values()].sort(
    (left, right) =>
      left.timestamp.localeCompare(right.timestamp) ||
      left.reading_id.localeCompare(right.reading_id),
  );

  const charts = TREND_CHARTS.map((chart) => ({
    ...chart,
    points: ordered.map((reading) => {
      const { timestamp } = reading;
      const point = { timestamp, time_label: timestamp.slice(11, 19) };
      for (const { field } of chart.series) {
        point[field] = reading[field];
      }
      return point;
    }),
  }));

  return {
    patient_id: patientId,
    point_count: ordered.length,
    unusable_count: unusableCount,
    charts,
  };
}
