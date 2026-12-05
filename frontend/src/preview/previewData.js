/*
 * Synthetic responses for the WEB-10 layout preview, shaped as in docs/api.md.
 * P001 is normal, P002 runs falling_oxygen and is critical, and P003 has a
 * fever and a disconnected device, so every status and connection label and
 * both alert severities appear on screen at once.
 */

export const PREVIEW_API_BASE_URL = "https://layout-preview.invalid";

const STEP_SECONDS = 5;
const READING_COUNT = 100;
const P003_SILENT_SECONDS = 45; // its device stopped: "disconnected" after 30 s

function hex32(seed) {
  return seed.toString(16).padStart(32, "0");
}

function utc(date) {
  return date.toISOString().replace(/\.\d{3}Z$/, "Z");
}

function readingsFor(patientId, now) {
  const rows = [];
  const end = now.getTime() - (patientId === "P003" ? P003_SILENT_SECONDS * 1000 : 0);
  for (let i = 0; i < READING_COUNT; i += 1) {
    const at = new Date(end - i * STEP_SECONDS * 1000);
    const progress = (READING_COUNT - i) / READING_COUNT; // 0 oldest .. 1 newest
    const wobble = Math.round(Math.sin(i / 7) * 2);
    const reading = {
      reading_id: `r-${hex32(patientId.charCodeAt(3) * 1000 + i)}`,
      patient_id: patientId,
      device_id: `DEV-${patientId}-01`,
      timestamp: utc(at),
      heart_rate: 74 + wobble,
      spo2: 98,
      temperature_c: 36.8,
      systolic_bp: 120 + wobble,
      diastolic_bp: 80,
    };
    if (patientId === "P002") {
      reading.spo2 = Math.round(97 - 9 * progress);
      reading.heart_rate = Math.round(78 + 30 * progress) + wobble;
    }
    if (patientId === "P003") {
      reading.temperature_c = Math.round((36.9 + 1.6 * progress) * 10) / 10;
    }
    rows.push(reading);
  }
  return rows;
}

function patients(now) {
  const states = {
    P001: ["normal", "connected"],
    P002: ["critical", "connected"],
    P003: ["warning", "disconnected"],
  };
  return Object.entries(states).map(([patientId, [status, connection_state]]) => {
    const { reading_id, timestamp, ...latest } = readingsFor(patientId, now)[0];
    return { ...latest, latest_reading_at: timestamp, status, connection_state };
  });
}

const alerts = [
  ["P002", "low_spo2", "critical", 30],
  ["P002", "combination", "warning", 60],
  ["P003", "fever", "warning", 90],
  ["P002", "high_heart_rate", "warning", 120],
].map(([patient_id, rule, severity, ageSeconds], index) => ({
  alert_id: `a-${hex32(0xa1e7 + index)}`,
  patient_id,
  rule,
  severity,
  status: "active",
  ageSeconds,
  acknowledged_by: null,
  acknowledged_at: null,
  resolved_at: null,
}));

function json(body, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  }));
}

export function previewFetch(input, init = {}) {
  const url = new URL(typeof input === "string" ? input : input.url);
  if (url.origin !== PREVIEW_API_BASE_URL) {
    return Promise.reject(new TypeError("layout preview: network access is disabled"));
  }
  const now = new Date();
  const method = (init.method ?? "GET").toUpperCase();

  if (method === "GET" && url.pathname === "/patients") {
    return json(patients(now));
  }
  const readings = url.pathname.match(/^\/patients\/(P00[123])\/readings$/);
  if (method === "GET" && readings) {
    return json(readingsFor(readings[1], now));
  }
  if (method === "GET" && url.pathname === "/alerts") {
    const status = url.searchParams.get("status") ?? "active";
    return json(alerts
      .filter((alert) => alert.status === status)
      .map(({ ageSeconds, ...alert }) => ({
        ...alert,
        created_at: utc(new Date(now.getTime() - ageSeconds * 1000)),
      })));
  }
  const patch = url.pathname.match(/^\/alerts\/(a-[0-9a-f]{32})$/);
  if (method === "PATCH" && patch) {
    const alert = alerts.find((row) => row.alert_id === patch[1]);
    const { action } = JSON.parse(init.body);
    if (alert && action === "acknowledge" && alert.status === "active") {
      Object.assign(alert, {
        status: "acknowledged",
        acknowledged_by: "operator@example.test",
        acknowledged_at: utc(now),
      });
    } else if (alert && action === "resolve" && alert.status === "acknowledged") {
      Object.assign(alert, { status: "resolved", resolved_at: utc(now) });
    } else {
      return json({ error: { code: "INVALID_ALERT_TRANSITION", message: "invalid transition" } }, 400);
    }
    const { ageSeconds, ...body } = alert;
    return json({ ...body, created_at: utc(new Date(now.getTime() - ageSeconds * 1000)) });
  }
  return json({ error: { code: "NOT_FOUND", message: "not found" } }, 404);
}
