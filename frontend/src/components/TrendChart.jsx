import {
  ResponsiveContainer,
  LineChart,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  Legend,
  CartesianGrid,
} from "recharts";

export default function TrendChart({ chart }) {
  return (
    <figure>
      <figcaption>{chart.label} ({chart.unit})</figcaption>
      {chart.points.length === 0 ? (
        <p>No readings to chart yet.</p>
      ) : (
        <ResponsiveContainer width="100%" height={240}>
          <LineChart data={chart.points}>
            <CartesianGrid />
            <XAxis dataKey="time_label" />
            <YAxis domain={["auto", "auto"]} />
            <Tooltip labelFormatter={(_, payload) => payload?.[0]?.payload?.timestamp} />
            <Legend />
            {chart.series.map(({ field, label, dashed }) => (
              <Line
                key={field}
                dataKey={field}
                name={label}
                dot={false}
                stroke={dashed ? "#9a3412" : "#1d4ed8"}
                strokeWidth={2}
                strokeDasharray={dashed ? "6 4" : undefined}
                isAnimationActive={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      )}
    </figure>
  );
}
