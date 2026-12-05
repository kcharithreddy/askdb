import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { Chart } from "../api";

// Categorical slots from the validated reference palette, in fixed order (never cycled).
const SERIES = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];

const fmt = (v: unknown) =>
  typeof v === "number" ? v.toLocaleString(undefined, { maximumFractionDigits: 2 }) : String(v ?? "");

type Props = { chart: Chart; columns: string[]; rows: unknown[][] };

export default function ChartView({ chart, columns, rows }: Props) {
  if (chart.type === "stat") {
    return (
      <div className="stat-tile">
        <div className="stat-value">{fmt(chart.value)}</div>
        <div className="stat-label">{chart.label}</div>
      </div>
    );
  }
  const idx = (c: string) => columns.indexOf(c);

  if (chart.type === "line" && chart.series) {
    // pivot: one line per value of the series column (max 3, rest dropped with a note)
    const s = idx(chart.series), x = idx(chart.x), y = idx(chart.y[0]);
    const keys = [...new Set(rows.map((r) => String(r[s])))];
    const shown = keys.slice(0, 3);
    const byX = new Map<string, Record<string, unknown>>();
    for (const r of rows) {
      const k = String(r[x]);
      const point = byX.get(k) ?? { [chart.x]: k };
      if (shown.includes(String(r[s]))) point[String(r[s])] = r[y];
      byX.set(k, point);
    }
    const data = [...byX.values()].sort((a, b) => String(a[chart.x]).localeCompare(String(b[chart.x])));
    return (
      <div className="chart">
        {keys.length > 3 && <div className="chart-note">Showing the first 3 of {keys.length} series; see the table for all.</div>}
        <ResponsiveContainer width="100%" height={260}>
          <LineChart data={data} margin={{ top: 8, right: 16, bottom: 4, left: 4 }}>
            <CartesianGrid stroke="var(--grid)" vertical={false} />
            <XAxis dataKey={chart.x} tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" />
            <YAxis tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" tickFormatter={fmt} width={64} />
            <Tooltip formatter={fmt} contentStyle={tooltipStyle} />
            <Legend wrapperStyle={{ color: "var(--text-secondary)", fontSize: 12 }} />
            {shown.map((k, i) => (
              <Line key={k} dataKey={k} stroke={SERIES[i]} strokeWidth={2} dot={false} activeDot={{ r: 4 }} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    );
  }

  const data = rows.map((r) => Object.fromEntries(columns.map((c, i) => [c, r[i]])));
  const multi = chart.y.length > 1;
  if (chart.type === "line") {
    return (
      <div className="chart">
        <ResponsiveContainer width="100%" height={260}>
          <LineChart data={data} margin={{ top: 8, right: 16, bottom: 4, left: 4 }}>
            <CartesianGrid stroke="var(--grid)" vertical={false} />
            <XAxis dataKey={chart.x} tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" />
            <YAxis tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" tickFormatter={fmt} width={64} />
            <Tooltip formatter={fmt} contentStyle={tooltipStyle} />
            {multi && <Legend wrapperStyle={{ color: "var(--text-secondary)", fontSize: 12 }} />}
            {chart.y.map((k, i) => (
              <Line key={k} dataKey={k} stroke={SERIES[i]} strokeWidth={2} dot={rows.length < 25 ? { r: 3 } : false}
                    activeDot={{ r: 5 }} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    );
  }
  const horizontal = rows.length > 8 || data.some((d) => String(d[chart.x]).length > 14);
  return (
    <div className="chart">
      <ResponsiveContainer width="100%" height={horizontal ? Math.max(200, rows.length * 28 + 40) : 260}>
        <BarChart data={data} layout={horizontal ? "vertical" : "horizontal"} barCategoryGap={4}
                  margin={{ top: 8, right: 16, bottom: 4, left: 4 }}>
          <CartesianGrid stroke="var(--grid)" vertical={horizontal} horizontal={!horizontal} />
          {horizontal ? (
            <>
              <XAxis type="number" tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" tickFormatter={fmt} />
              <YAxis type="category" dataKey={chart.x} width={170} tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" />
            </>
          ) : (
            <>
              <XAxis dataKey={chart.x} tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" />
              <YAxis tick={{ fill: "var(--text-secondary)", fontSize: 12 }} stroke="var(--axis)" tickFormatter={fmt} width={64} />
            </>
          )}
          <Tooltip formatter={fmt} contentStyle={tooltipStyle} cursor={{ fill: "var(--hover)" }} />
          {multi && <Legend wrapperStyle={{ color: "var(--text-secondary)", fontSize: 12 }} />}
          {chart.y.map((k, i) => (
            <Bar key={k} dataKey={k} fill={SERIES[i]} maxBarSize={28} stroke="var(--surface)" strokeWidth={2}
                 radius={horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

const tooltipStyle = {
  background: "var(--surface)",
  border: "1px solid var(--border)",
  borderRadius: 8,
  color: "var(--text-primary)",
  fontSize: 12,
};
