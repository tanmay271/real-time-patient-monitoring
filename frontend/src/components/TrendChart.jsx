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
      <figcaption><strong>{chart.label}</strong><span>{chart.unit}</span></figcaption>
      {chart.points.length === 0 ? (
        <p>No readings to chart yet.</p>
      ) : (
        <ResponsiveContainer width="100%" height={240}>
          <LineChart data={chart.points}>
            <CartesianGrid stroke="#dfe8e8" vertical={false} />
            <XAxis dataKey="time_label" tick={{ fill: "#607681", fontSize: 12 }} tickLine={false} axisLine={false} minTickGap={22} />
            <YAxis domain={["auto", "auto"]} tick={{ fill: "#607681", fontSize: 12 }} tickLine={false} axisLine={false} width={42} />
            <Tooltip labelFormatter={(_, payload) => payload?.[0]?.payload?.timestamp} contentStyle={{ border: "1px solid #d7e2e4", borderRadius: 8, color: "#19313b" }} />
            <Legend wrapperStyle={{ fontSize: 13, paddingTop: 8 }} />
            {chart.series.map(({ field, label, dashed }) => (
              <Line
                key={field}
                dataKey={field}
                name={label}
                dot={false}
                stroke={dashed ? "#bf6b43" : "#16776f"}
                strokeWidth={2.5}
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
