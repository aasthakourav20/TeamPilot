// Loaded lazily: Recharts is the largest dependency and only needed once a chart appears.
import {
  Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { ChartSpec } from "../lib/types";

/** Colours for each data series, reused in order. */
const SERIES = ["#2F5E8C", "#E8A317", "#2F7D5B", "#8A5A9E", "#B4413C", "#5E6B78", "#3E8FA6"];
const AXIS = { fontSize: 12, fill: "#5E6B78" };
/** Column name to label: "leave_days" -> "Leave days". */
const pretty = (k: string) => k.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

/**
 * Draws a ChartSpec as a bar, line or pie chart, plus a "Show the numbers" table.
 * More than 6 x-axis points get tilted labels. Default export so React.lazy can load it.
 */
export default function ChartView({ chart }: { chart: ChartSpec }) {
  const { type, data, x, y } = chart;
  const tooltip = <Tooltip formatter={(v, name) => [v as number, pretty(String(name))]}
    contentStyle={{ borderRadius: 6, border: "1px solid #D5DCE3", fontSize: 13 }} />;
  const many = y.length > 1;
  const tilt = type !== "pie" && data.length > 6;

  return (
    <figure className="chart">
      <figcaption>{chart.title}</figcaption>
      <div className="chart-box">
        <ResponsiveContainer width="100%" height={tilt ? 300 : 260}>
          {type === "pie" ? (
            <PieChart>
              <Pie data={data} dataKey={y[0]!} nameKey={x} innerRadius="45%" outerRadius="80%" paddingAngle={1}
                isAnimationActive={false} label={({ name }) => String(name)}>
                {data.map((_, i) => <Cell key={i} fill={SERIES[i % SERIES.length]} />)}
              </Pie>
              {tooltip}
            </PieChart>
          ) : type === "line" ? (
            <LineChart data={data} margin={{ top: 8, right: 12, left: 0, bottom: tilt ? 40 : 4 }}>
              <CartesianGrid stroke="#E4E9EE" vertical={false} />
              <XAxis dataKey={x} tick={AXIS} angle={tilt ? -35 : 0} textAnchor={tilt ? "end" : "middle"} interval={0} />
              <YAxis tick={AXIS} width={40} allowDecimals={false} />
              {tooltip}
              {many && <Legend formatter={pretty} />}
              {y.map((k, i) => <Line key={k} dataKey={k} stroke={SERIES[i % SERIES.length]} strokeWidth={2}
                dot={{ r: 3 }} isAnimationActive={false} />)}
            </LineChart>
          ) : (
            <BarChart data={data} margin={{ top: 8, right: 12, left: 0, bottom: tilt ? 40 : 4 }}>
              <CartesianGrid stroke="#E4E9EE" vertical={false} />
              <XAxis dataKey={x} tick={AXIS} angle={tilt ? -35 : 0} textAnchor={tilt ? "end" : "middle"} interval={0} />
              <YAxis tick={AXIS} width={40} allowDecimals={false} />
              {tooltip}
              {many && <Legend formatter={pretty} />}
              {y.map((k, i) => <Bar key={k} dataKey={k} fill={SERIES[i % SERIES.length]} radius={[3, 3, 0, 0]}
                maxBarSize={48} isAnimationActive={false} />)}
            </BarChart>
          )}
        </ResponsiveContainer>
      </div>
      <details className="chart-data">
        <summary>Show the numbers</summary>
        <table>
          <thead><tr><th>{pretty(x)}</th>{y.map((k) => <th key={k}>{pretty(k)}</th>)}</tr></thead>
          <tbody>{data.map((r, i) => <tr key={i}><td>{String(r[x])}</td>{y.map((k) => <td key={k}>{r[k]}</td>)}</tr>)}</tbody>
        </table>
      </details>
    </figure>
  );
}
