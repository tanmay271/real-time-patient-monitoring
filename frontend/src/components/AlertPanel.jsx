import StatusLabel from "./StatusLabel.jsx";

export default function AlertPanel({ rows, loaded, failed = false, unusable = 0, acknowledged = false, renderAction }) {
  const title = acknowledged ? "Acknowledged alerts" : "Active alerts";
  return (
    <section aria-label={title} className="alert-panel">
      <h2>{title}</h2>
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
          <p>The panel could not display the alert records it received.</p>
        ) : acknowledged ? (
          <p>No acknowledged alerts.</p>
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
              {acknowledged && <th scope="col">Acknowledged by</th>}
              {acknowledged && <th scope="col">Acknowledged at (UTC)</th>}
              {renderAction && <th scope="col">Action</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.alert_id}>
                <td><StatusLabel status={row.severity} /></td>
                <td>{row.patient_id}</td>
                <td>{row.rule}</td>
                <td>{row.created_at}</td>
                {acknowledged && <td>{row.acknowledged_by}</td>}
                {acknowledged && <td>{row.acknowledged_at}</td>}
                {renderAction && <td>{renderAction(row)}</td>}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
