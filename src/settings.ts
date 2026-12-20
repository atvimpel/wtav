// /settings: the flags in CFG, in a list with a search box. changes take effect at once and are saved.
// every shape comes from layout.ts, so the panel sits on the same rail as the rest of the TUI.
import { truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";
import type { Overlay } from "./composer.ts";
import { CFG, setSetting } from "./theme.ts";
import { bold, cyan, dim } from "./style.ts";
import { RAIL, railRow } from "./layout.ts";

type Row =
  | { key: string; label: string; desc: string; kind: "bool" }
  | { key: string; label: string; desc: string; kind: "choice"; options: string[] };

export const SETTINGS: Row[] = [
  { key: "toolCalls", label: "Tool calls", desc: "how tool calls show in new chats: hide, show, or always expanded", kind: "choice", options: ["hide", "show", "expand"] },
  { key: "thinkingBlocks", label: "Thinking blocks", desc: "hide them, show a collapsed summary, or always expand them", kind: "choice", options: ["hide", "collapse", "expand"] },
  { key: "keepFailedTools", label: "Keep failed tools", desc: "a failed tool call stays visible even when tool calls are hidden", kind: "bool" },
  { key: "inputCounter", label: "Input counter", desc: "character count in the composer, turns red past the budget", kind: "bool" },
  { key: "tokenEstimate", label: "Token estimate", desc: "≈tok count in the composer bar", kind: "bool" },
  { key: "multiLineIndicator", label: "Hidden-line count", desc: "'+N more' when the composer is taller than it shows", kind: "bool" },
  { key: "pasteIndicator", label: "Paste flash", desc: "briefly shows the size of a paste in the composer", kind: "bool" },
  { key: "cmdPrefix", label: "Command prefix", desc: "⌘ or ? marks a command typed in the composer", kind: "bool" },
  { key: "vimStatusClock", label: "Clock", desc: "the time in the composer bar", kind: "bool" },
  { key: "receiptTimeline", label: "Receipt timeline", desc: "the coloured tool-time bar under each reply", kind: "bool" },
  { key: "receiptLegend", label: "Receipt legend", desc: "the key for the timeline bar", kind: "bool" },
  { key: "receiptVia", label: "Receipt model", desc: "which model answered: auto hides it when it's the current one", kind: "choice", options: ["auto", "always", "never"] },
  { key: "notifyOnCompletion", label: "Completion notice", desc: "tells you when a long reply finishes", kind: "bool" },
  { key: "awayDigest", label: "Away digest", desc: "what happened in other chats while you were away", kind: "bool" },
];

const ROWS = 7;
const LABEL_W = 30;

export class SettingsPanel implements Overlay {
  private filter = "";
  private index = 0;

  constructor(private onClose: () => void, private redraw: () => void) {}

  private matches(): Row[] {
    const q = this.filter.toLowerCase();
    return q ? SETTINGS.filter((r) => r.label.toLowerCase().includes(q)) : SETTINGS;
  }

  private value(r: Row): string {
    const v = (CFG as any)[r.key];
    return r.kind === "bool" ? (v ? "on" : "off") : String(v);
  }

  private change(r: Row, dir: 1 | -1): void {
    const cur = (CFG as any)[r.key];
    const next = r.kind === "bool"
      ? !cur
      : r.options[(r.options.indexOf(String(cur)) + dir + r.options.length) % r.options.length];
    setSetting(r.key, next);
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

    // the panel is a section on the rail: the title opens it, the rows branch off it, the keys close it
    out.push(truncateToWidth(` ${RAIL.start} ${bold("Settings")}`, w));
    out.push(truncateToWidth(railRow(RAIL.line, `Search: ${this.filter}${cyan("▏")}`), w));
    out.push(truncateToWidth(` ${RAIL.line}`, w));
    if (!n) out.push(truncateToWidth(railRow(RAIL.line, dim("nothing matches, sorry")), w));

    const start = Math.max(0, Math.min(sel - Math.floor(ROWS / 2), n - ROWS));
    const end = Math.min(n, start + ROWS);
    for (let i = start; i < end; i++) {
      const r = list[i];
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
