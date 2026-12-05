import { useState } from "react";
import type { StepEvent } from "../api";

const LABEL: Record<string, string> = {
  rewrite: "Understood the question",
  retrieve: "Found relevant tables",
  link: "Linked joins, values & dates",
  generate: "Wrote SQL",
  validate: "Safety check",
  execute: "Ran the query",
  check: "Checked the result",
  repair: "Fixing a problem",
};

const list = (v: unknown) => (Array.isArray(v) ? (v as string[]) : []);

function Detail({ s }: { s: StepEvent }) {
  switch (s.step) {
    case "rewrite":
      return s.changed ? <div>Read as: <em>{String(s.standalone_question)}</em></div> : null;
    case "retrieve":
      return <div className="chips">{list(s.tables).map((t) => <code key={t} className="chip">{t}</code>)}</div>;
    case "link":
      return (
        <div className="kv">
          {list(s.bridges).length > 0 && <div>Bridge tables: {list(s.bridges).map((t) => <code key={t} className="chip">{t}</code>)}</div>}
          {list(s.joins).length > 0 && <div>Joins: {list(s.joins).map((j) => <code key={j} className="chip">{j}</code>)}</div>}
          {list(s.values).length > 0 && <div>Values: {list(s.values).map((v) => <code key={v} className="chip">{v}</code>)}</div>}
          {list(s.dates).length > 0 && <div>Dates: {list(s.dates).map((d) => <code key={d} className="chip">{d}</code>)}</div>}
          {Number(s.examples) > 0 && <div>{String(s.examples)} similar verified examples</div>}
        </div>
      );
    case "generate":
      if (Array.isArray(s.candidates)) return <div>{s.candidates.length} candidates, {String(s.votes)} agreed</div>;
      return s.sql ? <pre className="sql small">{String(s.sql)}</pre> : null;
    case "validate":
      return s.ok ? (
        <div>Read-only SELECT ✓ · tables and columns exist ✓{s.limit_applied ? " · row limit added" : ""}</div>
      ) : (
        <div className="bad">{(s.issues as { message: string }[]).map((i) => i.message).join(" ")}</div>
      );
    case "execute":
      return s.ok ? (
        <div>{String(s.row_count)} rows in {String(s.duration_ms)} ms</div>
      ) : (
        <div className="bad">{(s.error as { message: string }).message}</div>
      );
    case "check":
      return s.ok ? <div>Looks right</div> : <div className="warn">{list(s.notes).join(" ")}</div>;
    case "repair":
      return (
        <div>
          <div className="bad">Attempt {String(s.attempt)}: {String(s.error)}</div>
          {s.sql ? <pre className="sql small">{String(s.sql)}</pre> : null}
        </div>
      );
    default:
      return null;
  }
}

function status(s: StepEvent): "ok" | "bad" | "warn" {
  if (s.step === "repair") return "warn";
  if (s.ok === false) return s.step === "check" ? "warn" : "bad";
  return "ok";
}

export default function Steps({ steps, running }: { steps: StepEvent[]; running: boolean }) {
  const [open, setOpen] = useState(false);
  const repairs = steps.filter((s) => s.step === "repair").length;
  const showAll = open || running;
  return (
    <div className="steps">
      <button className="steps-toggle" onClick={() => setOpen(!open)} aria-expanded={showAll}>
        {running ? <span className="spinner" aria-hidden /> : <span aria-hidden>{showAll ? "▾" : "▸"}</span>}
        {running ? (LABEL[steps.at(-1)?.step ?? ""] ?? "Thinking") + "…" : `Agent steps (${steps.length}${repairs ? `, ${repairs} repair${repairs > 1 ? "s" : ""}` : ""})`}
      </button>
      {showAll && (
        <ol className="step-list">
          {steps.map((s, i) => (
            <li key={i} className={`step ${status(s)}`}>
              <div className="step-title">{LABEL[s.step] ?? s.step}</div>
              <Detail s={s} />
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
