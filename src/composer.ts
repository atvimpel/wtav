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
import { frameGrey } from "./style.ts";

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
  // alt+arrow from terminals that just prefix an ESC: ESC ESC [ D is the same key as CSI 1;3D
  const altNav = /^\x1b\x1b\[(?:1;(\d+))?([ABCDHF])$/.exec(data);
  if (altNav) {
    const mods = ((altNav[1] ? Number(altNav[1]) - 1 : 0) | 2) & ~(64 | 128);
    return `\x1b[1;${mods + 1}${altNav[2]}`;
  }
  const k = KITTY_NAV.exec(data);
  if (k) {
    if (k[2] === "3") return "";
    // modifiers survive: shift extends the selection, ctrl/alt jump by word
    const mods = (k[1] ? Number(k[1]) - 1 : 0) & ~(64 | 128);
    return mods ? `\x1b[1;${mods + 1}${k[3]}` : "\x1b[" + k[3];
  }
  if (SS3_TO_CSI[data]) return SS3_TO_CSI[data];
  const mo = /^\x1b\[(\d+);(\d+);(\d+)~$/.exec(data);   // modifyOtherKeys: 27;<mods>;<code>~
  if (mo) {
    const mods = (Number(mo[2]) - 1) & ~(64 | 128);
    const code = Number(mo[3]);
    if (code === 13 && (mods & 4)) return CTRL_ENTER;
    if (code === 13 && (mods & 1)) return "\n";
    if (code === 118 && (mods & 4)) return "\x16";   // ctrl+v
    if ((mods & 5) === 5 && code >= 97 && code <= 122) return `\x1b[${code};6u`;   // ctrl+shift+<letter>
    if (mods & 4 && code >= 97 && code <= 122) return String.fromCharCode(code & 31);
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
  // ctrl+shift+<letter> keeps its own token: ctrl+shift+z is redo, not another ctrl+z
  if ((mods & 5) === 5 && code >= 97 && code <= 122) return `\x1b[${code};6u`;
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

// paints one composer row: the highlighted span in reverse video, and the cursor block on top of it.
// walked by code point so a surrogate pair is never cut in half and the marker stays on its cell
function withSelection(text: string, start: number, sel: [number, number] | null, cursorCol: number | null): string {
  const cps = [...text];
  let out = "";
  let abs = start;
  for (let i = 0; i <= cps.length; i++) {
    if (cursorCol === i) out += CURSOR_MARKER;
    const ch = cps[i];
    if (ch === undefined) {
      if (cursorCol !== null && cursorCol >= cps.length) out += "\x1b[7m \x1b[27m";
      break;
    }
    const hl = cursorCol === i || (!!sel && abs >= sel[0] && abs < sel[1]);
    out += hl ? `\x1b[7m${ch}\x1b[27m` : ch;
    abs += ch.length;
  }
  return out;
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
const dim = frameGrey;
const plainInk = (s: string) => terminalInk(darkPalette().text)(s);

export class Composer implements Component, Focusable {
  focused = false;
  onSubmit?: (text: string) => void | Promise<void>;
  // ctrl+enter: pull the first queued message into the reply that is running
  onCtrlEnter?: () => void | Promise<void>;
  onPaste?: (text: string) => string;
  // ctrl+v: returns text to insert, or nothing when it handled the clipboard itself (a picture)
  onClipboardPaste?: () => string | void;

  private text = "";
  private cursor = 0;
  // the other end of the highlight, or null when nothing is selected
  private selAnchor: number | null = null;
  private undoStack: { text: string; cursor: number; anchor: number | null; at: number; coalesce: boolean }[] = [];
  private redoStack: { text: string; cursor: number; anchor: number | null; at: number; coalesce: boolean }[] = [];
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
  setText(t: string) {
    this.text = t;
    this.cursor = t.length;
    this.selAnchor = null;
    this.undoStack.length = 0;
    this.redoStack.length = 0;
  }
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

  // the @ that opens the picker is a trigger, not part of the path: drop it once the menu is done
  private dropAt(start: number): void {
    if (this.text[start] !== "@") return;
    this.text = this.text.slice(0, start) + this.text.slice(start + 1);
    if (this.cursor > start) this.cursor -= 1;
  }

  // ---- editing ----
  private selRange(): [number, number] | null {
    if (this.selAnchor == null || this.selAnchor === this.cursor) return null;
    return [Math.min(this.selAnchor, this.cursor), Math.max(this.selAnchor, this.cursor)];
  }

  // drops the highlight and joins the text back; false when nothing was selected
  private eatSelection(): boolean {
    const r = this.selRange();
    if (!r) return false;
    this.text = this.text.slice(0, r[0]) + this.text.slice(r[1]);
    this.cursor = r[0];
    this.selAnchor = null;
    return true;
  }

  // one undo step per edit; a run of single characters folds into the step before it
  private snap(single = false) {
    const top = this.undoStack[this.undoStack.length - 1];
    if (single && top && top.coalesce && Date.now() - top.at < 1000) {
      top.at = Date.now();
      this.redoStack.length = 0;
      return;
    }
    this.undoStack.push({ text: this.text, cursor: this.cursor, anchor: this.selAnchor, at: Date.now(), coalesce: single });
    if (this.undoStack.length > 100) this.undoStack.shift();
    this.redoStack.length = 0;
  }

  private undo() {
    const s = this.undoStack.pop();
    if (!s) return;
    this.redoStack.push({ text: this.text, cursor: this.cursor, anchor: this.selAnchor, at: 0, coalesce: false });
    this.text = s.text; this.cursor = s.cursor; this.selAnchor = s.anchor;
  }

  private redo() {
    const s = this.redoStack.pop();
    if (!s) return;
    this.undoStack.push({ text: this.text, cursor: this.cursor, anchor: this.selAnchor, at: 0, coalesce: false });
    this.text = s.text; this.cursor = s.cursor; this.selAnchor = s.anchor;
  }

  // moves the cursor; ext keeps the anchor so the span grows or shrinks with the move
  private go(pos: number, ext = false) {
    const p = Math.max(0, Math.min(this.text.length, pos));
    if (ext) { if (this.selAnchor == null) this.selAnchor = this.cursor; }
    else this.selAnchor = null;
    this.cursor = p;
    if (this.selAnchor === this.cursor) this.selAnchor = null;
  }

  private wordStart(from: number): number {
    const W = /[\p{L}\p{N}_]/u;
    let i = from;
    while (i > 0 && !W.test(this.text[i - 1])) i--;
    while (i > 0 && W.test(this.text[i - 1])) i--;
    return i;
  }

  private wordEnd(from: number): number {
    const W = /[\p{L}\p{N}_]/u;
    let i = from;
    while (i < this.text.length && !W.test(this.text[i])) i++;
    while (i < this.text.length && W.test(this.text[i])) i++;
    return i;
  }

  private insert(s: string) {
    this.snap(s.length <= 1);
    this.eatSelection();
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

  private moveLine(dir: -1 | 1, w: number, ext = false) {
    const { rows, row, col } = this.layout(w);
    const target = Math.max(0, Math.min(rows.length - 1, row + dir));
    // the column is a code point count, so it is clamped in characters and never splits a pair
    const maxCol = [...rows[target].text].length;
    this.go(rows[target].start + [...rows[target].text].slice(0, Math.min(col, maxCol)).join("").length, ext);
  }

  private deleteWordBack() {
    if (this.eatSelection()) return;
    let i = this.cursor;
    while (i > 0 && /\s/.test(this.text[i - 1])) i--;
    while (i > 0 && !/\s/.test(this.text[i - 1])) i--;
    if (i === this.cursor) return;
    this.snap();
    this.text = this.text.slice(0, i) + this.text.slice(this.cursor);
    this.cursor = i;
    this.selAnchor = null;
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
        // the @ only opens the picker: a pick that closes the menu (a file, trailing space)
        // leaves the plain path behind, no @ to confuse the model or the server
        if (pick.value.startsWith("@") && !this.matches().length) this.dropAt(a.start);
        return;
      }
      if (data === "\x1b") { this.dropAt(a.start); this.dismissedFor = this.text; return; }
    }

    if (data === CTRL_ENTER) {
      void this.onCtrlEnter?.();
      return;
    }
    if (data === "\x16") {
      const got = this.onClipboardPaste?.();
      if (typeof got === "string" && got) this.insertPaste(got);
      return;
    }
    if (data === "\r") {
      // any @ mention still sitting in the text (a folder pick, or a menu left alone) goes out as its plain path
      this.text = this.text.replace(/(^|\s)@(?=\S)/g, "$1");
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
    // ctrl+a: the classic select-all; the next key replaces whatever was highlighted
    if (data === "\x01") {
      this.selAnchor = this.text.length ? 0 : null;
      this.cursor = this.text.length;
      return;
    }
    if (data === "\x1a") { this.undo(); return; }
    if (data === "\x1b[122;6u") { this.redo(); return; }
    if (data === "\x7f" || data === "\b") {
      if (this.eatSelection()) return;
      if (this.cursor > 0) {
        this.snap(true);
        this.text = this.text.slice(0, this.cursor - 1) + this.text.slice(this.cursor);
        this.cursor--;
      }
      return;
    }
    if (data === "\x1b[3~") {
      if (this.eatSelection()) return;
      if (this.cursor < this.text.length) {
        this.snap(true);
        this.text = this.text.slice(0, this.cursor) + this.text.slice(this.cursor + 1);
      }
      return;
    }
    // arrows and home/end: shift drags the selection, ctrl or alt jumps by word
    const nav = /^\x1b\[(?:1;(\d+))?([ABCDHF])$/.exec(data);
    if (nav) {
      const mods = nav[1] ? Number(nav[1]) - 1 : 0;
      const ext = (mods & 1) !== 0;
      // shift is bit 1, alt is bit 2, ctrl is bit 4: either jump key means by word
      const word = (mods & 6) !== 0;
      const key = nav[2];
      if (key === "A" || key === "B") {
        // ctrl+up / ctrl+down run to the ends of the draft
        if (word) this.go(key === "A" ? 0 : this.text.length, ext);
        else this.moveLine(key === "A" ? -1 : 1, this.layoutWidth(), ext);
      } else if (key === "C") this.go(word ? this.wordEnd(this.cursor) : this.cursor + 1, ext);
      else if (key === "D") this.go(word ? this.wordStart(this.cursor) : this.cursor - 1, ext);
      else if (key === "H") this.go(word ? 0 : this.lineStart(), ext);
      else this.go(word ? this.text.length : this.lineEnd(), ext);
      return;
    }
    if (data === "\x1bb") { this.go(this.wordStart(this.cursor)); return; }
    if (data === "\x1bf") { this.go(this.wordEnd(this.cursor)); return; }
    if (data === "\x05") { this.go(this.lineEnd()); return; }
    if (data === "\x0b") {
      if (this.eatSelection()) return;
      const e = this.lineEnd();
      if (e === this.cursor) return;
      this.snap();
      this.text = this.text.slice(0, this.cursor) + this.text.slice(e);
      return;
    }
    if (data === "\x15") {
      if (this.eatSelection()) return;
      const s = this.lineStart();
      if (s === this.cursor) return;
      this.snap();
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
      out.push(closeEdge(railRow(RAIL.branch, `${glyph} ${menuTone(d, labelText)}${pad}${descPart}`), width));
    }
    if (end < items.length) out.push(closeEdge(railRow(RAIL.line, dim(`⌄ ${items.length - end} more`)), width));
    // no horizontal rule: the rail keeps running down to the composer's heavy edge
    out.push(closeEdge(RAIL_CHILD.trimEnd(), width));
    return out;
  }

  private statusText(width: number, hidden: number): string {
    const HINT = /esc interrupt|\/ commands|ctrl\+/;
    // segments in priority order: the first ones are the most important and are kept longest
    let segs = [...this.state.getBottomSegs()].sort((x, y) => x.p - y.p).map((x) => x.t).filter((t) => t && !HINT.test(t));
    // the right-hand counters are never clipped by their own width, so they can't cut the row short
    const right = chatBarRightText({
      text: this.text, hidden: Math.max(0, hidden),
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
      input.push(closeEdge(bar + promptMark + shown, width));
    } else {
      const sel = this.selRange();
      visible.forEach((r, i) => {
        const body = plainInk(withSelection(r.text, r.start, sel, this.focused && winStart + i === row ? col : null));
        const mark = winStart + i === 0 ? promptMark : "  ";
        // clip to the terminal width: a row one cell too wide throws the renderer out
        input.push(closeEdge(bar + mark + body, width));
      });
    }

    lines.push(...input);
    // the status hangs off the composer's foot, on its own row under the input
    // one space between the foot and the status, and no more: strip any leading padding the status brings
    const status = this.statusText(width - 4, hidden).replace(/^(\x1b\[[0-9;]*m| )+/, (m) => m.replace(/ /g, ""));
    // the foot carries the rule to the corner, so the bar closes on the right the way it opens on the left
    const foot = truncateToWidth(`${RAIL_GUTTER}${dim(RAIL.foot)} ${status}`, Math.max(0, width - 1));
    const room = Math.max(0, width - 1 - visibleLen(foot));
    const rule = room > 1 ? ` ${dim("─".repeat(room - 1))}` : " ".repeat(room);
    lines.push(foot + rule + dim("┘"));
    return lines;
  }

  invalidate() {}
}


// the width in terminal cells, not characters: CJK and emoji take two cells
function visibleLen(s: string): number {
  return visibleWidth(s.replace(/\x1b\[[0-9;]*m/g, ""));
}

// close a composer-block row on the right edge: pad to the last column and drop a thin edge
// there, so the bar and its menus read as one closed frame (light on the right, heavy on the left)
export function closeEdge(line: string, width: number): string {
  const inner = Math.max(0, width - 1);
  const cut = truncateToWidth(line, inner);
  const pad = " ".repeat(Math.max(0, inner - visibleLen(cut)));
  return cut + pad + dim(RAIL.line);
}
