import { readdirSync, type Dirent } from "node:fs";
import { resolve } from "node:path";
import { homedir } from "node:os";
import type { Suggestion } from "./composer.ts";

// every command here is handled in index.ts, and every handled command is here
// (aliases like /quit, /cancel and /auto work but aren't listed, so the menu stays short)
export const SLASH: Suggestion[] = [
  // chats
  { label: "new", value: "/new", description: "fresh chat, fresh start!" },
  { label: "incognito", value: "/incognito", description: "a secret chat, not saved anywhere, shh" },
  { label: "sessions", value: "/sessions", description: "dig up an old chat" },
  { label: "history", value: "/history", description: "pick an old prompt, tweak it, send it again" },
  { label: "find", value: "/find", description: "hunt for <text> in this chat" },
  // running a reply
  { label: "again", value: "/again", description: "say the last thing again" },
  { label: "stop", value: "/stop", description: "hit the brakes on this reply" },
  { label: "queue", value: "/queue", description: "see or clear what's waiting its turn" },
  { label: "aside", value: "/aside", description: "quick side question, won't clutter this chat" },
  { label: "shell", value: "/shell", description: "run a shell command here, show me the output" },
  { label: "image", value: "/image", description: "attach a picture: /image <path>, /image drop <n>, /image clear" },
  // model and thinking
  { label: "model", value: "/model", description: "pick who answers next" },
  { label: "agent", value: "/agent", description: "start a chat with an agent: /agent <name>, /agent add <name>, /agent default <name>" },
  { label: "tuning", value: "/tuning", description: "how hard i think, and how fast i go" },
  { label: "settings", value: "/settings", description: "the on/off bits: what shows, and how" },
  { label: "depth", value: "/depth", description: "tool detail for this chat: hide, show or expand" },
  { label: "thinking", value: "/thinking", description: "show or hide my brain noises" },
  { label: "progress", value: "/progress", description: "the plan, or: next, finish, edit, clear" },
  { label: "approvals", value: "/approvals", description: "ask before each tool runs, or just let it rip" },
  // view
  { label: "output", value: "/output", description: "expand or squish tool output" },
  { label: "scroll", value: "/scroll", description: "switch between the terminal's scrolling and the app's own viewport" },
  { label: "copy", value: "/copy", description: "grab the last code block" },
  { label: "copy-reply", value: "/copy-reply", description: "grab my last reply" },
  { label: "context", value: "/context", description: "what's stuffed in my context window" },
  { label: "stats", value: "/stats", description: "tokens and prompts per day, look at us go" },
  // usage
  { label: "insights", value: "/insights", description: "usage limits: 5-hour window, the week, this chat" },
  { label: "level", value: "/level", description: "how much insight to show: glance, steady, deep, full, off" },
  { label: "reset-insights", value: "/reset-insights", description: "wipe insights for 5h, week, session, or all" },
  // app
  { label: "help", value: "/help", description: "what i can do, the full list" },
  { label: "exit", value: "/exit", description: "bye for now, vimpel out" },
  { label: "quit", value: "/quit", description: "bye for now, vimpel out" },
];

export function slashSuggest(token: string, start: number): Suggestion[] {
  if (start !== 0 || !token.startsWith("/")) return [];
  const q = token.slice(1).toLowerCase();
  return SLASH.filter((s) => s.label.startsWith(q));
}

const SKIP = new Set([".git", "node_modules", ".DS_Store"]);
const MAX_FILES = 200;
// the directory listing is cached: the composer asks for suggestions on every frame,
// and a readdir on the UI thread for every keystroke made typing stutter
const dirCache = new Map<string, { at: number; entries: Dirent[] }>();
const DIR_CACHE_MS = 2000;

export function fileSuggest(token: string): Suggestion[] {
  const rest = token.slice(1);
  const slash = rest.lastIndexOf("/");
  const dirPart = slash >= 0 ? rest.slice(0, slash + 1) : "";
  const base = (slash >= 0 ? rest.slice(slash + 1) : rest).toLowerCase();

  let entries: Dirent[];
  const cached = dirCache.get(dirPart);
  if (cached && Date.now() - cached.at < DIR_CACHE_MS) {
    entries = cached.entries;
  } else {
    try {
      entries = readdirSync(resolve(process.cwd(), dirPart), { withFileTypes: true });
    } catch {
      return [];
    }
    if (dirCache.size > 50) dirCache.clear();
    dirCache.set(dirPart, { at: Date.now(), entries });
  }

  const out: Suggestion[] = [];
  for (const e of entries) {
    const name = e.name;
    const lower = name.toLowerCase();
    if (!lower.startsWith(base)) continue;
    if (name.startsWith(".") && !base.startsWith(".")) continue;
    if (SKIP.has(name) && !(base && lower.startsWith(base))) continue;
    const isDir = e.isDirectory();
    // insert the path as ~/… (or absolute outside home), with no "@": the @ only starts the search
    const abs = resolve(process.cwd(), dirPart, name);
    const home = homedir();
    const shown = abs === home || abs.startsWith(home + "/") ? "~" + abs.slice(home.length) : abs;
    out.push({
      label: isDir ? name + "/" : name,
      value: shown + (isDir ? "/" : " "),
      description: isDir ? "folder" : "file",
    });
  }

  out.sort((a, b) => {
    if (a.description !== b.description) return a.description === "folder" ? -1 : 1;
    return a.label.localeCompare(b.label);
  });
  return out.slice(0, MAX_FILES);
}

export function suggestFor(token: string, start: number): Suggestion[] {
  if (token.startsWith("@")) return fileSuggest(token);
  return slashSuggest(token, start);
}

