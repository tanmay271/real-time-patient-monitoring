const RULE_LABELS = {
  low_spo2: "Low SpO2",
  high_heart_rate: "High heart rate",
  fever: "High temperature",
  abnormal_bp: "Elevated blood pressure",
  combination: "Multiple thresholds",
};

export function alertRuleLabel(rule) {
  return RULE_LABELS[rule] ?? rule;
}

export function utcLabel(value) {
  return value?.replace("T", " ").replace(/Z$/, " UTC") ?? "—";
}
