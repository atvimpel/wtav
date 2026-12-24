
import { CFG, ocDurFine, ocTokFmt, ocUsd, ocAgo } from "./theme.ts";
import * as os from "node:os";
import * as path from "node:path";
import * as fs from "node:fs";
import { dim, red, green, yellow, cyan, bold, ocToolFamily } from "./diff.ts";
import { truncateToWidth } from "@earendil-works/pi-tui";
import { RAIL, RAIL_CHILD } from "./layout.ts";

export interface ReceiptCall { name: string; t0: number; t1: number | null; failed: boolean; }
export interface Receipt {
  ms: number; tools: number; failed: number;
  files: number; add: number; del: number;
  tok0: number | null; tok1: number | null; est: number;
  calls: ReceiptCall[]; cost0: number | null; cost1: number | null;
  model: string | null; msgCost: number | null;
  usage: { input: number | null; output: number | null } | null;
  t0: number;
}

export interface RunRecord {
  start: number; tools: number; failed: number;
  files: Set<string>; add: number; del: number;
  idleAt: number; calls: ReceiptCall[];
  cost0: number | null; tok0: number | null;
  receipted: boolean; replySeen: boolean; providerError: string | null;
}

export function newRun(sessCost: number | null, totalTokens: number | null): RunRecord {
  return {
    start: Date.now(), tools: 0, failed: 0, files: new Set(), add: 0, del: 0,
    idleAt: 0, calls: [], cost0: sessCost, tok0: totalTokens,
    receipted: false, replySeen: false, providerError: null,
  };
}

// ---- timeline: one coloured block per tool call, sized by duration; gaps = thinking ----
const TL_COLORS: Record<string, (s: string) => string> = { read: green, write: yellow, exec: cyan, web: cyan, other: dim, fail: red };
const TL_LABELS: Record<string, string> = { read: "read", write: "edit", exec: "exec", web: "web", other: "tool", fail: "failed" };

export function ocTimeline(rec: Receipt, cells: number): { text: string; fams: string[] } | null {
  const calls = (rec.calls || []).filter((c) => c && c.t0 != null);
  if (!calls.length || !(rec.ms >= 1500) || cells < 6) return null;
  const grid: (string | null)[] = new Array(cells).fill(null);
  const dt = rec.ms / cells;
  for (const c of calls) {
    const t1 = c.t1 == null ? rec.t0 + rec.ms : c.t1;
    let s = Math.floor((c.t0 - rec.t0) / dt), e = Math.ceil((t1 - rec.t0) / dt) - 1;
    s = Math.max(0, Math.min(cells - 1, s));
    e = Math.max(s, Math.min(cells - 1, e));
    const fam = c.failed ? "fail" : ocToolFamily(c.name);
    for (let i = s; i <= e; i++) if (grid[i] !== "fail") grid[i] = fam;
  }
  const seen: string[] = [];
  let out = "";
  for (const g of grid) {
    if (!g) { out += dim("─"); continue; }
    if (!seen.includes(g)) seen.push(g);
    out += (TL_COLORS[g] || dim)("━");
  }
  return { text: out, fams: seen };
}

export function ocReceiptTokens(rec: Receipt, totalTokens: number | null): string {
  const end = rec.tok1 != null ? rec.tok1 : totalTokens;
  if (rec.tok0 != null && end != null && end > rec.tok0) return "+" + ocTokFmt(end - rec.tok0) + " tokens";
  return rec.est ? "~" + ocTokFmt(rec.est) + " tokens" : "";
}

export function ocReceiptVia(rec: Receipt, sessModel: string): { via: string; cost: string } {
  const mode = CFG.receiptVia || "auto";
  const out = { via: "", cost: "" };
  if (mode !== "never" && rec.model) {
    const full = String(rec.model).toLowerCase();
    const shown = String(rec.model).replace(/^.*[.:\\/]/, "");
    const cur = String(sessModel || "").toLowerCase();
    const same = cur && (cur === full || cur === shown.toLowerCase() || cur.endsWith("/" + shown.toLowerCase()));
    if (mode === "always" || !same) out.via = "via " + shown;
  }
  let usd: number | null = null, approx = false;
  const end = rec.cost1 != null ? rec.cost1 : null;
  if (rec.cost0 != null && end != null && end - rec.cost0 > 0) usd = end - rec.cost0;
  else if (rec.msgCost != null && rec.msgCost > 0) { usd = rec.msgCost; approx = true; }
  if (usd != null) out.cost = (approx ? "~" : "") + ocUsd(usd);
  return out;
}

export function ocMakeReceipt(run: RunRecord, opts: {
  totalTokens: number | null; sessCost: number | null;
  finalModel?: string | null; finalMsgCost?: number | null;
  finalUsage?: { input: number | null; output: number | null } | null;
  estChars?: number;
}): Receipt | null {
  if (!run || run.receipted) return null;
  run.receipted = true;
  const rec: Receipt = {
    ms: Date.now() - run.start,
    tools: run.tools, failed: run.failed,
    files: run.files ? run.files.size : 0, add: run.add || 0, del: run.del || 0,
    tok0: run.tok0, tok1: opts.totalTokens,
    est: opts.estChars ? Math.round(opts.estChars / 4) : 0,
    t0: run.start,
    calls: (run.calls || []).map((c) => ({ ...c })),
    cost0: run.cost0 != null ? run.cost0 : null,
    cost1: opts.sessCost,
    model: opts.finalModel ?? null,
    msgCost: opts.finalMsgCost ?? null,
    usage: opts.finalUsage ?? null,
  };
  return rec;
}

export function ocReceiptLines(rec: Receipt, width: number, opts: { sessModel?: string; totalTokens?: number | null } = {}): string[] {
  const bits = [ocDurFine(rec.ms)];
  if (rec.tools) bits.push(rec.tools + (rec.tools === 1 ? " tool" : " tools"));
  if (rec.files || rec.add || rec.del) {
    const fp: string[] = [];
    if (rec.files) fp.push(rec.files + (rec.files === 1 ? " file" : " files"));
    if (rec.add || rec.del) fp.push("+" + rec.add + " \u2212" + rec.del);
    bits.push(fp.join(" "));
  }
  const tok = ocReceiptTokens(rec, opts.totalTokens ?? null);
  if (tok) bits.push(tok);
  if (rec.failed) bits.push(rec.failed + " failed");
  const lines = [truncateToWidth(` ${RAIL.last} ${dim(RAIL.node)} ${dim(bits.join(" \u00b7 "))}`, width)];
  // the timeline bar and its legend hang under the receipt, in the same child column as the thinking text
  if (CFG.receiptTimeline) {
    const tl = ocTimeline(rec, Math.max(6, Math.min(40, width - RAIL_CHILD.length - 2)));
    if (tl) {
      lines.push(truncateToWidth(RAIL_CHILD + tl.text, width));
      if (CFG.receiptLegend) lines.push(truncateToWidth(RAIL_CHILD + ocLegend(tl.fams), width));
    }
  }
  return lines;
}

// the key for the timeline bar: one coloured glyph and its label per tool family seen in the run
export function ocLegend(fams: string[]): string {
  return fams.map((f) => (TL_COLORS[f] || dim)("━") + " " + dim(TL_LABELS[f] || f)).join("  ");
}

export function ocReceiptLine(rec: Receipt, width: number): string {
  const bits = [ocDurFine(rec.ms)];
  if (rec.tools) bits.push(rec.tools + (rec.tools === 1 ? " tool" : " tools"));
  if (rec.files || rec.add || rec.del) {
    const fp: string[] = [];
    if (rec.files) fp.push(rec.files + (rec.files === 1 ? " file" : " files"));
    if (rec.add || rec.del) fp.push("+" + rec.add + " \u2212" + rec.del);
    bits.push(fp.join(" "));
  }
  const tok = ocReceiptTokens(rec, null);
  if (tok) bits.push(tok);
  let line = dim(" ".repeat(CFG.receiptIndent == null ? 0 : CFG.receiptIndent) + "\u2514 " + bits.join(" \u00b7 "));
  if (rec.failed) line += dim(" \u00b7 ") + red(rec.failed + " failed");
  // clipped by cells, not by characters: slicing the styled string would cut the
  // closing colour code off and leave the rest of the terminal in that colour
  return truncateToWidth(line, Math.max(0, width));
}

export function ocFinishRun(run: RunRecord, verb: string): { ms: number; bits: string; isError: boolean } {
  const ms = Date.now() - run.start;
  const failRatio = run.tools > 0 && run.failed * 2 >= run.tools;
  const providerError = String(run.providerError || "").replace(/\s+/g, " ").trim().slice(0, 100);
  const noResponse = !run.replySeen && !providerError;
  const isError = !!providerError || noResponse || failRatio;
  const bits: string[] = [isError ? "error" : verb, ocDurFine(ms)];
  if (providerError) bits.push("provider: " + providerError);
  if (noResponse) bits.push("agent finished without a response");
  if (failRatio) bits.push(run.failed + "/" + run.tools + " tools failed");
  if (!isError && run.tools) bits.push(run.tools + (run.tools === 1 ? " tool" : " tools"));
  if (!isError && run.failed) bits.push(run.failed + " failed");
  return { ms, bits: bits.join(" \u00b7 "), isError };
}

// ---- context history: one point per turn, samples inside the same run overwrite ----
export interface CtxPoint { tok: number; pct: number; }
export class CtxHistory {
  pts: CtxPoint[] = [];
  private runKey: unknown = null;
  private session: string | null = null;
  sample(total: number, max: number, session: string | null, runKey: unknown) {
    if (typeof total !== "number" || !max) return;
    if (session !== this.session) { this.pts = []; this.runKey = null; this.session = session; }
    const raw = Math.max(0, Math.min(100, total / max * 100));
    const pt: CtxPoint = { tok: total, pct: Math.round(raw * 10) / 10 };
    if (this.pts.length && this.runKey === runKey) this.pts[this.pts.length - 1] = pt;
    else { this.pts.push(pt); this.runKey = runKey; }
    if (this.pts.length > 60) this.pts.shift();
  }
  pct(): number { return this.pts.length ? this.pts[this.pts.length - 1].pct : 0; }
  spark(width: number): string {
    const cells = width < 60 ? 6 : width < 100 ? 10 : 16;
    const glyphs = CFG.sparkGlyphs === "pack" ? (CFG.glyphPack === "ascii" ? ".:-=+*#@" : CFG.glyphPack === "minimal" ? "·······●" : CFG.glyphPack === "braille" ? "⠀⡀⡄⡆⡇⣇⣧⣿" : "▁▂▃▄▅▆▇█") : CFG.sparkGlyphs;
    const pts = this.pts.slice(-cells);
    let out = pts.length < cells ? dim("·".repeat(cells - pts.length)) : "";
    for (const p of pts) {
      const i = Math.max(0, Math.min(glyphs.length - 1, Math.ceil(p.pct / 100 * glyphs.length) - 1));
      out += (p.pct >= 80 ? red : p.pct >= 60 ? yellow : green)(glyphs[i]);
    }
    return out;
  }
}

// ---- seen-file + away digest ----
export function ocSeenFile(): string | null {
  try {
    return path.join(process.env.OPENCLAW_STATE_DIR || path.join(os.homedir(), ".openclaw"), "vimpel-tui-seen");
  } catch { return null; }
}
export function ocSeenRead(): number | null {
  try {
    const f = ocSeenFile();
    const n = f ? Number(fs.readFileSync(f, "utf8").trim()) : 0;
    return n > 0 ? n : null;
  } catch { return null; }
}
export function ocSeenWrite() {
  try {
    const f = ocSeenFile();
    if (f) fs.writeFileSync(f, String(Date.now()));
  } catch {}
}
export function ocAwayDigest(sessions: { id: string; updated: number }[], currentId: string | null, since: number): string {
  const bits: string[] = [];
  const n = sessions.filter((r) => r && r.id !== currentId && Number(r.updated) > since).length;
  if (n) bits.push(n + " other session" + (n === 1 ? "" : "s") + " active");
  return bits.length ? "\u263e since you left (" + ocAgo(Date.now() - since) + "): " + bits.join(" \u00b7 ") : "";
}

// ---- toasts ----
export interface ToastItem { text: string; ms: number; at: number; }
export class ToastManager {
  current: ToastItem | null = null;
  queue: ToastItem[] = [];
  onChange?: () => void;
  private timer: ReturnType<typeof setTimeout> | null = null;

  private schedule() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    if (!this.current) return;
    const left = this.current.at + this.current.ms - Date.now();
    this.timer = setTimeout(() => {
      this.timer = null;
      this.advance();
      this.onChange?.();
    }, Math.max(0, left) + 20);
    (this.timer as any).unref?.();
  }
  private advance() {
    if (this.current && Date.now() - this.current.at >= this.current.ms) {
      this.current = this.queue.length ? { ...this.queue.shift()!, at: Date.now() } : null;
      this.schedule();
    }
  }
  show(text: string, ms = 3000, now = false) {
    const t = String(text || "").replace(/\x1b\[[0-9;]*m/g, "").trim();
    if (!t) return;
    const item: ToastItem = { text: t.slice(0, 110), ms, at: Date.now() };
    // a fresh toast takes the spot right away; nothing waits its turn, so the
    // thing that just happened is never stuck behind an old message timing out
    if (this.current && this.current.text === item.text && Date.now() - this.current.at < this.current.ms) return;
    this.queue.length = 0;
    this.current = item;
    this.schedule();
    this.onChange?.();
  }
  line(width: number): string {
    this.advance();
    if (!this.current) return "";
    // the rail branch leads the row, same as every other sibling line: no glyph of its own
    return truncateToWidth(dim(this.current.text), Math.max(0, width - 1));
  }
  maybeToast(text: string): boolean {
    const t = String(text || "").replace(/\x1b\[[0-9;]*m/g, "").trim();
    if (!t || t.length > 80 || t.indexOf("\n") !== -1) return false;
    if (/error|fail|unknown|usage|invalid|denied|unable|cannot|can't/i.test(t)) return false;
    const res = CFG.toastPatterns.map((p) => new RegExp(p, "i"));
    if (!res.some((re) => re.test(t))) return false;
    this.show(t);
    return CFG.toastSwallow;
  }
}

export { bold };

