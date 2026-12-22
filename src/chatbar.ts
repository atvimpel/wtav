import { truncateToWidth, visibleWidth, type Component } from "@earendil-works/pi-tui";
import { CFG, darkPalette, terminalInk } from "./theme.ts";
import { RAIL } from "./layout.ts";

export interface ChatBarSeg {
  p: number;
  t: string;
  k?: string;
}

// ---- ANSI helpers: palette values are terminal slots (see theme.ts) ----
const ink = terminalInk;
const dimInk = () => ink(darkPalette().dim);
const quoteInk = () => ink(darkPalette().quote || darkPalette().dim);
const accentInk = () => ink(darkPalette().accent);
const errorInk = () => ink(darkPalette().error);
const textInk = () => ink(darkPalette().text);
const stripAnsi = (s: string) => String(s ?? "").replace(/\x1b\[[0-9;]*m/g, "");
// the width in terminal cells, not characters: a CJK character or an emoji takes two cells
const visLen = (s: string) => visibleWidth(stripAnsi(s));

function clipAnsi(s: string, w: number): string {
  s = String(s ?? "");
  if (w <= 0) return "";
  let out = "", vis = 0, i = 0, esc = false;
  while (i < s.length) {
    if (s[i] === "\x1b" && s[i + 1] === "[") {
      const m = /^(\x1b\[[0-9;]*m)/.exec(s.slice(i));
      if (m) { out += m[0]; i += m[0].length; esc = true; continue; }
    }
    const ch = String.fromCodePoint(s.codePointAt(i) || 0);
    const cw = visibleWidth(ch);
    // a character that would not fit is dropped whole, so a wide one never overflows the row
    if (vis + cw > w) break;
    out += ch; vis += cw; i += ch.length;
  }
  return esc ? out + "\x1b[0m" : out;
}

// ---- pure pieces (patch ocBarRightText, split for testability) ----

export function chatBarTokenCount(len: number): number {
  return Math.max(1, Math.round(len / 4));
}
export function chatBarTokenText(len: number): string {
  const tok = chatBarTokenCount(len);
  return `≈${tok >= 1000 ? (tok / 1000).toFixed(1) + "k" : String(tok)} tok`;
}

export function chatBarCounter(len: number): { text: string; over: boolean } {
  if (!CFG.inputCounter || len <= 0) return { text: "", over: false };
  const budget = CFG.inputBudget || 0;
  const showBudget = !!budget && len >= budget * 0.6;
  const over = !!budget && len > budget;
  return { text: showBudget ? `${len}/${budget}` : String(len), over };
}

export function chatBarOverflow(text: string, contentWidth: number): string {
  if (!CFG.multiLineIndicator || !text) return "";
  const lineEst = Math.max(1, Math.ceil(text.length / Math.max(1, contentWidth - 4)));
  const hidden = lineEst - 1;
  return hidden > 0 ? `+${hidden} more` : "";
}
export function chatBarHiddenLines(text: string, contentWidth: number): number {
  const over = chatBarOverflow(text, contentWidth);
  if (!over) return 0;
  const m = /\+(\d+) more/.exec(over);
  return m ? Number(m[1]) : 0;
}

export interface ChatBarRightOpts {
  text: string;
  hidden: number;
  imageCount: number;
  width: number;
  now?: number;
  pasteFlashAt?: number;
  pasteChars?: number;
}

export function chatBarRightText(o: ChatBarRightOpts): string {
  const dimFn = quoteInk();
  const err = errorInk();
  const parts: string[] = [];
  const len = o.text.length;
  const counter = chatBarCounter(len);
  if (counter.text) parts.push(counter.over ? err(counter.text) : dimFn(counter.text));
  if (CFG.tokenEstimate && len > 0) parts.push(dimFn(chatBarTokenText(len)));
  if (o.imageCount > 0) parts.unshift(accentInk()(`img ×${o.imageCount}`));
  if (CFG.multiLineIndicator && o.hidden > 0) parts.push(dimFn(`+${o.hidden} more`));
  const now = o.now ?? Date.now();
  const flashAt = o.pasteFlashAt ?? 0;
  const timeout = CFG.pasteTimeout || 2000;
  if (CFG.pasteIndicator && now - flashAt < timeout) {
    const secs = Math.ceil((timeout - (now - flashAt)) / 1000);
    if (secs > 0) parts.push(dimFn(`📋 +${o.pasteChars ?? 0}c`));
  }
  const joined = parts.length ? parts.join(dimFn(" · ")) : "";
  return joined ? clipAnsi(joined, Math.max(0, o.width - 2)) : "";
}

export function chatBarCmdPrefix(text: string): string {
  if (!CFG.cmdPrefix || !text) return "";
  const accent = accentInk();
  if (text.startsWith("/")) return accent("⌘ ");
  if (text.startsWith("?")) return accent("? ");
  return "";
}
export function chatBarPrefix(raw: string | null | undefined): string {
  return String(raw == null ? "" : raw);
}

// ---- placeholder (patch ocPlaceholder) ----
let yapOffset = Math.floor(Math.random() * 1000);
export function __setYapOffset(n: number) { yapOffset = n; }

export function chatBarPlaceholder(maxw: number, now = Date.now()): string {
  const list = CFG.yaps || [];
  if (!list.length || maxw < 6) return "";
  let t = list[(yapOffset + Math.floor(now / 20000)) % list.length];
  if (t.length > maxw) t = t.slice(0, Math.max(0, maxw - 1)) + "…";
  return dimInk()(t);
}

export function chatBarHint(maxw: number): string {
  const hint = "type / for commands, i'm all ears";
  if (maxw < hint.length + 2) return "";
  return dimInk()(hint);
}

// ---- attachment chips (patch ocAttachmentChips) ----
export function attachmentChips(names: string[], width: number): string[] {
  if (!names.length) return [];
  const accent = accentInk();
  const dimFn = quoteInk();
  const max = Math.max(1, Number(width) || 80);
  const clean = names.map((x) => String(x || "image").replace(/[\r\n]/g, ""));
  const chips = clean.map((n, k) => `[${k + 1} ▧ ${n}]`);
  // as many chips as fit, then "+N" for the rest
  let shown: string[] = [];
  for (const c of chips) {
    const rest = chips.length - shown.length - 1;
    const tail = rest > 0 ? ` +${rest}` : "";
    if (visLen("  " + [...shown, c].join(" ") + tail) > max) break;
    shown.push(c);
  }
  if (!shown.length) {
    const room = Math.max(4, max - 14);
    shown = [`[1 ▧ ${clean[0].slice(0, room)}…]`];
  }
  const left = chips.length - shown.length;
  let line = "  " + shown.join(" ") + (left > 0 ? ` +${left}` : "");
  const hint = "  /image drop <n> · /image clear";
  const tail = visLen(line) + visLen(hint) <= max ? hint : "";
  return [truncateToWidth(accent(line) + dimFn(tail), max)];
}

// ---- queued messages (shown above the composer while a reply is going) ----
export interface QueuedLine {
  id: string;
  text: string;
  inject?: boolean;
}

// the messages waiting their turn while a reply is running: the first one carries
// the hint that ctrl+enter slips it into the reply that is going right now
export class QueueBar implements Component {
  items: QueuedLine[] = [];

  render(width: number): string[] {
    const items = this.items;
    if (!items.length) return [];
    const accent = accentInk(), dimm = dimInk();
    const out: string[] = [];
    const max = Math.max(1, Number(width) || 80);

    for (let i = 0; i < Math.min(items.length, 3); i++) {
      const it = items[i];
      const one = String(it.text || "").replace(/\s+/g, " ").trim();
      const head = i === 0 ? accent("  ⏎ queued ") : dimm("    queued ");
      if (i > 0) { out.push(clipAnsi(head + one, max)); continue; }
      const hint = dimm(it.inject ? "slipping it into the reply…" : "ctrl+↵ to jump the queue");
      const room = max - visLen(hint) - 2;
      out.push(joinLeftRight(clipAnsi(head + one, Math.max(12, room)), hint, max));
    }
    if (items.length > 3) out.push(truncateToWidth(dimm(`    +${items.length - 3} more waiting, patience`), max));
    return out;
  }

  invalidate() {}
}

// ---- session ids (patch ocShortIds) ----
export function chatBarShortIds(t: unknown): unknown {
  return typeof t === "string"
    ? t.replace(/\b([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi, "$1")
    : t;
}

// ---- bar segs (patch footer group) ----
export interface ChatBarSegInput {
  agent?: string | null;
  connection?: string | null;
  ctxText?: string | null;
  tokText?: string | null;
  costText?: string | null;
  model?: string | null;
  session?: string | null;
  think?: string | null;
  fast?: string | null;
  done?: string | null;
  verbose?: string | null;
  reasoning?: string | null;
  deliver?: string | null;
}

export function chatBarSegs(input: ChatBarSegInput): { top: ChatBarSeg[]; bottom: ChatBarSeg[]; all: ChatBarSeg[] } {
  const segs: ChatBarSeg[] = [
    { p: 0, t: input.agent ?? "" },
    { p: 0.1, t: input.connection ?? "" },
    { p: 1, t: input.ctxText ?? "" },
    { p: 1.2, t: input.tokText ?? "" },
    { p: 1.4, t: input.costText ?? "" },
    { p: 2, t: input.model ?? "" },
    { p: 2.5, t: input.session ?? "", k: "session" },
    { p: 3, t: input.think ?? "" },
    { p: 4, t: input.fast ?? "" },
    { p: 5, t: input.done ?? "" },
    { p: 7, t: input.verbose ?? "" },
    { p: 8, t: input.reasoning ?? "" },
    { p: 9, t: input.deliver ?? "" },
  ].filter((x) => x.t);
  const barTop = [0, 0.1, 1];
  const barBottomSkip = [1.2, 1.4, 2];
  return {
    top: segs.filter((x) => barTop.includes(x.p)),
    bottom: segs.filter((x) => !barTop.includes(x.p) && barBottomSkip.indexOf(x.p) === -1),
    all: segs,
  };
}

// ---- border rules (patch rule() + ocBottomExact()) ----
type EdgeFn = (t: string) => string;
function infoInk(value: string): string {
  return quoteInk()(stripAnsi(value));
}
function renderSeg(x: ChatBarSeg): string {
  if (x.t.includes("\x1b[38;2;")) return x.t;
  return x.p >= 2 ? infoInk(x.t) : textInk()(x.t);
}
function shed(segs: ChatBarSeg[]): ChatBarSeg[] {
  const out = [...segs];
  if (out.length <= 1) return out;
  let idx = 0;
  for (let i = 1; i < out.length; i++) if (out[i].p >= out[idx].p) idx = i;
  out.splice(idx, 1);
  return out;
}
function segsWidth(segs: ChatBarSeg[]): number {
  return segs.reduce((n, x) => n + visLen(x.t), 0) + 3 * Math.max(0, segs.length - 1);
}

export function chatBarRule(
  side: "top" | "bottom",
  width: number,
  segs: ChatBarSeg[],
  right: string,
  edge: EdgeFn,
  scrollLabel = "",
): string {
  const l = side === "top" ? "┌" : "└";
  const r = side === "top" ? "┐" : "┘";
  const inner = Math.max(0, width - 2);
  if (scrollLabel) {
    const label = `─── ${scrollLabel} `;
    return edge(l + label + "─".repeat(Math.max(0, inner - visLen(label))) + r);
  }
  const rightW = right ? visLen(right) : 0;
  let kept = [...segs];
  const total = () => segsWidth(kept);
  while (kept.length > 1 && total() + 5 + rightW > width) kept = shed(kept);
  if (!kept.length || total() + 5 + rightW > width) {
    if (right) {
      const bare = clipAnsi(right, Math.max(0, width - 8));
      return edge(l + "─ " + bare + " " + "─".repeat(Math.max(0, width - visLen(bare) - 5)) + r);
    }
    return edge(l + "─".repeat(inner) + r);
  }
  let out = edge(l + "─ ");
  kept.forEach((x, i) => {
    if (i) out += edge(" · ");
    out += renderSeg(x);
  });
  if (right) {
    const bare = clipAnsi(right, Math.max(0, width - total() - 8));
    return out + edge(" " + "─".repeat(Math.max(0, width - total() - visLen(bare) - 6))) + bare + edge(" " + r);
  }
  return out + edge(" " + "─".repeat(Math.max(0, width - total() - 5)) + r);
}

export function chatBarBottomRule(width: number, segs: ChatBarSeg[], right: string, edge: EdgeFn): string {
  let kept = [...segs];
  let bare = right ? clipAnsi(right, Math.max(0, width - 8)) : "";
  const sw = () => segsWidth(kept);
  const fixed = () => (kept.length ? 3 + sw() + 1 : 1) + (bare ? visLen(bare) + 1 : 0) + 1;
  while (width - fixed() < 1 && (kept.length || bare)) {
    if (kept.length > 1) kept = shed(kept);
    else if (kept.length === 1) kept = [];
    else bare = "";
  }
  const dashes = "─".repeat(Math.max(0, width - fixed()));
  const corner = RAIL.last.slice(0, 1);
  let out = edge(kept.length ? RAIL.last + " " : corner);
  kept.forEach((x, i) => {
    if (i) out += edge(" · ");
    out += renderSeg(x);
  });
  out += edge((kept.length ? " " : "") + dashes);
  if (bare) { out += bare; out += edge(" "); }
  return out + edge("┘");
}

export function chatBarRules(
  width: number,
  top: ChatBarSeg[],
  bottom: ChatBarSeg[],
  right: string,
  edge: EdgeFn,
): { top: string; bottom: string } {
  return {
    top: chatBarRule("top", width, top, "", edge),
    bottom: chatBarBottomRule(width, bottom, right, edge),
  };
}

// ---- border colour (patch group "chat bar border") ----
export function chatBarBorderColor(busy: boolean): (s: string) => string {
  if (!busy) return (s: string) => `\x1b[2m${s}\x1b[22m`;
  return accentInk();
}

// ---- rendered components ----
export interface ChatBarState {
  getText: () => string;
  getBottomSegs: () => ChatBarSeg[];
  getImages: () => string[];
}

export class ChatBarChips implements Component {
  private state: ChatBarState;
  constructor(state: ChatBarState) { this.state = state; }
  render(width: number): string[] {
    return attachmentChips(this.state.getImages(), width);
  }
  invalidate() {}
}

function joinLeftRight(left: string, right: string, width: number): string {
  if (!left) return right ? clipAnsi(right, width) : "";
  if (!right) return clipAnsi(left, width);
  const gap = Math.max(1, width - visLen(left) - visLen(right));
  return clipAnsi(left + " ".repeat(gap) + right, width);
}

export class ChatBar implements Component {
  private state: ChatBarState;
  private lastLen = 0;
  private pasteFlashAt = 0;
  private pasteChars = 0;
  constructor(state: ChatBarState) { this.state = state; }

  notePaste(chars: number, now = Date.now()): void {
    if (!CFG.pasteIndicator) return;
    if (chars > 50) { this.pasteFlashAt = now; this.pasteChars = chars; }
  }

  render(width: number): string[] {
    const text = this.state.getText() ?? "";
    const delta = text.length - this.lastLen;
    if (delta > 0) this.notePaste(delta);
    this.lastLen = text.length;

    const now = Date.now();
    const images = this.state.getImages();
    const hidden = chatBarHiddenLines(text, width);
    const right = chatBarRightText({
      text, hidden, imageCount: images.length, width, now,
      pasteFlashAt: this.pasteFlashAt, pasteChars: this.pasteChars,
    });

    if (!text) {
      const hint = chatBarHint(width);
      let segs = [...this.state.getBottomSegs()];
      const segsText = () => segs.map((x) => renderSeg(x)).join(quoteInk()(" · "));
      const total = () => visLen(hint) + (hint && segs.length ? 3 : 0) + visLen(segsText()) + (right ? 1 + visLen(right) : 0);
      while (segs.length > 1 && total() > width) segs = shed(segs);
      if (segs.length === 1 && total() > width) segs = [];
      let left = hint;
      const st = segsText();
      if (st) left = left ? left + quoteInk()(" · ") + st : st;
      if (!left && !right) return [];
      return [joinLeftRight(left, right, width)];
    }

    let segs = [...this.state.getBottomSegs()];
    const leftOf = () => segs.map((x) => renderSeg(x)).join(quoteInk()(" · "));
    while (segs.length > 1 && visLen(leftOf()) + (right ? 1 + visLen(right) : 0) > width) {
      segs = shed(segs);
    }
    let left = leftOf();
    if (visLen(left) + (right ? 1 + visLen(right) : 0) > width) {
      left = clipAnsi(left, Math.max(0, width - (right ? visLen(right) + 1 : 0)));
    }
    if (!left && !right) return [];
    return [joinLeftRight(left, right, width)];
  }
  invalidate() {}
}

