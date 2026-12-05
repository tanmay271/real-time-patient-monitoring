import { ACTIVE_STATUS } from "../api/alerts.js";
import { MISSING_VALUE } from "./overview.js";

export const SEVERITY_ORDER = ["critical", "warning"];
export const TIMESTAMP_PATTERN =
  /^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\dZ$/;

function isPlainObject(value) {
  if (value === null || typeof value !== "object") return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function matchesStatus(alert, status) {
  return isPlainObject(alert) && alert.status === status;
}

function hasUsableAlertId(alertId) {
  return typeof alertId === "string" && alertId.trim() !== "";
}

function textOrPlaceholder(value) {
  return (typeof value === "string" && value.trim()) || MISSING_VALUE;
}

function severityRank(severity) {
  const rank = SEVERITY_ORDER.indexOf(severity);
  return rank === -1 ? SEVERITY_ORDER.length : rank;
}

function placeholderCount({ patient_id, rule, severity, created_at }) {
  return [patient_id, rule, severity, created_at].filter(
    (value) => value === MISSING_VALUE,
  ).length;
}

function compareText(left, right) {
  if (left === right) return 0;
  return left < right ? -1 : 1;
}

function compareRows(left, right) {
  const leftTime = left.created_at === MISSING_VALUE ? "" : left.created_at;
  const rightTime = right.created_at === MISSING_VALUE ? "" : right.created_at;

  return (
    severityRank(left.severity) - severityRank(right.severity) ||
    compareText(rightTime, leftTime) ||
    placeholderCount(left) - placeholderCount(right) ||
    compareText(left.alert_id, right.alert_id) ||
    // Conflicting duplicates can still tie on rank, time, completeness and ID.
    compareText(left.severity, right.severity) ||
    compareText(left.patient_id, right.patient_id) ||
    compareText(left.rule, right.rule)
  );
}

export function countUnusableAlerts(alerts, status = ACTIVE_STATUS) {
  if (!Array.isArray(alerts)) return 0;

  return alerts.filter(
    (alert) => matchesStatus(alert, status) && !hasUsableAlertId(alert.alert_id),
  ).length;
}

export function toAlertRows(alerts, status = ACTIVE_STATUS) {
  if (!Array.isArray(alerts)) return [];

  const rows = [];
  for (const alert of alerts) {
    if (!matchesStatus(alert, status)) continue;

    const { alert_id, patient_id, rule, severity, created_at, acknowledged_by, acknowledged_at } = alert;
    if (!hasUsableAlertId(alert_id)) continue;

    rows.push({
      alert_id,
      patient_id: textOrPlaceholder(patient_id),
      rule: textOrPlaceholder(rule),
      severity: textOrPlaceholder(severity),
      status,
      acknowledged_by: textOrPlaceholder(acknowledged_by),
      acknowledged_at:
        typeof acknowledged_at === "string" && TIMESTAMP_PATTERN.test(acknowledged_at)
          ? acknowledged_at
          : MISSING_VALUE,
      created_at:
        typeof created_at === "string" && TIMESTAMP_PATTERN.test(created_at)
          ? created_at
          : MISSING_VALUE,
    });
  }

  const seen = new Set();
  return rows.sort(compareRows).filter(({ alert_id }) => {
    if (seen.has(alert_id)) return false;
    seen.add(alert_id);
    return true;
  });
}
