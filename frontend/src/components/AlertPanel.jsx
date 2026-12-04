import StatusLabel from "./StatusLabel.jsx";

export default function AlertPanel({ rows, loaded, failed, unusable = 0 }) {
  return (
    <section aria-label="Active alerts">
      <h2>Active alerts</h2>
      {failed && (
        <p role="status">
          {loaded
            ? "Alerts could not be refreshed. Showing the last available result."
            : "Alert data is unavailable. Retrying automatically."}
        </p>
      )}
      {!loaded ? (
        !failed && <p role="status">Waiting for alert data.</p>
      ) : rows.length === 0 ? (
        unusable > 0 ? (
          <p>The panel could not display the active alert records it received.</p>
        ) : (
          <p>No active alerts.</p>
        )
      ) : (
        <table>
          <caption>Alerts by severity and creation time</caption>
          <thead>
            <tr>
              <th scope="col">Severity</th>
              <th scope="col">Patient</th>
              <th scope="col">Rule</th>
              <th scope="col">Raised at (UTC)</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.alert_id}>
                <td><StatusLabel status={row.severity} /></td>
                <td>{row.patient_id}</td>
                <td>{row.rule}</td>
                <td>{row.created_at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
