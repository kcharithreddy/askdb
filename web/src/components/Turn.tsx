import { useState } from "react";
import { api, type DoneEvent, type ResultEvent, type StepEvent } from "../api";
import ChartView from "./ChartView";
import ResultTable from "./ResultTable";
import Steps from "./Steps";

export type TurnData = {
  key: string;
  question: string;
  steps: StepEvent[];
  result?: ResultEvent;
  gaveUp?: { message: string; last_sql: string | null };
  error?: string;
  done?: DoneEvent;
  runId?: string | null;
  running: boolean;
};

function Feedback({ runId, isAdmin }: { runId: string; isAdmin: boolean }) {
  const [rating, setRating] = useState<1 | -1 | null>(null);
  const [note, setNote] = useState("");
  const [sent, setSent] = useState(false);
  const [promoted, setPromoted] = useState(false);
  const send = async (r: 1 | -1, n = "") => {
    setRating(r);
    await api.feedback(runId, r, n).catch(() => undefined);
    if (r === 1 || n) setSent(true);
  };
  return (
    <div className="feedback">
      <span>Was this right?</span>
      <button className={`ghost ${rating === 1 ? "active" : ""}`} onClick={() => send(1)} aria-label="Yes, correct">👍</button>
      <button className={`ghost ${rating === -1 ? "active" : ""}`} onClick={() => send(-1)} aria-label="No, wrong">👎</button>
      {rating === -1 && !sent && (
        <form className="note" onSubmit={(e) => { e.preventDefault(); send(-1, note); }}>
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="What was wrong? (optional)" />
          <button type="submit" className="ghost">Send</button>
        </form>
      )}
      {sent && <span className="muted">Thanks!</span>}
      {isAdmin && rating === 1 && !promoted && (
        <button className="ghost" onClick={async () => { await api.promote(runId); setPromoted(true); }}>
          Add to examples
        </button>
      )}
      {promoted && <span className="muted">Added to the few-shot library</span>}
    </div>
  );
}

function SqlBlock({ sql, explanation }: { sql: string; explanation?: string | null }) {
  const [copied, setCopied] = useState(false);
  return (
    <details className="sql-block">
      <summary>SQL</summary>
      {explanation && <p className="muted">{explanation}</p>}
      <div className="sql-wrap">
        <pre className="sql">{sql}</pre>
        <button className="ghost copy" onClick={() => { navigator.clipboard.writeText(sql); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
    </details>
  );
}

export default function Turn({ t, isAdmin, onTrace }: { t: TurnData; isAdmin: boolean; onTrace: (id: string) => void }) {
  const r = t.result;
  const runId = t.done?.run_id ?? t.runId ?? null;
  return (
    <article className="turn">
      <div className="question">{t.question}</div>
      <div className="answer">
        {t.steps.length > 0 && <Steps steps={t.steps} running={t.running} />}
        {t.running && t.steps.length === 0 && <div className="muted"><span className="spinner" /> Starting…</div>}
        {r && (
          <>
            {r.summary && <p className="summary">{r.summary}</p>}
            {r.warnings?.length > 0 && (
              <div className="callout warn" role="note"><strong>⚠ Check this answer:</strong> {r.warnings.join(" ")}</div>
            )}
            {r.chart && r.row_count > 0 && <ChartView chart={r.chart} columns={r.columns} rows={r.rows} />}
            {r.row_count > 0 && (r.chart?.type !== "stat" || r.columns.length > 1) && (
              <ResultTable columns={r.columns} rows={r.rows} truncated={r.truncated} />
            )}
            {r.sql && <SqlBlock sql={r.sql} explanation={r.explanation} />}
          </>
        )}
        {t.gaveUp && (
          <div className="callout bad" role="alert">
            <strong>Couldn't answer reliably.</strong> {t.gaveUp.message.replace(/^I couldn't answer this reliably: /, "")}
            {t.gaveUp.last_sql && <pre className="sql small">{t.gaveUp.last_sql}</pre>}
          </div>
        )}
        {t.error && <div className="callout bad" role="alert">{t.error}</div>}
        {!t.running && runId && (
          <div className="meta">
            {t.done && (
              <span className="muted">
                {(t.done.latency_ms / 1000).toFixed(1)} s · {t.done.tokens.toLocaleString()} tokens · ${t.done.cost_usd.toFixed(4)}
                {t.done.repairs > 0 && ` · ${t.done.repairs} repair${t.done.repairs > 1 ? "s" : ""}`}
              </span>
            )}
            <button className="link" onClick={() => onTrace(runId)}>View trace</button>
            {r && <Feedback runId={runId} isAdmin={isAdmin} />}
          </div>
        )}
      </div>
    </article>
  );
}
