import { useState } from "react";

const PAGE = 20;

const cell = (v: unknown) =>
  v === null || v === undefined ? <span className="null">NULL</span>
  : typeof v === "number" ? v.toLocaleString(undefined, { maximumFractionDigits: 4 })
  : String(v);

export default function ResultTable({ columns, rows, truncated }: { columns: string[]; rows: unknown[][]; truncated: boolean }) {
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE));
  const slice = rows.slice(page * PAGE, page * PAGE + PAGE);
  const download = () => {
    const esc = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const csv = [columns.map(esc).join(","), ...rows.map((r) => r.map(esc).join(","))].join("\n");
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
    a.download = "askdb-result.csv";
    a.click();
  };
  return (
    <div className="table-wrap">
      <div className="table-scroll">
        <table>
          <thead>
            <tr>{columns.map((c) => <th key={c}>{c}</th>)}</tr>
          </thead>
          <tbody>
            {slice.map((r, i) => (
              <tr key={i}>{r.map((v, j) => <td key={j} className={typeof v === "number" ? "num" : ""}>{cell(v)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="table-foot">
        <span>
          {rows.length.toLocaleString()} row{rows.length === 1 ? "" : "s"}
          {truncated && " (limited; refine the question to see the rest)"}
        </span>
        <span className="spacer" />
        {pages > 1 && (
          <span className="pager">
            <button className="ghost" disabled={page === 0} onClick={() => setPage(page - 1)}>‹</button>
            {page + 1} / {pages}
            <button className="ghost" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>›</button>
          </span>
        )}
        <button className="ghost" onClick={download}>Download CSV</button>
      </div>
    </div>
  );
}
