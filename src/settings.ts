// /settings: grouped rows with a search box. display rows are saved in settings.json;
// behaviour and permission rows are saved on the server (/api/config). changes take effect at once.
// every shape comes from layout.ts, so the panel sits on the same rail as the rest of the TUI.
import { truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";
import type { Overlay } from "./composer.ts";
import { CFG, COLOR_SCHEMES, setSetting } from "./theme.ts";
import { bold, cyan, dim } from "./style.ts";
import { RAIL, railRow } from "./layout.ts";

export type ServerCfg = Record<string, any>;

interface Row {
  key: string;
  label: string;
  desc: string;
  group: string;
  kind: "bool" | "choice";
  options?: string[];
  read: () => unknown;
  write: (v: unknown) => void;
}

export const GROUPS = ["Model & reasoning", "Permissions & safety", "Appearance", "Status line", "Behaviour"];

// the items on the bar under the composer, in the order the menu lists them
const STATUS_ITEMS: [string, string][] = [
  ["model", "Model"], ["mode", "Agent mode"], ["agent", "Agent name"], ["thinking", "Thinking"],
  ["bolt", "Speed (bolt)"], ["clock", "Clock"], ["done", "Last reply result"], ["incognito", "Incognito (no images)"],
];

// rows for the panel. `server` is the last /api/config reply (null until it arrives); `patch` sends a change to it
export function settingsRows(server: ServerCfg | null, patch: (p: Record<string, unknown>) => void): Row[] {
  const tui = (key: string, label: string, desc: string, group: string, options?: string[]): Row => ({
    key, label, desc, group, kind: options ? "choice" : "bool",
    ...(options ? { options } : {}),
    read: () => (CFG as any)[key],
    write: (v) => setSetting(key, v),
  });
  const srv = (key: string, label: string, desc: string, group: string,
               field: string, options?: string[]): Row => ({
    key, label, desc, group, kind: options ? "choice" : "bool",
    ...(options ? { options } : {}),
    read: () => (server ? server[field] : undefined),
    write: (v) => patch({ [field]: v }),
  });
  const levels = ["off", "low", "medium", "high", "max"];
  return [
    // model & reasoning
    { key: "thinkingLevel", label: "Thinking level", group: "Model & reasoning", kind: "choice", options: levels,
      desc: "how hard the model thinks: applies to this chat now and to new chats",
      // unset on the server means the TUI's starting effort, which is medium (2)
      // the server can hold a level the menu does not list (hypercode is 5): the row shows the
      // nearest one it knows instead of "n/a", and the next keypress steps from there
      read: () => (server ? levels[Math.max(0, Math.min(levels.length - 1, typeof server.thinking_level === "number" ? server.thinking_level : 2))] : undefined),
      write: (v) => patch({ thinking_level: levels.indexOf(String(v)) }) },
    tui("thinkingBlocks", "Thinking blocks", "hide them, show a collapsed summary, or always expand them", "Model & reasoning", ["hide", "collapse", "expand"]),

    // permissions & safety
    // labelled "Permission mode" so it is not confused with /agent (named agents) or /plan (the plan bar)
    { key: "agentMode", label: "Permission mode", group: "Permissions & safety", kind: "choice",
      options: ["default", "auto", "accept-edits", "plan"],
      desc: "default asks before changes · auto makes them alone · accept-edits lets file edits through · plan changes nothing",
      read: () => (server ? server.agent_mode : undefined),
      write: (v) => patch({ agent_mode: v }) },
    srv("toolPermission", "Tool permission", "request-review asks as usual · strict asks even before reads · always-proceed asks only for connectors and MCP tools",
        "Permissions & safety", "tool_permission", ["request-review", "strict", "always-proceed"]),
    srv("nonWorkspace", "Non-workspace access", "file tools may reach files outside this chat's workspace folder", "Permissions & safety", "non_workspace_access"),
    srv("sandbox", "Sandbox mode", "shell commands can read anywhere but write only the workspace (Linux, needs bubblewrap)", "Permissions & safety", "sandbox"),

    // appearance
    tui("colorScheme", "Colour scheme", "the palette the TUI draws in", "Appearance", COLOR_SCHEMES),
    tui("inputCounter", "Input counter", "character count in the composer, turns red past the budget", "Appearance"),
    tui("tokenEstimate", "Token estimate", "≈tok count in the composer bar", "Appearance"),
    tui("multiLineIndicator", "Hidden-line count", "'+N more' when the composer is taller than it shows", "Appearance"),
    tui("pasteIndicator", "Paste flash", "briefly shows the size of a paste in the composer", "Appearance"),
    tui("cmdPrefix", "Command prefix", "⌘ or ? marks a command typed in the composer", "Appearance"),
    tui("animationSpeed", "Animation speed", "the thinking and hypercode animations", "Appearance", ["fast", "medium", "slow", "off"]),
    tui("receiptTimeline", "Receipt timeline", "the coloured tool-time bar under each reply", "Appearance"),
    tui("receiptLegend", "Receipt legend", "the key for the timeline bar", "Appearance"),
    tui("startScreen", "Start screen", "the vimpel, greeting and tip at the top of a new chat", "Appearance"),
    tui("receiptVia", "Receipt model", "which model answered: auto hides it when it's the current one", "Appearance", ["auto", "always", "never"]),

    // behaviour
    tui("scrolling", "Scrolling", "terminal keeps earlier output in your scrollback · app uses its own scrolling viewport", "Behaviour", ["terminal", "app"]),
    tui("toolCalls", "Tool calls", "how tool calls show in new chats: hide, show, or expand · /depth changes this chat", "Behaviour", ["hide", "show", "expand"]),
    tui("keepFailedTools", "Keep failed tools", "a failed tool call stays visible even when tool calls are hidden", "Behaviour"),
    srv("verbosity", "Verbosity", "how much the model explains in a reply", "Behaviour", "verbosity", ["high", "medium", "low"]),
    // "Reply style" so it is not confused with /output, which expands or collapses the tool cards
    srv("outputStyle", "Reply style", "default · explanatory explains each change · concise leads with the result", "Behaviour",
        "output_style", ["default", "explanatory", "concise"]),
    srv("personality", "Personality", "the tone of replies", "Behaviour", "personality", ["pragmatic", "friendly", "direct"]),
    srv("autoCompact", "Auto-compact", "shorten long chats by summarising earlier turns when the context fills", "Behaviour", "auto_compact"),
    tui("queuedMessages", "Queued messages", "queue waits for the reply to finish · send-immediately slips the message into the reply", "Behaviour", ["queue", "send-immediately"]),
    tui("notifyOnCompletion", "Completion notice", "tells you when a long reply finishes", "Behaviour"),
    tui("awayDigest", "Away digest", "what happened in other chats while you were away", "Behaviour"),

    // status line: the items on the bar under the composer
    ...STATUS_ITEMS.map(([k, label]): Row => ({
      key: "status." + k, label, group: "Status line", kind: "bool" as const,
      desc: "shown in the bar under the composer; off hides it",
      read: () => (CFG.statusLine as Record<string, boolean>)[k] !== false,
      write: (v) => setSetting("statusLine", { ...CFG.statusLine, [k]: v }),
    })),
  ];
}

const ROWS = 7;
const LABEL_W = 30;

export class SettingsPanel implements Overlay {
  private filter = "";
  private index = 0;
  private server: ServerCfg | null = null;
  // set once the server has answered, so the rows can tell "not answered yet" from "no value"
  private gotServer = false;
  private rows: Row[];

  constructor(private onClose: () => void, private redraw: () => void, private sendServer: (p: Record<string, unknown>) => void) {
    this.rows = settingsRows(null, (p) => this.patch(p));
  }

  // called when /api/config answers; the rows read from it from then on
  setServer(cfg: ServerCfg): void {
    this.server = cfg;
    // the server has answered: from here on a field it does not know reads "n/a"
    this.gotServer = true;
    this.rows = settingsRows(cfg, (p) => this.patch(p));
    this.redraw();
  }

  private patch(p: Record<string, unknown>): void {
    // show the change at once, before the server answers: the patch keys are the server's own field names
    this.server = { ...(this.server ?? {}), ...p };
    // the rows read the server copy they were built from, so rebuild them with the new one
    this.rows = settingsRows(this.server, (q) => this.patch(q));
    this.sendServer(p);
    this.redraw();
  }

  private matches(): Row[] {
    const q = this.filter.toLowerCase();
    return q ? this.rows.filter((r) => r.label.toLowerCase().includes(q)) : this.rows;
  }

  private value(r: Row): string {
    const v = r.read();
    // still waiting on the server shows …; a server that answered without this field shows n/a
    if (v === undefined) return this.gotServer ? "n/a" : "…";
    return r.kind === "bool" ? (v ? "on" : "off") : String(v);
  }

  // ←/→ and enter always change the row: a row the server has not answered for yet starts from its first option,
  // and a value the menu does not list starts from the first option too
  private change(r: Row, dir: 1 | -1): void {
    const cur = r.read();
    let next: unknown;
    if (r.kind === "bool") {
      next = !(cur === true);
    } else {
      const opts = r.options!;
      const i = opts.indexOf(String(cur));
      next = i < 0 ? opts[dir === 1 ? 0 : opts.length - 1] : opts[(i + dir + opts.length) % opts.length];
    }
    r.write(next);
    this.redraw();
  }

  handleInput(data: string): void {
    const list = this.matches();
    const n = list.length;
    const sel = n ? Math.min(this.index, n - 1) : 0;
    if (data === "\x1b") {
      if (this.filter) { this.filter = ""; this.index = 0; this.redraw(); return; }
      this.onClose();
      return;
    }
    if (data === "\r" || data === "\n") { if (n) this.change(list[sel], 1); return; }
    if (data === "\x1b[A") { if (n) this.index = (this.index - 1 + n) % n; this.redraw(); return; }
    if (data === "\x1b[B") { if (n) this.index = (this.index + 1) % n; this.redraw(); return; }
    if (data === "\x1b[C") { if (n) this.change(list[sel], 1); return; }
    if (data === "\x1b[D") { if (n) this.change(list[sel], -1); return; }
    if (data === "\x7f" || data === "\b") { this.filter = this.filter.slice(0, -1); this.index = 0; this.redraw(); return; }
    if (data.length === 1 && data >= " " && data <= "~") { this.filter += data; this.index = 0; this.redraw(); }
  }

  render(width: number): string[] {
    const w = Math.max(1, width);
    const list = this.matches();
    const n = list.length;
    const sel = n ? Math.min(this.index, n - 1) : 0;
    const out: string[] = [];

    // the panel is a section on the rail: the title opens it, the groups and rows branch off it, the keys close it
    out.push(truncateToWidth(` ${RAIL.start} ${bold("Settings")}`, w));
    out.push(truncateToWidth(railRow(RAIL.line, `Search: ${this.filter}${cyan("▏")}`), w));
    out.push(truncateToWidth(` ${RAIL.line}`, w));
    if (!n) out.push(truncateToWidth(railRow(RAIL.line, dim("nothing matches, sorry")), w));

    const start = Math.max(0, Math.min(sel - Math.floor(ROWS / 2), n - ROWS));
    const end = Math.min(n, start + ROWS);
    let group = "";
    for (let i = start; i < end; i++) {
      const r = list[i];
      if (r.group !== group) {
        group = r.group;
        out.push(truncateToWidth(railRow(RAIL.branch, bold(group)), w));
      }
      const on = i === sel;
      const glyph = on ? cyan(RAIL.nodeNow) : dim(RAIL.nodeOpen);
      const label = on ? bold(cyan(r.label)) : r.label;
      const pad = " ".repeat(Math.max(1, LABEL_W - visibleWidth(r.label)));
      const val = on ? cyan(this.value(r)) : dim(this.value(r));
      out.push(truncateToWidth(railRow(RAIL.branch, `${glyph} ${label}${pad}${val}`), w));
    }

    out.push(truncateToWidth(` ${RAIL.line}`, w));
    if (n) out.push(truncateToWidth(railRow(RAIL.line, dim(list[sel].desc)), w));
    if (n) out.push(truncateToWidth(railRow(RAIL.line, dim(`[${start + 1}-${end} of ${n} items]`)), w));
    out.push(truncateToWidth(railRow(RAIL.last, bold("Keyboard:") + " ↑/↓ Navigate  ←/→ Change  enter Select  esc Clear Search/Exit"), w));
    return out;
  }
}
