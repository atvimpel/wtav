import {
  truncateToWidth,
  type SelectItem,
} from "@earendil-works/pi-tui";
import { closeEdge, type Overlay } from "./composer.ts";
import { cyan, bold, dim } from "./style.ts";
import { RAIL } from "./layout.ts";
import { animClock, animMs, hotStops, chargedStops } from "./theme.ts";

export type SlideMode = "full" | "fast";
export const MOTION: SlideMode = "full";

const SHIMMER_MS = 90;

// hypercode unlocks after a real hold on right at the top normal stop:
// it has to last HOLD_MS, with at least HOLD_MIN_PRESSES presses in one unbroken run
const HOLD_MS = 900;
const HOLD_MIN_PRESSES = 8;
// the terminal waits a moment before it starts auto-repeating, so the first gap can be long
const HOLD_FIRST_GAP_MS = 700;
// once repeating, presses come fast; a gap longer than this means separate taps, not a hold
const HOLD_REPEAT_GAP_MS = 80;
// no key for this long ends the hold, and the bar drains away
const HOLD_STALE_MS = 200;
const HOLD_BAR_CELLS = 14;

// compass scale: fixed width, one column per stop position, never moves
const SCALE_W = 62;
// below this width the compass scale can't fit, so the slider becomes a plain list like the other pickers
const WIDE_MIN_W = SCALE_W + 2;
// below this the combined panel lists options one per line, and up/down move the highlight
const NARROW_W = 60;
const STOPS = [1, 15, 29, 43, 57];

const rgb = (s: string, c: [number, number, number]) => `\x1b[38;2;${c[0]};${c[1]};${c[2]}m${s}\x1b[39m`;

export function hotAt(t: number): [number, number, number] {
  const HOT = hotStops();
  const n = HOT.length;
  const x = ((t % 1) + 1) % 1 * n;
  const i = Math.floor(x);
  const f = x - i;
  const a = HOT[i % n];
  const b = HOT[(i + 1) % n];
  return [
    Math.round(a[0] + (b[0] - a[0]) * f),
    Math.round(a[1] + (b[1] - a[1]) * f),
    Math.round(a[2] + (b[2] - a[2]) * f),
  ];
}

// hypercode palette: charged mint to lime, easing back and forth so it pulses rather than cycles

export function chargedAt(t: number): [number, number, number] {
  const x = ((t % 1) + 1) % 1;
  const k = x < 0.5 ? x * 2 : (1 - x) * 2;
  const CHARGED = chargedStops();
  const a = CHARGED[0];
  const b = CHARGED[1];
  return [
    Math.round(a[0] + (b[0] - a[0]) * k),
    Math.round(a[1] + (b[1] - a[1]) * k),
    Math.round(a[2] + (b[2] - a[2]) * k),
  ];
}

function shimmerLabel(label: string): string {
  const phase = (animClock() / 900) % 1;
  const chars = Array.from(label);
  return bold(chars.map((ch, k) => rgb(ch, chargedAt(phase - k * 0.06))).join(""));
}

function clamp01(p: unknown): number {
  const n = Number(p);
  if (!Number.isFinite(n)) return 0;
  return Math.min(1, Math.max(0, n));
}

export function pctFromIndex(index: number, count: number): number {
  const n = Number(count) || 0;
  if (n <= 1) return 0;
  const idx = Math.max(0, Math.min(n - 1, Math.round(Number(index) || 0)));
  return idx / (n - 1);
}

export function indexFromPct(pct: number, count: number): number {
  const n = Number(count) || 0;
  if (n <= 1) return 0;
  const p = clamp01(pct);
  return Math.max(0, Math.min(n - 1, Math.round(p * (n - 1))));
}

export function detentTargetIndex(currentIndex: number, ptrPct: number, count: number): number {
  const n = Number(count) || 0;
  if (n <= 1) return 0;
  const p = clamp01(ptrPct);
  if (typeof currentIndex !== "number" || currentIndex < 0 || currentIndex >= n) {
    return indexFromPct(p, n);
  }
  const step = 1 / (n - 1);
  const forwardThreshold = 1 / 3;
  let idx = currentIndex;
  const curCenter = idx * step;
  if (p >= curCenter) {
    while (idx < n - 1 && p >= (idx + forwardThreshold) * step - 1e-9) {
      idx += 1;
    }
  } else {
    while (idx > 0 && p <= (idx - forwardThreshold) * step + 1e-9) {
      idx -= 1;
    }
  }
  return idx;
}

interface HoldRun {
  start: number;
  last: number;
  count: number;
}

// effort slider: left/right step the stops. the top normal stop leads to hypercode,
// which only a real hold on right unlocks
export class EffortSlider implements Overlay {
  private labels: string[];
  private subs: string[];
  private values: number[];
  private count: number;
  private official: number;
  private ptr: number;
  private detent: number;
  private level: number;
  private redraw?: () => void;
  private timer: ReturnType<typeof setInterval> | null = null;
  // hypercode stays locked until a hold on right unlocks it; its stop stays on the scale
  private unlocked = false;
  private run: HoldRun | null = null;

  onPick?: (value: number) => void;
  onClose?: () => void;

  constructor(opts: {
    items: SelectItem[];
    current: number;
    onPick: (value: number) => void;
    onClose: () => void;
    redraw?: () => void;
  }) {
    this.labels = opts.items.map((i) => i.label);
    this.subs = opts.items.map((i) => i.description ?? "");
    this.values = opts.items.map((i) => Number(i.value));
    this.count = this.labels.length;
    const at = this.values.indexOf(opts.current);
    this.official = at >= 0 ? at : 0;
    this.ptr = pctFromIndex(this.official, this.count);
    this.detent = this.official;
    this.level = this.official;
    this.onPick = opts.onPick;
    this.onClose = opts.onClose;
    this.redraw = opts.redraw;
    this.unlocked = this.official === this.hyperIndex();
    this.syncShimmer();
  }

  // shown only where a hold on right would unlock hypercode
  private holdHint(): boolean {
    const h = this.hyperIndex();
    return h > 0 && !this.unlocked && this.level === h - 1;
  }

  private hyperIndex(): number {
    return this.labels.findIndex((l) => /hyper/i.test(l));
  }

  // the highest stop the user can reach right now
  private maxStop(): number {
    const h = this.hyperIndex();
    return this.unlocked || h < 0 ? this.count - 1 : Math.max(0, h - 1);
  }

  private isHot(i: number): boolean {
    return /hyper/i.test(this.labels[i] ?? "");
  }

  private holdLive(now: number): boolean {
    return !!this.run && now - this.run.last <= HOLD_STALE_MS;
  }

  // 0..1 while a hold is running, 0 otherwise
  private holdProgress(now: number): number {
    if (!this.run || !this.holdLive(now)) return 0;
    return Math.min(1, (now - this.run.start) / HOLD_MS);
  }

  // the timer keeps the screen moving while hypercode is the stop, or while a hold is running
  private syncShimmer(): void {
    const want = (this.isHot(this.level) || this.run !== null) && !!this.redraw;
    if (want && !this.timer) {
      this.timer = setInterval(() => this.tick(), animMs(SHIMMER_MS));
      (this.timer as any).unref?.();
    } else if (!want && this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  private tick(): void {
    if (this.run && !this.holdLive(Date.now())) {
      this.run = null;
      this.syncShimmer();
    }
    this.redraw?.();
  }

  stop(): void {
    if (this.timer) { clearInterval(this.timer); this.timer = null; }
  }

  // the stop the user is looking at, used when the panel commits
  selectedValue(): number {
    return this.values[this.level];
  }

  private track(): void {
    let nowIndex: number;
    if (MOTION === "fast") {
      nowIndex = this.detent >= 0 && this.detent < this.count
        ? detentTargetIndex(this.detent, this.ptr, this.count)
        : indexFromPct(this.ptr, this.count);
      if (detentTargetIndex(nowIndex, this.ptr, this.count) === nowIndex) {
        this.detent = nowIndex;
      } else if (this.ptr < pctFromIndex(nowIndex, this.count)) {
        this.detent = Math.max(0, nowIndex - 1);
      } else {
        this.detent = Math.min(this.count - 1, nowIndex + 1);
      }
    } else {
      nowIndex = indexFromPct(this.ptr, this.count);
    }
    this.level = nowIndex;
    this.syncShimmer();
  }

  private release(): number {
    if (MOTION === "fast") {
      const base = this.detent >= 0 && this.detent < this.count ? this.detent : this.official;
      return detentTargetIndex(base, this.ptr, this.count);
    }
    return indexFromPct(this.ptr, this.count);
  }

  handleInput(data: string) {
    if (data === "\x1b") { this.stop(); this.onClose?.(); return; }
    if (data === "\r" || data === "\n") {
      const value = this.values[this.release()];
      this.stop();
      this.onPick?.(value);
      return;
    }
    if (data === "\x1b[D" || data === "h") { this.leftPress(); return; }
    if (data === "\x1b[C" || data === "l") { this.rightPress(); return; }
  }

  // a right press that is not at the top normal stop just steps up
  // at the top, presses build a hold run: a gap longer than the allowed one starts a new run,
  // so separate taps never add up to a hold
  private rightPress(): void {
    const now = Date.now();
    const h = this.hyperIndex();
    const atTop = h > 0 && this.level === h - 1 && !this.unlocked;
    if (!atTop) {
      this.run = null;
      this.snapTo(this.level + 1);
      return;
    }
    const prev = this.run;
    const gap = prev ? now - prev.last : Infinity;
    const allowed = prev && prev.count === 1 ? HOLD_FIRST_GAP_MS : HOLD_REPEAT_GAP_MS;
    const run: HoldRun = prev && gap <= allowed
      ? { start: prev.start, last: now, count: prev.count + 1 }
      : { start: now, last: now, count: 1 };
    this.run = run;
    if (run.count >= HOLD_MIN_PRESSES && now - run.start >= HOLD_MS) {
      this.unlocked = true;
      this.run = null;
      this.snapTo(h);
      return;
    }
    this.syncShimmer();
  }

  // left steps down, and stepping off hypercode locks it again
  private leftPress(): void {
    const h = this.hyperIndex();
    this.run = null;
    if (this.unlocked && this.level === h) this.unlocked = false;
    this.snapTo(this.level - 1);
  }

  private snapTo(i: number): void {
    const n = Math.max(0, Math.min(this.maxStop(), i));
    this.level = n;
    this.ptr = pctFromIndex(n, this.count);
    this.detent = n;
    this.syncShimmer();
  }

  // the effort options: one row when wide (like the bolt picker), one per line when narrow
  rowLines(width: number, focused: boolean): string[] {
    const narrow = width < NARROW_W;
    const out: string[] = [];
    const cells: string[] = [];
    this.labels.forEach((name, i) => {
      if (this.isHot(i) && !this.unlocked && i !== this.level) return;
      const sel = i === this.level;
      const glyph = sel ? cyan(RAIL.nodeNow) : dim(RAIL.nodeOpen);
      const text = this.isHot(i) && sel ? shimmerLabel(name)
        : sel && focused ? bold(cyan(name))
        : sel ? cyan(name) : dim(name);
      const saved = i === this.official ? dim(" (current)") : "";
      cells.push(`${glyph} ${text}${saved}`);
    });
    if (narrow) {
      for (const c of cells) out.push(closeEdge(` ${RAIL.line}  ${c}`, width));
    } else {
      out.push(closeEdge(` ${RAIL.line}  ${cells.join("   ")}`, width));
    }
    out.push(closeEdge(` ${RAIL.line}  ${dim(this.subs[this.level] ?? "")}`, width));
    // narrow: up/down move the highlight, so the hold is on down
    const key = narrow ? "↓" : "→";
    const hold = this.holdProgress(Date.now());
    if (hold > 0) out.push(closeEdge(` ${RAIL.line}  ${this.holdBar(hold, key)}`, width));
    else if (this.holdHint()) out.push(closeEdge(` ${RAIL.line}  ${cyan(`hold ${key} for hypercode, go on...`)}`, width));
    return out;
  }

  render(width: number): string[] {
    if (width < WIDE_MIN_W) return this.renderList(width);
    const level = this.level;
    const out: string[] = [];
    out.push(closeEdge(` ${RAIL.start} ${dim("effort")}`, width));
    out.push(closeEdge(this.levelAbove(), width));
    out.push(closeEdge(this.ruleRow(), width));
    out.push(closeEdge(this.labelRow(), width));
    out.push(closeEdge(` ${RAIL.line}  ${dim(this.subs[level] ?? "")}`, width));
    const hold = this.holdProgress(Date.now());
    if (hold > 0) out.push(closeEdge(` ${RAIL.line}  ${this.holdBar(hold)}`, width));
    else if (this.holdHint()) out.push(closeEdge(` ${RAIL.line}  ${cyan("hold → for hypercode, go on...")}`, width));
    out.push(closeEdge(` ${RAIL.last} ${dim("←→ nudge · enter lock it in · esc nevermind")}`, width));
    return out;
  }

  // the hold progress bar, filling while the key is held
  private holdBar(p: number, key = "→"): string {
    const filled = Math.round(p * HOLD_BAR_CELLS);
    const bar = "█".repeat(filled) + "░".repeat(HOLD_BAR_CELLS - filled);
    return cyan(`hold ${key} [${bar}]`) + dim(p < 1 ? " keep going" : " unlocking");
  }

  // narrow terminals: a stock list, one row per level, with a tick on the saved level
  private renderList(width: number): string[] {
    const out: string[] = [];
    out.push(closeEdge(` ${RAIL.start} ${dim(`effort  ${this.level + 1}/${this.count}`)}`, width));
    this.labels.forEach((name, i) => {
      const sel = i === this.level;
      const lead = sel ? cyan(RAIL.node + "─") : dim(RAIL.branch);
      const glyph = sel ? cyan(RAIL.nodeNow) : dim(RAIL.nodeOpen);
      const tick = i === this.official ? cyan(" ✓") : "";
      out.push(closeEdge(` ${lead} ${glyph} ${this.styleLabel(name, i)}${tick}`, width));
    });
    out.push(closeEdge(` ${RAIL.line}  ${dim(this.subs[this.level] ?? "")}`, width));
    out.push(closeEdge(` ${RAIL.last} ${dim("←→ nudge · enter lock it in · esc nevermind")}`, width));
    return out;
  }

  // word centred over the needle; hypercode warns about usage instead of "current"
  private levelAbove(): string {
    const isHyper = this.level === this.hyperIndex();
    const word = isHyper ? "uses more budget" : "you are here";
    const start = Math.max(0, STOPS[this.level] - Math.floor(word.length / 2));
    const text = isHyper ? shimmerLabel(word) : word;
    return " ".repeat(start) + text;
  }

  private ruleRow(): string {
    const first = STOPS[0];
    const last = STOPS[STOPS.length - 1];
    const needle = STOPS[this.level];
    let s = "";
    // the track is a row of nodes: the current level is the filled one, the rest hollow
    for (let c = 0; c < SCALE_W; c++) {
      if (c === needle) s += cyan(RAIL.nodeNow);
      else if (STOPS.includes(c)) {
        const i = STOPS.indexOf(c);
        // the locked hypercode stop is hidden, so it gets no node: a node without a label
        // would look like a stop the user can reach
        if (this.isHot(i) && !this.unlocked && i !== this.level) s += dim("─");
        else s += dim(RAIL.nodeOpen);
      }
      else if (c >= first && c <= last) s += dim("─");
      else s += " ";
    }
    return s;
  }

  private labelRow(): string {
    let s = "";
    let col = 0;
    this.labels.forEach((name, i) => {
      if (this.isHot(i) && !this.unlocked && i !== this.level) return;
      const start = STOPS[i] - Math.floor(name.length / 2);
      s += " ".repeat(Math.max(0, start - col)) + this.styleLabel(name, i);
      col = start + name.length;
    });
    return s;
  }

  private styleLabel(text: string, i: number): string {
    if (i === this.level) return this.isHot(i) ? shimmerLabel(text) : bold(cyan(text));
    return i < this.level ? cyan(text) : dim(text);
  }
}

export interface EffortBoltResult {
  effort: number;
  bolt: string;
}

// effort and bolt in one overlay. wide: up/down switch menus, left/right move inside one.
// small screens: up/down move the highlight inside the focused menu, tab switches menus.
// enter commits both, esc drops the changes
export class EffortBoltPanel implements Overlay {
  private slider: EffortSlider;
  private bolt: SelectItem[];
  private boltIndex: number;
  private boltSaved: number;
  private focus: "effort" | "bolt";
  private width = 80;

  onPick?: (r: EffortBoltResult) => void;
  onClose?: () => void;

  constructor(opts: {
    effort: SelectItem[];
    effortCurrent: number;
    bolt: SelectItem[];
    boltCurrent: string;
    focus?: "effort" | "bolt";
    onPick: (r: EffortBoltResult) => void;
    onClose: () => void;
    redraw?: () => void;
  }) {
    this.bolt = opts.bolt;
    this.boltSaved = Math.max(0, opts.bolt.findIndex((i) => i.value === opts.boltCurrent));
    this.boltIndex = this.boltSaved;
    this.focus = opts.focus ?? "effort";
    this.onPick = opts.onPick;
    this.onClose = opts.onClose;
    this.slider = new EffortSlider({
      items: opts.effort,
      current: opts.effortCurrent,
      onPick: () => {},
      onClose: () => {},
      redraw: opts.redraw,
    });
  }

  private close(): void {
    this.slider.stop();
    this.onClose?.();
  }

  private toggleFocus(): void {
    this.focus = this.focus === "effort" ? "bolt" : "effort";
  }

  handleInput(data: string) {
    if (data === "\x1b") { this.close(); return; }
    if (data === "\r" || data === "\n") {
      const result: EffortBoltResult = {
        effort: this.slider.selectedValue(),
        bolt: String(this.bolt[this.boltIndex]?.value ?? ""),
      };
      this.slider.stop();
      this.onPick?.(result);
      return;
    }
    if (data === "\t") { this.toggleFocus(); return; }

    const up = data === "\x1b[A" || data === "k";
    const down = data === "\x1b[B" || data === "j";
    if (up || down) {
      if (this.width < NARROW_W) {
        // small screen: the arrows move the highlight, up is toward the lower end
        if (this.focus === "effort") this.slider.handleInput(up ? "\x1b[D" : "\x1b[C");
        else this.moveBolt(up ? -1 : 1);
      } else {
        this.toggleFocus();
      }
      return;
    }

    if (this.focus === "effort") { this.slider.handleInput(data); return; }
    if (data === "\x1b[D" || data === "h") this.moveBolt(-1);
    else if (data === "\x1b[C" || data === "l") this.moveBolt(1);
  }

  private moveBolt(d: number): void {
    const n = this.bolt.length;
    if (!n) return;
    this.boltIndex = Math.max(0, Math.min(n - 1, this.boltIndex + d));
  }

  render(width: number): string[] {
    this.width = width;
    const narrow = width < NARROW_W;
    const out: string[] = [];
    const effortOn = this.focus === "effort";
    out.push(closeEdge(` ${RAIL.start} ${bold(cyan("tuning"))}`, width));
    out.push(closeEdge(` ${RAIL.line}`, width));
    out.push(closeEdge(` ${RAIL.start} ${this.heading("thinking", effortOn)}`, width));
    out.push(...this.slider.rowLines(width, effortOn));

    const boltOn = this.focus === "bolt";
    out.push(closeEdge(` ${RAIL.line}`, width));
    out.push(closeEdge(` ${RAIL.start} ${this.heading("speed", boltOn)}`, width));
    const items = this.bolt.map((it, i) => {
      const sel = i === this.boltIndex;
      const glyph = sel ? cyan(RAIL.nodeNow) : dim(RAIL.nodeOpen);
      const name = sel && boltOn ? bold(cyan(it.label)) : sel ? cyan(it.label) : dim(it.label);
      const saved = i === this.boltSaved ? dim(" (current)") : "";
      return `${glyph} ${name}${saved}`;
    });
    if (narrow) {
      for (const c of items) out.push(closeEdge(` ${RAIL.line}  ${c}`, width));
    } else {
      out.push(closeEdge(` ${RAIL.line}  ${items.join("   ")}`, width));
    }
    const desc = this.bolt[this.boltIndex]?.description ?? "";
    if (desc) out.push(closeEdge(` ${RAIL.line}  ${dim(desc)}`, width));

    const hint = narrow
      ? "↑↓ move · tab switch menu · enter lock it in · esc nevermind"
      : "←→ nudge · ↑↓ switch menu · enter lock it in · esc nevermind";
    out.push(closeEdge(` ${RAIL.last} ${dim(hint)}`, width));
    return out;
  }

  private heading(label: string, on: boolean): string {
    return on ? bold(cyan(label)) : dim(label);
  }
}

export interface ModePick {
  mode: string;
  style: string;
}

// /behave in the shape of the tuning panel: one rail, a block per setting.
// wide: ←→ nudge inside one block, ↑↓ switch blocks. small screens: ↑↓ move, tab switches.
// enter commits both, esc drops the whole thing.
export class ModePanel implements Overlay {
  private width = 80;
  private focus: "mode" | "style";
  private saved: { mode: number; style: number };
  private index: { mode: number; style: number };
  private menus: Record<"mode" | "style", { title: string; items: SelectItem[] }>;

  onPick?: (r: ModePick) => void;
  onClose?: () => void;

  constructor(opts: {
    mode: SelectItem[];
    style: SelectItem[];
    modeCurrent: string;
    styleCurrent: string;
    focus?: "mode" | "style";
    onPick: (r: ModePick) => void;
    onClose: () => void;
  }) {
    this.menus = {
      mode: { title: "acting", items: opts.mode },
      style: { title: "reply", items: opts.style },
    };
    const at = (items: SelectItem[], v: string) => Math.max(0, items.findIndex((it) => it.value === v));
    this.saved = { mode: at(opts.mode, opts.modeCurrent), style: at(opts.style, opts.styleCurrent) };
    this.index = { ...this.saved };
    this.focus = opts.focus ?? "mode";
    this.onPick = opts.onPick;
    this.onClose = opts.onClose;
  }

  private move(menu: "mode" | "style", d: number): void {
    const n = this.menus[menu].items.length;
    if (!n) return;
    this.index[menu] = Math.max(0, Math.min(n - 1, this.index[menu] + d));
  }

  handleInput(data: string) {
    if (data === "\x1b") { this.onClose?.(); return; }
    if (data === "\r" || data === "\n") {
      this.onPick?.({
        mode: String(this.menus.mode.items[this.index.mode]?.value ?? ""),
        style: String(this.menus.style.items[this.index.style]?.value ?? ""),
      });
      return;
    }
    if (data === "\t") { this.focus = this.focus === "mode" ? "style" : "mode"; return; }
    const up = data === "\x1b[A" || data === "k";
    const down = data === "\x1b[B" || data === "j";
    if (up || down) {
      if (this.width < NARROW_W) this.move(this.focus, up ? -1 : 1);
      else this.focus = this.focus === "mode" ? "style" : "mode";
      return;
    }
    if (data === "\x1b[D" || data === "h") this.move(this.focus, -1);
    else if (data === "\x1b[C" || data === "l") this.move(this.focus, 1);
  }

  render(width: number): string[] {
    this.width = width;
    const narrow = width < NARROW_W;
    const out: string[] = [];
    out.push(closeEdge(` ${RAIL.start} ${bold(cyan("behave"))}`, width));
    out.push(closeEdge(` ${RAIL.line}`, width));
    for (const menu of ["mode", "style"] as const) {
      const on = this.focus === menu;
      const { title, items } = this.menus[menu];
      out.push(closeEdge(` ${RAIL.start} ${on ? bold(cyan(title)) : dim(title)}`, width));
      const rows = items.map((it, i) => {
        const sel = i === this.index[menu];
        const glyph = sel ? cyan(RAIL.nodeNow) : dim(RAIL.nodeOpen);
        const name = String(it.label ?? it.value);
        const text = sel && on ? bold(cyan(name)) : sel ? cyan(name) : dim(name);
        const saved = i === this.saved[menu] ? dim(" (current)") : "";
        return `${glyph} ${text}${saved}`;
      });
      if (narrow) for (const r of rows) out.push(closeEdge(` ${RAIL.line}  ${r}`, width));
      else out.push(closeEdge(` ${RAIL.line}  ${rows.join("   ")}`, width));
      const desc = items[this.index[menu]]?.description ?? "";
      if (desc) out.push(closeEdge(` ${RAIL.line}  ${dim(desc)}`, width));
      if (menu === "mode") out.push(closeEdge(` ${RAIL.line}`, width));
    }
    const hint = narrow
      ? "↑↓ move · tab switch menu · enter lock it in · esc nevermind"
      : "←→ nudge · ↑↓ switch menu · enter lock it in · esc nevermind";
    out.push(closeEdge(` ${RAIL.last} ${dim(hint)}`, width));
    return out;
  }
}
