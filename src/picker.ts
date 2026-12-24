import {
  truncateToWidth,
  visibleWidth,
  type SelectItem,
  type TUI,
} from "@earendil-works/pi-tui";
import { menuTone, closeEdge, type Overlay } from "./composer.ts";
import { titleLine, hintLine, cyan, dim } from "./style.ts";
import { CFG, darkPalette, terminalInk } from "./theme.ts";
import { RAIL, railRow } from "./layout.ts";

const ROWS = 5;

let openCount = 0;
export function pickerOpen(): boolean { return openCount > 0; }

const oneLine = (s: string | undefined): string | undefined =>
  s === undefined ? undefined : s.replace(/\s+/g, " ").trim();
const clean = (items: SelectItem[]): SelectItem[] =>
  items.map((i) => ({ ...i, label: oneLine(i.label) ?? "", description: oneLine(i.description) }));

// read on each call, so the error colour follows the scheme picked in /settings
const red = (s: string) => terminalInk(darkPalette().error)(s);

const fill = (s: string, width: number) => s + " ".repeat(Math.max(0, width - visibleWidth(s)));

export class Picker implements Overlay {
  onPick?: (item: SelectItem) => void;
  onClose?: () => void;

  private title: string;
  private items: SelectItem[];
  private flat: boolean;
  private currentValue?: string;
  loading = false;
  error = "";
  private filter = "";
  private index = 0;
  private lastArrow = 0;
  private streak = 0;

  constructor(title: string, items: SelectItem[], opts: { flat?: boolean; currentValue?: string } = {}) {
    this.title = title;
    this.items = clean(items);
    this.flat = !!opts.flat;
    this.currentValue = opts.currentValue;
  }

  setItems(items: SelectItem[]) {
    this.items = clean(items);
    this.loading = false;
    this.index = 0;
  }

  private matches(): SelectItem[] {
    const q = this.filter.toLowerCase();
    if (!q) return this.items;
    return this.items.filter((i) =>
      i.label.toLowerCase().includes(q) || (i.description ?? "").toLowerCase().includes(q));
  }

  private arrowStep(): number {
    const now = Date.now();
    this.streak = now - this.lastArrow < 120 ? Math.min(this.streak + 1, 12) : 0;
    this.lastArrow = now;
    return 1 + Math.floor(this.streak / 3);
  }

  handleInput(data: string) {
    const list = this.matches();
    const n = list.length;
    if (data === "\x1b") { this.onClose?.(); return; }
    if (data === "\r" || data === "\n" || data === "\t") {
      const it = list[Math.min(this.index, n - 1)];
      if (it) this.onPick?.(it);
      return;
    }
    if (data === "\x1b[A") { if (n) this.index = (((this.index - this.arrowStep()) % n) + n) % n; return; }
    if (data === "\x1b[B") { if (n) this.index = (this.index + this.arrowStep()) % n; return; }
    if (data === "\x7f" || data === "\b") {
      this.filter = this.filter.slice(0, -1);
      this.index = 0;
      return;
    }
    if (data === "\x15") { this.filter = ""; this.index = 0; return; }
    if (data.length === 1 && data >= " " && data <= "~") {
      this.filter += data;
      this.index = 0;
    }
  }

  render(width: number): string[] {
    return this.flat ? this.renderFlat(width) : this.renderCompass(width);
  }

  // minimal chrome: the rail runs down through the picker, every row is a branch
  // on it, the selected one is the filled node, and the footer keeps the rail going
  // to the composer (│, not └─). a muted tag per item, "current" called out on
  // whichever value matches, and an overflow count instead of scrolling
  private renderFlat(width: number): string[] {
    const w = Math.max(1, width);
    const list = this.matches();
    const n = list.length;
    const sel = n ? Math.min(this.index, n - 1) : 0;
    const out: string[] = [];

    // the picker is a section on the rail: its title opens it, the filter and rows hang off it
    out.push(closeEdge(` ${RAIL.start} ${dim(this.title)}`, w));
    if (this.filter) out.push(closeEdge(railRow(RAIL.line, cyan("/ ") + this.filter + cyan("▏")), w));
    const status = this.error ? red(this.error) : this.loading ? dim("loading, hang tight…") : !n ? dim("nothing matches, sorry") : "";
    if (status) out.push(closeEdge(railRow(RAIL.line, " " + status), w));

    const start = Math.max(0, Math.min(sel - Math.floor(ROWS / 2), n - ROWS));
    const end = Math.min(n, start + ROWS);
    const labelW = n ? Math.min(24, Math.max(...list.slice(start, end).map((i) => visibleWidth(i.label)))) : 0;

    for (let i = start; i < end; i++) {
      const it = list[i];
      const d = Math.abs(i - sel);
      // every row is a branch on the rail; the selected one is the filled node, the rest hollow
      const glyph = i === sel ? menuTone(0, RAIL.nodeNow) : dim(RAIL.nodeOpen);
      const labelText = truncateToWidth(it.label, labelW);
      const label = menuTone(d, labelText);
      const pad = " ".repeat(Math.max(0, labelW - visibleWidth(labelText)));
      const current = this.currentValue && it.value === this.currentValue ? dim("   current") : "";
      const tagW = Math.max(0, w - 4 - labelW - 2 - visibleWidth(current));
      const tag = it.description ? "  " + dim(truncateToWidth(it.description, tagW)) : "";
      out.push(closeEdge(railRow(RAIL.branch, `${glyph} ${label}${pad}${tag}${current}`), w));
    }
    if (end < n) out.push(closeEdge(railRow(RAIL.line, dim(`⌄ ${n - end} more`)), w));

    const hint = this.filter ? ["↑↓ move", "enter pick", "esc back out"] : ["type to filter", "↑↓ move", "enter pick", "esc back out"];
    out.push(closeEdge(railRow(RAIL.line, dim(hint.join(" · "))), w));
    return out;
  }

  private renderCompass(width: number): string[] {
    const w = Math.max(1, width);
    const list = this.matches();
    const n = list.length;
    const sel = n ? Math.min(this.index, n - 1) : 0;
    const out: string[] = [];

    out.push(closeEdge(titleLine(this.title, n ? `${sel + 1}/${n}` : "", w), w));

    out.push(closeEdge(this.filter
      ? truncateToWidth(cyan("/ ") + this.filter + cyan("▏"), w)
      : dim("/ type to filter"), w));

    const status = this.error ? red(this.error)
      : this.loading ? dim("loading, hang tight…")
      : !n ? dim("nothing matches, sorry") : "";
    if (status) out.push(closeEdge(truncateToWidth(status, w), w));

    const start = Math.max(0, Math.min(sel - Math.floor(ROWS / 2), n - ROWS));
    const end = Math.min(n, start + ROWS);
    const labelW = n ? Math.min(24, Math.max(...list.slice(start, end).map((i) => visibleWidth(i.label)))) : 0;

    // vertical compass: the rule runs above and below the window, each row is a stop,
    // and the needle marks the selected one
    if (n) out.push(dim(RAIL.line));
    for (let i = start; i < end; i++) {
      const it = list[i];
      const d = Math.abs(i - sel);
      const axis = menuTone(d, d === 0 ? RAIL.nodeNow + "─" : RAIL.branch);
      const labelText = truncateToWidth(it.label, labelW);
      const label = menuTone(d, labelText);
      const pad = " ".repeat(Math.max(0, labelW - visibleWidth(labelText)));
      const descW = Math.max(0, w - 3 - labelW - 2);
      const desc = it.description ? dim(truncateToWidth(it.description, descW)) : "";
      out.push(closeEdge(axis + " " + label + pad + (desc ? "  " + desc : ""), w));
    }
    if (n) out.push(closeEdge(dim(RAIL.line), w));

    out.push(closeEdge(hintLine(["↑↓ move", "enter pick", "esc back out"], w), w));
    return out;
  }
}

export function openPicker(opts: {
  tui: TUI;
  title: string;
  items?: SelectItem[];
  above: { setOverlay(o: Overlay | null): void };
  onPick: (item: SelectItem) => void;
  onClose: () => void;
  // flat: minimal-chrome dropdown style (no title bar, footer rule) — used for the model picker.
  // currentValue: which item.value to label "current" in that style.
  flat?: boolean;
  currentValue?: string;
}) {
  const picker = new Picker(opts.title, opts.items ?? [], { flat: opts.flat, currentValue: opts.currentValue });
  picker.loading = opts.items === undefined;
  let open = true;
  openCount++;

  const close = () => {
    if (!open) return;
    open = false;
    openCount--;
    opts.above.setOverlay(null);
    opts.onClose();
    opts.tui.requestRender(CFG.scrolling === "app");
  };

  picker.onPick = (item) => {
    close();
    opts.onPick(item);
  };
  picker.onClose = close;

  opts.above.setOverlay(picker);
  opts.tui.requestRender(CFG.scrolling === "app");

  return {
    setItems(items: SelectItem[]) {
      if (!open) return;
      picker.setItems(items);
      opts.tui.requestRender();
    },
    fail(text: string) {
      if (!open) return;
      picker.loading = false;
      picker.error = text;
      opts.tui.requestRender();
    },
    close,
  };
}
