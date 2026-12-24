export type ChatEvent = { t: string; [k: string]: any };

export interface ChatRequest {
  sid: string;
  text: string;
  files?: unknown[];
  project?: string | null;
  folder?: string | null;
  mode?: string | null;
  settings?: Record<string, unknown> | null;
  temporary?: boolean;
  retry?: boolean;
}

export interface ModelGroup {
  backend: string;
  label: string;
  models: string[];
}

export interface ModelList {
  groups: ModelGroup[];
  backend: string;
  current: string;
  alias: string | null;
  custom: { id: string; alias: string; name?: string; backend: string; model: string }[];
}

export function modelLabelFromList(list: ModelList, modelId?: string): string | null {
  const targetModel = modelId ?? list.current;
  const alias = typeof list.alias === "string" ? list.alias : null;
  if (alias && targetModel?.startsWith("alias:")) {
    const found = (list.custom ?? []).find((x) => x.alias === alias || x.id === alias || `alias:${x.id}` === targetModel);
    if (found) return found.name || `${found.backend}/${found.model}`;
  }
  if (!targetModel) return null;
  if (targetModel.includes("/")) return targetModel;
  const backend = typeof list.backend === "string" ? list.backend : "";
  return backend ? `${backend}/${targetModel}` : targetModel;
}

export interface SessionRow {
  id: string;
  title: string;
  updated: number;
  running?: boolean;
  pinned?: boolean;
  archived?: boolean;
}

export const BASE = process.env.OC_URL ?? "http://127.0.0.1:8800";

async function getJson<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`);
  if (!res.ok) throw new Error(`${path} failed: HTTP ${res.status}`);
  return (await res.json()) as T;
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${path} failed: HTTP ${res.status}`);
  return (await res.json()) as T;
}

export async function* streamChat(
  req: ChatRequest,
  signal?: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const res = await fetch(`${BASE}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
    signal,
  });

  if (res.status === 202) {
    yield { t: "queued", ...(await res.json()) };
    return;
  }
  if (!res.ok || !res.body) {
    throw new Error(`chat failed: HTTP ${res.status}`);
  }

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += value;

    let nl: number;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (line) yield JSON.parse(line) as ChatEvent;
    }
  }
  if (buf.trim()) yield JSON.parse(buf) as ChatEvent;
}

export interface BusItem {
  id: number | null;
  ev: ChatEvent;
}

// long-lived subscription to /api/events/<sid> (sse). the server opens with a
// `snapshot` (transcript + running + queue) or a `hello`, then streams every
// event for the chat — from this device or any other one — each tagged with a
// sequence id, so a dropped connection can pick up where it left off.
// since < 0 asks for a fresh snapshot; since >= 0 resumes after that id.
export async function* streamBus(
  sid: string,
  since: number,
  signal?: AbortSignal,
): AsyncGenerator<BusItem> {
  const res = await fetch(`${BASE}/api/events/${encodeURIComponent(sid)}?since=${since}`, {
    headers: { Accept: "text/event-stream" },
    signal,
  });
  if (!res.ok || !res.body) throw new Error(`events failed: HTTP ${res.status}`);

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += value;

    let cut: number;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      let id: number | null = null;
      let data = "";
      for (const line of frame.split("\n")) {
        if (line.startsWith(":")) continue; // ping
        if (line.startsWith("id:")) {
          const n = Number(line.slice(3).trim());
          id = Number.isFinite(n) ? n : null;
        } else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (!data) continue;
      try { yield { id, ev: JSON.parse(data) as ChatEvent }; } catch {}
    }
  }
}

export const listModels = () => getJson<ModelList>("/api/models");

export const listSessions = () => getJson<SessionRow[]>("/api/sessions");

export const loadSession = (sid: string) =>
  getJson<{ id?: string; title?: string; msgs: any[]; running?: boolean; plan?: unknown; settings?: Record<string, unknown> }>(`/api/session/${encodeURIComponent(sid)}`);

export const newSid = () => crypto.randomUUID();

// ---- effort / thinking_level — mirrors the web UI (index.html) ----
export interface ServerConfig {
  thinking_level?: number | null;
  auto?: boolean;
  agent_mode?: string;
  output_style?: string;
  [k: string]: unknown;
}

export const getConfig = () => getJson<ServerConfig>("/api/config");
export const getContext = (sid: string) =>
  getJson<{ tokens?: number; window?: number }>(`/api/context/${encodeURIComponent(sid)}`);

export const postConfig = (patch: Record<string, unknown>) =>
  postJson<unknown>("/api/config", patch);

export const postChatSettings = (sid: string, settings: Record<string, unknown>) =>
  postJson<unknown>("/api/chat-settings", { sid, settings });

// ---- rewind: workspace checkpoints, one saved before each turn ----
export interface RewindRow {
  i: number;
  t: number;
  label: string;
  turns: number;
  files: number;
  changed: string[];
  nchanged: number;
  added: string[];
  nadded: number;
}
export const listRewind = (sid: string) =>
  getJson<{ checkpoints: RewindRow[] }>(`/api/rewind?sid=${encodeURIComponent(sid)}`);
export const postRewind = (body: { sid: string; action: "restore" | "clear"; i?: number }) =>
  postJson<{ error?: string; restored?: string[]; removed?: string[]; checkpoints?: RewindRow[] }>("/api/rewind", body);

// ---- custom slach commands from <data>/commands/*.md ----
export interface CustomCommand { name: string; description: string; body: string }
export const listCommands = () => getJson<CustomCommand[]>("/api/commands");

// ---- message queue: a message sent while a reply is going waits its turn ----
export interface QueueRow {
  id: string;
  text: string;
  files?: number;
  inject?: boolean;
}

export const postQueue = (sid: string, text: string) =>
  postJson<{ id?: string; position?: number; queue: QueueRow[] }>("/api/queue", { sid, text });

// ctrl+enter: the model reads this one at its next step, inside the running reply
export const injectQueue = (sid: string, id: string) =>
  postJson<{ ok?: boolean; id?: string; queue: QueueRow[] }>("/api/queue/inject", { sid, id });

export const getQueue = async (sid: string): Promise<QueueRow[]> => {
  const path = `/api/queue/${encodeURIComponent(sid)}`;
  const res = await fetch(`${BASE}${path}`);
  if (!res.ok) throw new Error(`${path} failed: HTTP ${res.status}`);
  return ((await res.json()) as { queue?: QueueRow[] }).queue ?? [];
};

export const clearQueue = async (sid: string): Promise<void> => {
  const path = `/api/queue/${encodeURIComponent(sid)}`;
  const res = await fetch(`${BASE}${path}`, { method: "DELETE" });
  if (!res.ok) throw new Error(`${path} failed: HTTP ${res.status}`);
};

// ---- stop: tell the server to end the reply, then wait until it has ----
export const postStop = (sid: string) =>
  postJson<{ stopping: boolean }>("/api/stop", { sid });

// ---- touchpoint: /tpt on|off|status. the server decides and holds the grant ----
export const postTouchpoint = (sid: string, arg: string) =>
  postJson<{ text: string }>("/api/touchpoint", { sid, arg });

export async function waitForStop(sid: string, timeoutMs = 15000): Promise<boolean> {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try {
      const s = await loadSession(sid);
      if (!s.running) return true;
    } catch {}
    await new Promise((r) => setTimeout(r, 250));
  }
  return false;
}

export interface AttMeta {
  id: string; name: string; mime: string; ext: string; kind: "image" | "pdf"; size: number;
}

export async function uploadAttachment(sid: string, name: string, mime: string, bytes: Buffer): Promise<AttMeta> {
  const res = await fetch(`${BASE}/api/attach`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sid, name, mime, data: `data:${mime};base64,${bytes.toString("base64")}` }),
  });
  const body = (await res.json().catch(() => ({}))) as AttMeta & { error?: string };
  if (!res.ok || body.error) throw new Error(body.error || `upload failed: HTTP ${res.status}`);
  return body;
}
