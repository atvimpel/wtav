import {
  CURSOR_MARKER,
  truncateToWidth,
  visibleWidth,
  type Component,
  type Focusable,
} from "@earendil-works/pi-tui";
import { darkPalette, terminalInk } from "./theme.ts";
import {
  chatBarRightText,
  type ChatBarState,
} from "./chatbar.ts";
import { RAIL, RAIL_CHILD, RAIL_GUTTER, railRow } from "./layout.ts";

const MAX_ROWS = 8;
const MENU_ROWS = 5;
const PASTE_THRESHOLD = 50;

const SS3_TO_CSI: Record<string, string> = {
  "\x1bOA": "\x1b[A",
  "\x1bOB": "\x1b[B",
  "\x1bOC": "\x1b[C",
  "\x1bOD": "\x1b[D",
  "\x1bOH": "\x1b[H",
  "\x1bOF": "\x1b[F",
};

// kitty keyboard protocol arrows/home/end: ESC [ 1 ; <mods>[:<event>] <letter>
// event 3 is a key release, which we ignore so a press isn't handled twice
const KITTY_NAV = /^\x1b\[(?:1;(\d+)(?::(\d+))?)?([ABCDHF])$/;

// ctrl+enter, sent as CSI 13;5u (kitty) or CSI 27;5;13~ (modifyOtherKeys). the
// modifier branches below would fold it into a plain \r, so it gets its own token.
export const CTRL_ENTER = "\x00\r";

export function normalizeKey(data: string): string {
  const k = KITTY_NAV.exec(data);
  if (k) {
    if (k[2] === "3") return "";
    return "\x1b[" + k[3];
  }
  if (SS3_TO_CSI[data]) return SS3_TO_CSI[data];
  const mo = /^\x1b\[(\d+);(\d+);(\d+)~$/.exec(data);   // modifyOtherKeys: 27;<mods>;<code>~
  if (mo) {
    const mods = (Number(mo[2]) - 1) & ~(64 | 128);
    const code = Number(mo[3]);
    if (code === 13 && (mods & 4)) return CTRL_ENTER;
    if (code === 13 && (mods & 1)) return "\n";
    return data;
  }
  const m = /^\x1b\[(\d+)(?:;(\d+)(?::(\d+))?)?u$/.exec(data);
  if (!m) return data;
  if (m[3] === "3") return "";
  const code = Number(m[1]);
  // kitty encodes lock keys (caps 64, num 128) into the modifier value; mask them out
  const mods = (m[2] ? Number(m[2]) - 1 : 0) & ~(64 | 128);
  if (!mods) {
    if (code === 27) return "\x1b";
    if (code === 13) return "\r";
    if (code === 9) return "\t";
    if (code === 127) return "\x7f";
    return data;
  }
  // shift+enter: kitty sends it as CSI 13;2u, which was being swallowed; treat it as a newline
  if (code === 13 && (mods & 4)) return CTRL_ENTER;
  if (code === 13 && (mods & 1) && !(mods & 4)) return "\n";
  if (code === 127 && (mods & 4)) return "\x17";
  if (mods & 4) return String.fromCharCode(code & 31);
  if (mods & 2) return "\x1b" + String.fromCharCode(code);
  return data;
}

export interface Suggestion {
  label: string;
  value: string;
  description?: string;
}

export interface Overlay {
  render(width: number): readonly string[];
  handleInput(data: string): void;
}

export interface ComposerOptions {
  state: ChatBarState;
  borderColor: () => (s: string) => string;
  suggest?: (token: string, start: number) => Suggestion[];
  commandHint?: (name: string) => string;
}

const COMMAND_ICON = "⌘";

function withCursor(s: string, col: number): string {
  // the marker parks the terminal cursor here; the character under it is drawn in reverse video
  // so there is always a visible block even when the terminal hides its own cursor
  // the row is split by code points, never by code units: a surrogate pair cut in half
  // would print as a replacement character and leave the cursor one column off
  const cps = [...s];
  const idx = Math.max(0, Math.min(cps.length, col));
  const under = cps[idx] ?? " ";
  return cps.slice(0, idx).join("") + CURSOR_MARKER + "\x1b[7m" + under + "\x1b[27m" + cps.slice(idx + 1).join("");
}

// menu colours by distance from the selected item, built from the theme's terminal slots:
// accent (bold) -> accent -> dim accent -> grey (the theme's quote colour)
// terminal slots can't be shaded beyond dim, so the steps use weight rather than new colours
const menuAccent = () => terminalInk(darkPalette().accent);
const menuGrey = () => terminalInk(darkPalette().quote);
export const menuTone = (d: number, s: string): string => {
  if (d === 0) return `\x1b[1m${menuAccent()(s)}\x1b[22m`;
  if (d === 1) return menuAccent()(s);
  if (d === 2) return `\x1b[2m${menuAccent()(s)}\x1b[22m`;
  return menuGrey()(s);
};
const MUTED = "38;5;240"; // the terminal scheme's dim grey; the other schemes bring their own
const dim = (s: string) => terminalInk(darkPalette().dim === "dim" ? MUTED : darkPalette().dim)(s);
const plainInk = (s: string) => terminalInk(darkPalette().text)(s);

export class Composer implements Component, Focusable {
  focused = false;
  onSubmit?: (text: string) => void | Promise<void>;
  // ctrl+enter: pull the first queued message into the reply that is running
  onCtrlEnter?: () => void | Promise<void>;
  onPaste?: (text: string) => string;

  private text = "";
  private cursor = 0;
  private state: ChatBarState;
  private borderColor: () => (s: string) => string;
  private suggest?: (token: string, start: number) => Suggestion[];
  private commandHint?: (name: string) => string;
  private overlay: Overlay | null = null;
  private menuIndex = 0;
  private dismissedFor: string | null = null;
  private pasteFlashAt = 0;
  private pasteChars = 0;
  private lastWidth = 80;

  constructor(opts: ComposerOptions) {
    this.state = opts.state;
    this.borderColor = opts.borderColor;
    this.suggest = opts.suggest;
    this.commandHint = opts.commandHint;
  }

  // ---- Editor-compatible API ----
  getText(): string { return this.text; }
  setText(t: string) { this.text = t; this.cursor = t.length; }
  setAutocompleteProvider(_p: unknown) {}
  setAutocompleteMaxVisible(_n: number) {}

  // ---- overlay (pickers) ----
  setOverlay(o: Overlay | null) {
    this.overlay = o;
    // a paste that arrived while a panel was open is applied once the panel closes
    if (!o && this.pendingPaste) {
      const p = this.pendingPaste;
      this.pendingPaste = null;
      this.insertPaste(p);
    }
  }
  // true while a menu or panel is open over the composer
  get overlayOpen(): boolean { return !!this.overlay; }

  // ---- suggestions ----
  private active(): { token: string; start: number } | null {
    const before = this.text.slice(0, this.cursor);
    const m = /(^|\s)(\S*)$/.exec(before);
    if (!m || !m[2]) return null;
    return { token: m[2], start: before.length - m[2].length };
  }

  private matches(): Suggestion[] {
    if (!this.suggest || this.overlay || this.text.includes("\n")) return [];
    const a = this.active();
    if (!a) return [];
    if (this.dismissedFor === this.text) return [];
    return this.suggest(a.token, a.start);
  }

  // ---- editing ----
  private insert(s: string) {
    this.text = this.text.slice(0, this.cursor) + s + this.text.slice(this.cursor);
    this.cursor += s.length;
    if (s.length > PASTE_THRESHOLD) {
      this.pasteFlashAt = Date.now();
      this.pasteChars = s.length;
    }
  }

  private lineStart(): number {
    return this.text.lastIndexOf("\n", this.cursor - 1) + 1;
  }

  private lineEnd(): number {
    const i = this.text.indexOf("\n", this.cursor);
    return i < 0 ? this.text.length : i;
  }

  private layout(w: number): { rows: { start: number; text: string }[]; row: number; col: number } {
    const rows: { start: number; text: string }[] = [];
    let offset = 0;
    for (const logical of this.text.split("\n")) {
      if (logical.length === 0) rows.push({ start: offset, text: "" });
      let pos = 0;
      while (pos < logical.length) {
        // the row is measured in terminal cells, not code units: a CJK character or an emoji
        // takes two cells, and a line measured in code units comes out wider than the screen
        let end = pos;
        let cells = 0;
        while (end < logical.length) {
          const ch = String.fromCodePoint(logical.codePointAt(end)!);
          const cw = visibleWidth(ch);
          if (cells + cw > w && end > pos) break;
          cells += cw;
          end += ch.length;
        }
        // a single character wider than the row still has to go somewhere
        if (end === pos) end = pos + String.fromCodePoint(logical.codePointAt(pos)!).length;
        if (end < logical.length) {
          // step back to the last space that fits, so words stay whole;
          // only a word longer than the whole row is broken mid-word
          let k = end - 1;
          while (k > pos && logical[k] !== " ") k--;
          if (k > pos) end = k + 1;
        }
        rows.push({ start: offset + pos, text: logical.slice(pos, end) });
        pos = end;
      }
      offset += logical.length + 1;
    }
    // the cursor sits on the row whose text it is inside; a cursor at the end of a line
    // belongs to that line, not to the next one
    let row = 0;
    rows.forEach((r, i) => { if (r.start <= this.cursor) row = i; });
    const inRow = this.cursor - rows[row].start;
    // the column is a code point index, so the cursor marker lands on a whole character
    const col = [...rows[row].text.slice(0, Math.max(0, inRow))].length;
    return { rows, row, col };
  }

  private moveLine(dir: -1 | 1, w: number) {
    const { rows, row, col } = this.layout(w);
    const target = Math.max(0, Math.min(rows.length - 1, row + dir));
    // the column is a code point count, so it is clamped in characters and never splits a pair
    const maxCol = [...rows[target].text].length;
    this.cursor = rows[target].start + [...rows[target].text].slice(0, Math.min(col, maxCol)).join("").length;
  }

  private deleteWordBack() {
    let i = this.cursor;
    while (i > 0 && /\s/.test(this.text[i - 1])) i--;
    while (i > 0 && !/\s/.test(this.text[i - 1])) i--;
    this.text = this.text.slice(0, i) + this.text.slice(this.cursor);
    this.cursor = i;
  }

  // the text width: the bar takes 3 cells, and the cursor needs one more on a full row
  private layoutWidth(): number {
    // room for the heavy edge, the prompt glyph and the cursor
    return Math.max(1, this.lastWidth - 6);
  }

  private pasteBuf: string | null = null;
  private pasteTail = "";
  private pendingPaste: string | null = null;

  handleInput(raw: string) {
    const before = this.text;
    this.feed(raw);
    if (this.text !== before) {
      this.menuIndex = 0;
      // the dismissal only covers the text it was made at
      this.dismissedFor = null;
    }
  }

  private feed(data: string) {
    const START = "\x1b[200~", END = "\x1b[201~";
    let rest = data;
    if (this.pasteBuf === null) {
      const at = rest.indexOf(START);
      if (at < 0) { this.route(rest); return; }
      if (at > 0) this.route(rest.slice(0, at));
      this.pasteBuf = "";
      this.pasteTail = "";
      rest = rest.slice(at + START.length);
    }
    // the terminator can arrive split across two reads, so the tail is kept and re-tested
    const probe = this.pasteTail + rest;
    const end = probe.indexOf(END);
    if (end < 0) {
      const keep = END.length - 1;
      this.pasteTail = probe.slice(-keep);
      this.pasteBuf += probe.slice(0, Math.max(0, probe.length - keep));
      // a paste that never terminates must not grow without bound
      if (this.pasteBuf.length > 1_000_000) {
        this.insertPaste(this.pasteBuf);
        this.pasteBuf = "";
        this.pasteTail = "";
      }
      return;
    }
    this.pasteBuf += probe.slice(0, end);
    const pasted = this.pasteBuf;
    this.pasteBuf = null;
    this.pasteTail = "";
    this.insertPaste(pasted);
    const after = probe.slice(end + END.length);
    if (after) this.feed(after);
  }

  private insertPaste(t: string) {
    if (this.overlay) { this.pendingPaste = (this.pendingPaste ?? "") + t; return; }
    let clean = t.replace(/\r\n?/g, "\n").replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, "");
    if (this.onPaste && clean) clean = this.onPaste(clean);
    if (clean) this.insert(clean);
  }

  private route(raw: string) {
    const data = normalizeKey(raw);

    if (this.overlay) { this.overlay.handleInput(data); return; }


    const items = this.matches();
    const a = this.active();
    if (items.length && a) {
      const sel = Math.min(this.menuIndex, items.length - 1);
      const pick = items[sel];
      if (data === "\x1b[A") { this.menuIndex = (sel - 1 + items.length) % items.length; return; }
      if (data === "\x1b[B") { this.menuIndex = (sel + 1) % items.length; return; }
      if (data === "\t" || (data === "\r" && a.token !== pick.value)) {
        this.text = this.text.slice(0, a.start) + pick.value + this.text.slice(this.cursor);
        this.cursor = a.start + pick.value.length;
        return;
      }
      if (data === "\x1b") { this.dismissedFor = this.text; return; }
    }

    if (data === CTRL_ENTER) {
      void this.onCtrlEnter?.();
      return;
    }
    if (data === "\r") {
      void this.onSubmit?.(this.text);
      return;
    }
    if (data === "\x1b\r" || data === "\n") {
      this.insert("\n");
      return;
    }
    if (data === "\x1b\x7f" || data === "\x1b\b") {
      this.deleteWordBack();
      return;
    }
    if (data === "\x7f" || data === "\b") {
      if (this.cursor > 0) {
        this.text = this.text.slice(0, this.cursor - 1) + this.text.slice(this.cursor);
        this.cursor--;
      }
      return;
    }
    if (data === "\x1b[3~") {
      this.text = this.text.slice(0, this.cursor) + this.text.slice(this.cursor + 1);
      return;
    }
    if (data === "\x1b[D") { this.cursor = Math.max(0, this.cursor - 1); return; }
    if (data === "\x1b[C") { this.cursor = Math.min(this.text.length, this.cursor + 1); return; }
    if (data === "\x1b[A" || data === "\x1b[B") {
      this.moveLine(data === "\x1b[A" ? -1 : 1, this.layoutWidth());
      return;
    }
    if (data === "\x1b[H" || data === "\x01") { this.cursor = this.lineStart(); return; }
    if (data === "\x1b[F" || data === "\x05") { this.cursor = this.lineEnd(); return; }
    if (data === "\x15") {
      const s = this.lineStart();
      this.text = this.text.slice(0, s) + this.text.slice(this.cursor);
      this.cursor = s;
      return;
    }
    if (data === "\x17") { this.deleteWordBack(); return; }
    if (data.startsWith("\x1b") || data === "\t") return;

    const clean = data.replace(/\r\n?/g, "\n").replace(/[\x00-\x09\x0b-\x1f\x7f]/g, "");
    if (clean) this.insert(clean);
  }

  private renderMenu(width: number, items: Suggestion[]): string[] {
    const sel = Math.min(this.menuIndex, items.length - 1);
    const out: string[] = [];

    const start = Math.max(0, Math.min(sel - Math.floor(MENU_ROWS / 2), items.length - MENU_ROWS));
    const end = Math.min(items.length, start + MENU_ROWS);
    const labelW = Math.min(24, Math.max(...items.slice(start, end).map((s) => visibleWidth(s.label))));

    // the menu is a section on the rail: every row is a branch, the selected one is the
    // filled node, and the rail runs on into the composer below
    for (let i = start; i < end; i++) {
      const it = items[i];
      const d = Math.abs(i - sel);
      const glyph = i === sel ? menuTone(0, RAIL.nodeNow) : dim(RAIL.nodeOpen);
      const labelText = truncateToWidth(it.label, labelW);
      const pad = " ".repeat(Math.max(0, labelW - visibleWidth(labelText)));
      const descW = Math.max(0, width - 4 - labelW - 2);
      const desc = it.description ? truncateToWidth(it.description, descW) : "";
      const descPart = desc ? "  " + dim(desc) : "";
      out.push(truncateToWidth(railRow(RAIL.branch, `${glyph} ${menuTone(d, labelText)}${pad}${descPart}`), width));
    }
    if (end < items.length) out.push(truncateToWidth(railRow(RAIL.line, dim(`⌄ ${items.length - end} more`)), width));
    // no horizontal rule: the rail keeps running down to the composer's heavy edge
    out.push(truncateToWidth(RAIL_CHILD.trimEnd(), width));
    return out;
  }

  private statusText(width: number, hidden: number): string {
    const HINT = /esc interrupt|\/ commands|ctrl\+/;
    // segments in priority order: the first ones are the most important and are kept longest
    let segs = [...this.state.getBottomSegs()].sort((x, y) => x.p - y.p).map((x) => x.t).filter((t) => t && !HINT.test(t));
    // the right-hand counters are never clipped by their own width, so they can't cut the row short
    const right = chatBarRightText({
      text: this.text, hidden: Math.max(0, hidden), imageCount: this.state.getImages().length,
      width: 10000, now: Date.now(), pasteFlashAt: this.pasteFlashAt, pasteChars: this.pasteChars,
    });
    const join = () => [segs.join(" · "), right].filter(Boolean).join(" · ");
    // drop the least important segments until everything fits; only clip if even one can't
    while (segs.length > 1 && visibleLen(join()) > width) segs = segs.slice(0, -1);
    const text = join();
    return text ? dim(truncateToWidth(text, width)) : "";
  }

  render(width: number): string[] {
    this.lastWidth = width;
    // same width as layoutWidth(): leaves room for the cursor so a full row never overflows
    const contentW = this.layoutWidth();
    const { rows, row, col } = this.layout(contentW);

    const winStart = rows.length > MAX_ROWS
      ? Math.min(Math.max(0, row - MAX_ROWS + 1), rows.length - MAX_ROWS)
      : 0;
    const visible = rows.slice(winStart, winStart + MAX_ROWS);
    const hidden = rows.length - visible.length;

    const lines: string[] = [];
    if (this.overlay) {
      lines.push(...this.overlay.render(width));
    } else {
      const items = this.matches();
      if (items.length && this.focused) lines.push(...this.renderMenu(width, items));
    }

    // the composer's heavy left edge is the live end of the rail
    const bar = RAIL_GUTTER + "\x1b[1m" + RAIL.heavy + "\x1b[22m ";
    // the prompt glyph sits on the first row only; wrapped rows indent under the text
    const promptMark = this.focused ? "\x1b[1m>\x1b[22m " : dim("> ");
    const input: string[] = [];
    if (!this.text) {
      const hint = "";
      const shown = this.focused ? withCursor(hint, 0) : hint;
      input.push(truncateToWidth(bar + promptMark + shown, width));
    } else {
      visible.forEach((r, i) => {
        const body = plainInk(this.focused && winStart + i === row ? withCursor(r.text, col) : r.text);
        const mark = winStart + i === 0 ? promptMark : "  ";
        // clip to the terminal width: a row one cell too wide throws the renderer out
        input.push(truncateToWidth(bar + mark + body, width));
      });
    }

    lines.push(...input);
    // the status hangs off the composer's foot, on its own row under the input
    // one space between the foot and the status, and no more: strip any leading padding the status brings
    const status = this.statusText(width - 4, hidden).replace(/^(\x1b\[[0-9;]*m| )+/, (m) => m.replace(/ /g, ""));
    lines.push(truncateToWidth(`${RAIL_GUTTER}${dim(RAIL.foot)} ${status}`, width));
    return lines;
  }

  invalidate() {}
}


// the width in terminal cells, not characters: CJK and emoji take two cells
function visibleLen(s: string): number {
  return visibleWidth(s.replace(/\x1b\[[0-9;]*m/g, ""));
}
