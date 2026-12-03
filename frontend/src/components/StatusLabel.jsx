const LABELS = new Map([
  ["warning", { icon: "▲", label: "Warning" }],
  ["critical", { icon: "◆", label: "Critical" }],
]);

export default function StatusLabel({ status }) {
  const presentation = LABELS.get(status);
  if (!presentation) return status;

  return <><span aria-hidden="true">{presentation.icon}</span> {presentation.label}</>;
}
