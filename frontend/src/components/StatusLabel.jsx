const LABELS = new Map([
  ["normal", { icon: "●", label: "Normal" }],
  ["warning", { icon: "▲", label: "Warning" }],
  ["critical", { icon: "◆", label: "Critical" }],
]);

export default function StatusLabel({ status }) {
  const presentation = LABELS.get(status);
  if (!presentation) return status;

  return <span className={`status-label status-label--${status}`}><span aria-hidden="true">{presentation.icon}</span> {presentation.label}</span>;
}
