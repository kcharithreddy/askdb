// API client: JSON calls + Server-Sent Events for /ask (POST, so EventSource can't be used).

const BASE = "/api";
const TOKEN_KEY = "askdb.token";

export type User = { id: number; email: string; role: string };
export type Database = { id: string; name: string; dialect: string; indexed_at: string | null };
export type Chart =
  | { type: "stat"; value: number | string; label: string }
  | { type: "line"; x: string; y: string[]; series: string | null }
  | { type: "bar"; x: string; y: string[] };

export type StepEvent = { step: string; [k: string]: unknown };
export type ResultEvent = {
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  sql: string;
  chart: Chart | null;
  summary: string | null;
  explanation: string | null;
  warnings: string[];
};
export type DoneEvent = {
  run_id: string;
  conversation_id: string;
  status: string;
  latency_ms: number;
  cost_usd: number;
  tokens: number;
  repairs: number;
};

export type SchemaInfo = {
  id: string;
  dialect: string;
  tables: { name: string; description: string; row_count: number | null;
            columns: { name: string; type: string; primary_key: boolean; description: string }[] }[];
  foreign_keys: { from: string; to: string; inferred: boolean }[];
  glossary: Record<string, string>;
};

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export const auth = {
  get token() {
    return localStorage.getItem(TOKEN_KEY);
  },
  set(token: string | null) {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  },
};

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
  const res = await fetch(BASE + path, { ...init, headers: { ...headers, ...(init.headers as object) } });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      msg = (await res.json()).detail ?? msg;
    } catch {
      /* not JSON */
    }
    if (res.status === 401) auth.set(null);
    throw new ApiError(res.status, typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return res.json() as Promise<T>;
}

export const api = {
  login: (email: string, password: string) =>
    call<{ access_token: string; user: User }>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  me: () => call<User>("/auth/me"),
  databases: () => call<Database[]>("/databases"),
  schema: (id: string) => call<SchemaInfo>(`/databases/${id}/schema`),
  conversations: () => call<{ id: string; title: string; database_id: string; created_at: string }[]>("/conversations"),
  conversation: (id: string) => call<ConversationDetail>(`/conversations/${id}`),
  run: (id: string) => call<RunDetail>(`/runs/${id}`),
  feedback: (runId: string, rating: 1 | -1, note = "") =>
    call(`/runs/${runId}/feedback`, { method: "POST", body: JSON.stringify({ rating, note }) }),
  promote: (runId: string) => call(`/runs/${runId}/promote`, { method: "POST" }),
};

export type ConversationDetail = {
  id: string;
  title: string;
  database_id: string;
  messages: {
    id: number;
    role: "user" | "assistant";
    content: string;
    run_id: string | null;
    run?: {
      status: string;
      final_sql: string | null;
      summary: string | null;
      failure: string | null;
      chart: Chart | null;
      warnings: string[];
      result: { columns: string[]; rows: unknown[][]; row_count: number; truncated: boolean } | null;
    };
  }[];
};

export type RunDetail = {
  id: string;
  question: string;
  standalone_question: string;
  status: string;
  failure: string | null;
  final_sql: string | null;
  attempts: number;
  repairs: number;
  tokens: number;
  cost_usd: number;
  latency_ms: number;
  model: string;
  steps: { step: string; input: unknown; output: unknown; duration_ms: number }[];
  record: Record<string, unknown>;
};

export type AskHandlers = {
  onStart?: (d: { conversation_id: string }) => void;
  onStep: (d: StepEvent) => void;
  onResult: (d: ResultEvent) => void;
  onGaveUp: (d: { message: string; attempts: number; last_sql: string | null }) => void;
  onDone: (d: DoneEvent) => void;
  onError: (message: string) => void;
};

export async function ask(
  body: { question: string; database_id: string; conversation_id?: string | null },
  h: AskHandlers,
  signal?: AbortSignal,
) {
  let res: Response;
  try {
    res = await fetch(`${BASE}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${auth.token}` },
      body: JSON.stringify(body),
      signal,
    });
  } catch (e) {
    h.onError(`Network error: ${(e as Error).message}`);
    return;
  }
  if (!res.ok || !res.body) {
    let msg = res.statusText;
    try {
      msg = (await res.json()).detail ?? msg;
    } catch {
      /* ignore */
    }
    h.onError(res.status === 429 ? "Too many questions in a minute. Wait a moment and try again." : String(msg));
    return;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let i: number;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      const d = data ? JSON.parse(data) : {};
      if (event === "start") h.onStart?.(d);
      else if (event === "step") h.onStep(d);
      else if (event === "result") h.onResult(d);
      else if (event === "gave_up") h.onGaveUp(d);
      else if (event === "done") h.onDone(d);
      else if (event === "error") h.onError(d.message ?? "error");
    }
  }
}
