import { useCallback, useEffect, useRef, useState } from "react";
import { api, ask, auth, type ConversationDetail, type Database, type User } from "./api";
import { Drawer, SchemaView, TraceView } from "./components/Panels";
import Turn, { type TurnData } from "./components/Turn";

const EXAMPLES = [
  "Which 5 products had the most returns last month?",
  "How many orders were placed in each month of 2026?",
  "What is the average rating of each product category?",
  "Which customer country has the highest number of returns?",
];

function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [email, setEmail] = useState("admin@askdb.local");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <main className="login">
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setErr(null);
          try {
            const r = await api.login(email, password);
            auth.set(r.access_token);
            onLogin(r.user);
          } catch (e) {
            setErr((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <div className="brand big"><img src="/favicon.svg" alt="" /> AskDB</div>
        <p className="muted">Ask questions about your data in plain English.</p>
        <label>Email<input value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" /></label>
        <label>Password<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" autoFocus /></label>
        {err && <div className="callout bad">{err}</div>}
        <button className="primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
      </form>
    </main>
  );
}

function turnsFromConversation(c: ConversationDetail): TurnData[] {
  const turns: TurnData[] = [];
  for (const m of c.messages) {
    if (m.role === "user") {
      turns.push({ key: `m${m.id}`, question: m.content, steps: [], running: false });
    } else if (turns.length) {
      const t = turns[turns.length - 1];
      t.runId = m.run_id;
      const r = m.run;
      if (r?.status === "ok" && r.result) {
        t.result = { ...r.result, sql: r.final_sql ?? "", chart: r.chart, summary: r.summary, explanation: null,
                     warnings: r.warnings ?? [] };
      } else if (r) {
        t.gaveUp = { message: r.failure ?? m.content, last_sql: r.final_sql };
      }
    }
  }
  return turns;
}

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [checked, setChecked] = useState(false);
  const [dbs, setDbs] = useState<Database[]>([]);
  const [dbId, setDbId] = useState<string>("");
  const [convs, setConvs] = useState<{ id: string; title: string; database_id: string }[]>([]);
  const [convId, setConvId] = useState<string | null>(null);
  const [turns, setTurns] = useState<TurnData[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [drawer, setDrawer] = useState<{ kind: "trace"; id: string } | { kind: "schema" } | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!auth.token) {
      setChecked(true);
      return;
    }
    api.me().then(setUser).catch(() => auth.set(null)).finally(() => setChecked(true));
  }, []);

  const refreshConvs = useCallback(() => api.conversations().then(setConvs).catch(() => undefined), []);

  useEffect(() => {
    if (!user) return;
    api.databases().then((d) => {
      setDbs(d);
      setDbId((cur) => cur || d[0]?.id || "");
    });
    refreshConvs();
  }, [user, refreshConvs]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  const update = (key: string, f: (t: TurnData) => TurnData) =>
    setTurns((ts) => ts.map((t) => (t.key === key ? f(t) : t)));

  const submit = async (question: string) => {
    const q = question.trim();
    if (!q || busy || !dbId) return;
    setInput("");
    setBusy(true);
    const key = crypto.randomUUID();
    setTurns((ts) => [...ts, { key, question: q, steps: [], running: true }]);
    abortRef.current = new AbortController();
    await ask(
      { question: q, database_id: dbId, conversation_id: convId },
      {
        onStart: (d) => setConvId(d.conversation_id),
        onStep: (s) => update(key, (t) => ({ ...t, steps: [...t.steps, s] })),
        onResult: (r) => update(key, (t) => ({ ...t, result: r })),
        onGaveUp: (g) => update(key, (t) => ({ ...t, gaveUp: g })),
        onDone: (d) => update(key, (t) => ({ ...t, done: d, running: false })),
        onError: (m) => update(key, (t) => ({ ...t, error: m, running: false })),
      },
      abortRef.current.signal,
    );
    update(key, (t) => ({ ...t, running: false }));
    setBusy(false);
    refreshConvs();
  };

  const openConversation = async (id: string) => {
    const c = await api.conversation(id);
    setDbId(c.database_id);
    setConvId(c.id);
    setTurns(turnsFromConversation(c));
  };

  const newChat = () => {
    abortRef.current?.abort();
    setConvId(null);
    setTurns([]);
  };

  if (!checked) return null;
  if (!user) return <Login onLogin={setUser} />;

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand"><img src="/favicon.svg" alt="" /> AskDB</div>
        <label className="field">
          Database
          <select value={dbId} onChange={(e) => { setDbId(e.target.value); newChat(); }}>
            {dbs.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select>
        </label>
        <button className="secondary" onClick={() => setDrawer({ kind: "schema" })} disabled={!dbId}>Browse schema</button>
        <button className="primary" onClick={newChat}>New chat</button>
        <nav className="history" aria-label="Conversations">
          <div className="section-label">Recent</div>
          {convs.length === 0 && <div className="muted small">No conversations yet</div>}
          {convs.map((c) => (
            <button key={c.id} className={`conv ${c.id === convId ? "active" : ""}`} onClick={() => openConversation(c.id)}>
              {c.title}
            </button>
          ))}
        </nav>
        <div className="me">
          <span className="muted small">{user.email}</span>
          <button className="link" onClick={() => { auth.set(null); setUser(null); }}>Sign out</button>
        </div>
      </aside>

      <main className="chat">
        <div className="turns">
          {turns.length === 0 && (
            <div className="empty">
              <h1>Ask a question about your data</h1>
              <p className="muted">
                AskDB finds the right tables, writes read-only SQL, checks it, runs it and shows every step.
              </p>
              <div className="examples">
                {EXAMPLES.map((e) => <button key={e} className="example" onClick={() => submit(e)}>{e}</button>)}
              </div>
            </div>
          )}
          {turns.map((t) => (
            <Turn key={t.key} t={t} isAdmin={user.role === "admin"} onTrace={(id) => setDrawer({ kind: "trace", id })} />
          ))}
          <div ref={endRef} />
        </div>
        <form className="composer" onSubmit={(e) => { e.preventDefault(); submit(input); }}>
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(input); } }}
            placeholder={convId ? "Ask a follow-up, e.g. “and only for 2025?”" : "e.g. Which 5 products had the most returns last month?"}
            rows={1}
            aria-label="Question"
          />
          <button className="primary" disabled={busy || !input.trim()}>{busy ? "Working…" : "Ask"}</button>
        </form>
      </main>

      {drawer?.kind === "trace" && (
        <Drawer title="Run trace" onClose={() => setDrawer(null)}><TraceView runId={drawer.id} /></Drawer>
      )}
      {drawer?.kind === "schema" && (
        <Drawer title="Schema" onClose={() => setDrawer(null)}><SchemaView dbId={dbId} /></Drawer>
      )}
    </div>
  );
}
