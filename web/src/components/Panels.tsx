import { useEffect, useState } from "react";
import { api, type RunDetail, type SchemaInfo } from "../api";

export function Drawer({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside className="drawer" role="dialog" aria-label={title} onClick={(e) => e.stopPropagation()}>
        <header>
          <h2>{title}</h2>
          <button className="ghost" onClick={onClose} aria-label="Close">✕</button>
        </header>
        <div className="drawer-body">{children}</div>
      </aside>
    </div>
  );
}

export function TraceView({ runId }: { runId: string }) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.run(runId).then(setRun).catch((e) => setErr(e.message));
  }, [runId]);
  if (err) return <div className="callout bad">{err}</div>;
  if (!run) return <div className="muted"><span className="spinner" /> Loading…</div>;
  return (
    <div className="trace">
      <dl className="facts">
        <dt>Status</dt><dd>{run.status}{run.failure ? ` — ${run.failure}` : ""}</dd>
        <dt>Question</dt><dd>{run.question}</dd>
        {run.standalone_question !== run.question && (<><dt>Standalone</dt><dd>{run.standalone_question}</dd></>)}
        <dt>Model</dt><dd>{run.model}</dd>
        <dt>Attempts</dt><dd>{run.attempts} ({run.repairs} repairs)</dd>
        <dt>Cost</dt><dd>{run.tokens.toLocaleString()} tokens · ${run.cost_usd.toFixed(5)} · {Math.round(run.latency_ms)} ms</dd>
      </dl>
      {run.steps.map((s, i) => (
        <details key={i} className="trace-step" open={s.step === "generate" || s.step === "repair"}>
          <summary><strong>{s.step}</strong> <span className="muted">{s.duration_ms.toFixed(0)} ms</span></summary>
          <pre>{JSON.stringify({ input: s.input, output: s.output }, null, 2)}</pre>
        </details>
      ))}
    </div>
  );
}

export function SchemaView({ dbId }: { dbId: string }) {
  const [schema, setSchema] = useState<SchemaInfo | null>(null);
  const [q, setQ] = useState("");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setSchema(null);
    api.schema(dbId).then(setSchema).catch((e) => setErr(e.message));
  }, [dbId]);
  if (err) return <div className="callout bad">{err}</div>;
  if (!schema) return <div className="muted"><span className="spinner" /> Loading…</div>;
  const term = q.toLowerCase();
  const tables = schema.tables.filter((t) => !term || t.name.toLowerCase().includes(term) ||
    t.columns.some((c) => c.name.toLowerCase().includes(term)));
  return (
    <div className="schema">
      <input className="search" placeholder="Filter tables and columns" value={q} onChange={(e) => setQ(e.target.value)} />
      {Object.keys(schema.glossary ?? {}).length > 0 && (
        <details className="glossary">
          <summary>Business definitions</summary>
          <dl>{Object.entries(schema.glossary).flatMap(([k, v]) => [<dt key={k}>{k}</dt>, <dd key={`${k}-d`}>{v}</dd>])}</dl>
        </details>
      )}
      {tables.map((t) => (
        <details key={t.name} className="schema-table" open={!!term}>
          <summary>
            <code>{t.name}</code>
            <span className="muted">{t.row_count != null ? `${t.row_count.toLocaleString()} rows` : ""}</span>
          </summary>
          {t.description && <p className="muted">{t.description}</p>}
          <table>
            <tbody>
              {t.columns.map((c) => {
                const fk = schema.foreign_keys.find((f) => f.from === `${t.name}.${c.name}`);
                return (
                  <tr key={c.name}>
                    <td><code>{c.name}</code>{c.primary_key && <span className="badge">PK</span>}</td>
                    <td className="muted">{c.type.toLowerCase()}</td>
                    <td className="muted">{fk ? `→ ${fk.to}` : c.description}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </details>
      ))}
    </div>
  );
}
