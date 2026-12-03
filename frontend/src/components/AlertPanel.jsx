export default function AlertPanel({ rows, loaded }) {
  return (
    <section aria-label="Active alerts">
      <h2>Active alerts</h2>
      {!loaded ? (
        <p>Waiting for alert data.</p>
      ) : rows.length === 0 ? (
        <p>No active alerts.</p>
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
                <td>{row.severity}</td>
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
