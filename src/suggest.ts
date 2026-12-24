import { readdirSync, statSync, type Dirent } from "node:fs";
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
  { label: "behave", value: "/behave", description: "how it acts (asks first · auto · accept-edits · plan) and replies" },
  { label: "tpt", value: "/tpt", description: "tell me what to do on your desktop: /tpt <task> (locks to the vision model) · /tpt off ends it" },
  // view
  { label: "output", value: "/output", description: "expand or collapse tool cards in this chat" },
  { label: "rewind", value: "/rewind", description: "put the workspace back to how it was before a turn" },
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
  return [...SLASH, ...CUSTOM_SLASH].filter((s) => s.label.startsWith(q));
}

// commands added from <data>/commands/*.md; index.ts fills this once the server answers /api/commands
export let CUSTOM_SLASH: Suggestion[] = [];
export function setCustomCommands(list: { name: string; description: string }[]): void {
  CUSTOM_SLASH = list.map((c) => ({
    label: c.name,
    value: "/" + c.name + " ",
    description: c.description || "custom command",
  }));
}

const SKIP = new Set([".git", "node_modules", ".DS_Store"]);
const MAX_FILES = 200;
// the directory listing is cached: the composer asks for suggestions on every frame,
// and a readdir on the UI thread for every keystroke made typing stutter
const dirCache = new Map<string, { at: number; entries: { name: string; isDir: boolean }[] }>();
const DIR_CACHE_MS = 2000;

function listDir(abs: string): { name: string; isDir: boolean }[] {
  const hit = dirCache.get(abs);
  if (hit && Date.now() - hit.at < DIR_CACHE_MS) return hit.entries;
  let entries: Dirent[];
  try {
    entries = readdirSync(abs, { withFileTypes: true });
  } catch {
    return [];
  }
  const out = entries.map((e) => {
    let isDir = e.isDirectory();
    // a symlink to a folder should complete like a folder
    if (!isDir && e.isSymbolicLink()) {
      try { isDir = statSync(resolve(abs, e.name)).isDirectory(); } catch { isDir = false; }
    }
    return { name: e.name, isDir };
  });
  if (dirCache.size > 50) dirCache.clear();
  dirCache.set(abs, { at: Date.now(), entries: out });
  return out;
}

export function fileSuggest(token: string): Suggestion[] {
  const rest = token.slice(1);
  const slash = rest.lastIndexOf("/");
  const dirPart = slash >= 0 ? rest.slice(0, slash + 1) : "";
  const base = (slash >= 0 ? rest.slice(slash + 1) : rest).toLowerCase();
  // the server expands @~/… and @/abs; keep the listing on the same folder
  const from = dirPart.startsWith("~/")
    ? resolve(homedir(), dirPart.slice(2))
    : dirPart.startsWith("/") ? resolve(dirPart) : resolve(process.cwd(), dirPart || ".");

  const entries = listDir(from);
  if (!entries.length) return [];

  const home = homedir();
  const out: { s: Suggestion; rank: number; dir: boolean }[] = [];
  for (const e of entries) {
    const { name, isDir } = e;
    const lower = name.toLowerCase();
    // prefix matches first, then anything containing the typed text
    const rank = lower.startsWith(base) ? 0 : base && lower.includes(base) ? 1 : -1;
    if (rank < 0) continue;
    if (name.startsWith(".") && !base.startsWith(".")) continue;
    if (SKIP.has(name) && !lower.startsWith(base)) continue;
    // insert the path as @~/… (or @/abs outside home): the server expands @path into the file's text
    const abs = resolve(from, name);
    const shown = abs === home || abs.startsWith(home + "/") ? "~" + abs.slice(home.length) : abs;
    out.push({
      rank,
      dir: isDir,
      s: {
        label: isDir ? name + "/" : name,
        value: "@" + shown + (isDir ? "/" : " "),
        description: isDir ? "folder" : "file",
      },
    });
  }

  out.sort((a, b) => {
    if (a.rank !== b.rank) return a.rank - b.rank;
    if (a.dir !== b.dir) return a.dir ? -1 : 1;
    return a.s.label.localeCompare(b.s.label, undefined, { sensitivity: "base" });
  });
  return out.slice(0, MAX_FILES).map((x) => x.s);
}

export function suggestFor(token: string, start: number): Suggestion[] {
  if (token.startsWith("@")) return fileSuggest(token);
  return slashSuggest(token, start);
}

