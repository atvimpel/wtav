import {
  Container,
  Markdown,
  Text,
  truncateToWidth,
  type Component,
  type MarkdownTheme,
  visibleWidth,
} from "@earendil-works/pi-tui";
import type { ChatEvent } from "./client.ts";
import { ThinkingBlock } from "./thinking.ts";
import { ImageBlock, type ImageRef } from "./image-block.ts";
import { toolArgSummary, toolResultSummary } from "./tool-summary.ts";
import { RunStatusLine } from "./run-status.ts";
import { greyShimmer } from "./shimmer.ts";
import { RAIL, railRow } from "./layout.ts";
import { toolVerb, thinkVerb, nextThinkVerb } from "./verbs.ts";
import { basename } from "node:path";
import { spawnSync } from "node:child_process";
import { CFG, ocRand, ocTokFmt, ocLoaderFrames, ocDurFine, ORANGE_RAMP, darkPalette, terminalInk, animClock, animMs } from "./theme.ts";
import {
  dim as diffDim, bold as diffBold, red as diffRed, green as diffGreen,
  ocDiffHunksFor, ocDiffHunkCounts, ocDiffMode, ocDiffRenderSplit, ocDiffRenderUnified, ocDiffHasBothSides,
  ocDiffStat, ocCost, ocUsageSnapshot,
} from "./diff.ts";
import {
  CtxHistory, ToastManager, newRun, ocReceiptLines,
  ocFinishRun, ocMakeReceipt, type RunRecord, type Receipt,
} from "./receipt.ts";

const sgr = (open: number, close: number) => (s: string) => `\x1b[${open}m${s}\x1b[${close}m`;
const dim = sgr(2, 22);
const bold = sgr(1, 22);
const italic = sgr(3, 23);
const underline = sgr(4, 24);
const strike = sgr(9, 29);
// read the palette on each call, so a colour scheme picked in /settings applies to open chats at once
const red = (s: string) => terminalInk(darkPalette().error)(s);
const green = (s: string) => terminalInk(darkPalette().success)(s);
const cyan = (s: string) => terminalInk(darkPalette().accent)(s);

export const markdownTheme: MarkdownTheme = {
  heading: (t) => bold(t),
  link: (t) => underline(t),
  linkUrl: (t) => dim(t),
  code: (t) => t,
  codeBlock: (t) => t,
  codeBlockBorder: (t) => dim(t),
  quote: (t) => italic(dim(t)),
  quoteBorder: (t) => dim(t),
  hr: (t) => dim(t),
  listBullet: (t) => dim(t),
  bold, italic, strikethrough: strike, underline,
};

export const systemMarkdownTheme: MarkdownTheme = {
  heading: (t) => dim(bold(t)),
  link: (t) => dim(underline(t)),
  linkUrl: (t) => dim(t),
  code: (t) => dim(t),
  codeBlock: (t) => dim(t),
  codeBlockBorder: (t) => dim(t),
  quote: (t) => dim(italic(t)),
  quoteBorder: (t) => dim(t),
  hr: (t) => dim(t),
  listBullet: (t) => dim(t),
  bold: (t) => dim(bold(t)),
  italic: (t) => dim(italic(t)),
  strikethrough: (t) => dim(strike(t)),
  underline: (t) => dim(underline(t)),
};

const clip = (s: string, n: number) => (s.length <= n ? s : s.slice(0, n - 1) + "…");
const userTint = (s: string) => "\x1b[1m" + s.split("\x1b[22m").join("\x1b[22m\x1b[1m") + "\x1b[22m";

class Hang implements Component {
  private child: Component;
  private first: string;
  private rest: string;
  private tint?: (s: string) => string;
  constructor(child: Component, first: string, rest: string, tint?: (s: string) => string) {
    this.child = child;
    this.first = first;
    this.rest = rest;
    this.tint = tint;
  }
  render(width: number): string[] {
    const w = Math.max(1, width - visibleWidth(this.rest));
    return this.child.render(w).map((l, i) => {
      const body = this.tint ? this.tint(l) : l;
      return (i === 0 ? (this.tint ? this.tint(this.first) : this.first) : this.rest) + body;
    });
  }
  invalidate() { this.child.invalidate?.(); }
}

// the timeline: each prompt is a node, and the rail runs down the transcript from it
const RAIL_LINE = " " + RAIL.line + " ";
// tool branches: lead is the call's own line, cont is what its detail lines hang from
// grid: node glyph col 1, top-level text col 3; child glyph col 4, child text col 6
const BRANCH = {
  mid: { lead: " " + RAIL.branch + " ", cont: " " + RAIL.line + "  " },
  last: { lead: " " + RAIL.last + " ", cont: "    " },
};
// one glyph per call: running ◌, ok ●, failed or denied ✗
function callGlyph(state: "running" | "ok" | "denied" | "failed"): string {
  if (state === "failed" || state === "denied") return red(RAIL.fail);
  return cyan(state === "running" ? RAIL.running : RAIL.node);
}
const replyText = (raw: string) => raw.replace(/^\s+/, "");
export { ocTokFmt };
export function sparkline(samples: number[]): string {
  const SPARKS = ["▁", "▂", "▃", "▄", "▅", "▆", "▇", "█"];
  if (!samples.length) return "";
  const max = Math.max(...samples, 1);
  return samples.map((v) => SPARKS[Math.min(7, Math.floor((v / max) * 8))]).join("");
}
const MD_RE = /(\*\*|__|`|#{1,6}\s|\[.+?\]\(.+?\)|^\s*[-*]\s|^\s*\d+\.\s|^\s*>\s)/m;
const hasMarkdown = (s: string) => MD_RE.test(s);

const TARGET_KEYS = ["path", "query", "command", "url", "pattern", "title", "name"];
function ocShortPath(s: string): string {
  let out = String(s ?? "");
  out = out.replace(/\/home\/[^\/\s]+\/\.pcchat\/workspaces\/[^\s\/]+\/?/g, "workspace");
  out = out.replace(/\/\.pcchat\/workspaces\/[^\s\/]+\/?/g, "workspace");
  out = out.replace(/\/home\/[^\/\s]+\//g, "~/");
  return out;
}
const OC_BOILERPLATE_RES = [
  /^\s*Ran \d+ steps? in the workspace\b.*$/,
  /^\s*\[\d+\/\d+\]\s+.*$/,
  /^\s*0 files changed\.?\s*$/,
];
function ocCleanToolOut(out: string): string[] {
  const lines: string[] = [];
  for (const raw of String(out ?? "").replace(/\s+$/, "").split("\n")) {
    if (OC_BOILERPLATE_RES.some((re) => re.test(raw))) continue;
    lines.push(ocShortPath(raw));
  }
  while (lines.length && !lines[0].trim()) lines.shift();
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  return lines;
}
// the card name comes from the server's label (status.tool_label); this only covers a call that arrived without one
export type ToolLabel = { verb: string; summary: string };
function verbOf(name: string, label?: ToolLabel | null): string {
  return label?.verb || toolVerb(name) || String(name || "tool");
}
function targetOf(name: string, args: Record<string, unknown>): string {
  const base0 = String(name || "").toLowerCase().replace(/^.*[.:\/]/, "");
  if (base0 === "run_python" || base0 === "python") {
    for (const k of ["command", "cmd", "cmdline"]) {
      const v = args[k];
      if (typeof v === "string" && v.trim()) return ocShortPath(clip(v.replace(/\s+/g, " ").trim(), 70));
    }
    for (const k of ["file", "filename", "script", "script_path", "path"]) {
      const v = args[k];
      if (typeof v === "string" && v.trim()) return ocShortPath(clip(`python ${v.trim().split("/").pop()}`, 70));
    }
    for (const k of ["code", "source"]) {
      const v = args[k];
      if (typeof v === "string" && v.trim()) {
        const first = v.split("\n").map((l) => l.trim()).find((l) => l && !l.startsWith("#"));
        if (first) return ocShortPath(clip(`python: ${first}`, 70));
      }
    }
    return "python";
  }
  const base = base0;
  if (/^(bash|run_shell|exec|shell|run)$/.test(base)) {
    for (const k of ["command", "cmd", "cmdline"]) {
      const v = args[k];
      if (typeof v === "string" && v.trim()) return ocShortPath(clip(v.replace(/\s+/g, " ").trim(), 70));
    }
  }
  const label = args["label"];
  if (typeof label === "string" && label.trim()) return ocShortPath(clip(label.replace(/\s+/g, " ").trim(), 70));
  for (const k of TARGET_KEYS) {
    const v = args[k];
    if (typeof v === "string" && v.trim()) return ocShortPath(clip(v.replace(/\s+/g, " ").trim(), 70));
  }
  return "";
}
const CODE_BLOCK_RE = /```(?:\w+)?\n([\s\S]*?)```/g;
function lastCodeBlockIn(text: string): string | null {
  let last: string | null = null;
  let m: RegExpExecArray | null;
  CODE_BLOCK_RE.lastIndex = 0;
  while ((m = CODE_BLOCK_RE.exec(text)) !== null) last = m[1];
  return last;
}

// ---- git branch (cached, patch: ocVimStatusBar git segment) ----
let cachedGit: string | null | undefined = undefined;
let cachedGitAt = 0;
// the branch is cached, but only for a few seconds: a checkout in the same session
// used to keep showing the old branch for the rest of the run
const GIT_CACHE_MS = 5000;
function getGitBranch(): string | null {
  if (cachedGit !== undefined && Date.now() - cachedGitAt < GIT_CACHE_MS) return cachedGit;
  cachedGit = null;
  try {
    const r = spawnSync("git", ["rev-parse", "--abbrev-ref", "HEAD"], { encoding: "utf8", timeout: 1500 });
    if (r.status === 0 && r.stdout.trim()) cachedGit = r.stdout.trim();
  } catch {}
  cachedGitAt = Date.now();
  return cachedGit;
}

export function parseGitStatus(text: string): { status: string; path: string }[] {
  const out: { status: string; path: string }[] = [];
  for (const line of String(text ?? "").split("\n")) {
    const m = /^(.{2}) (.+)$/.exec(line);
    if (!m) continue;
    const status = (m[1] ?? "").trim() || "?";
    let path = m[2] ?? "";
    const arrow = path.indexOf(" -> ");
    if (arrow >= 0) path = path.slice(arrow + 4);
    if (path) out.push({ status, path });
  }
  return out;
}

export function pushPromptHistory(history: string[], msg: string, max = 200): string[] {
  const text = String(msg ?? "").trim();
  if (!text) return history;
  if (history[0] === text) return history;
  history.unshift(text);
  if (history.length > max) history.length = max;
  return history;
}

// ---- status bar ----
export interface StepInfo { text: string; ok: boolean; }
export type StatusMode = "INSERT" | "PICKER" | "BUSY" | "IDLE" | "CMD" | "QUEUED";

export class StatusBar implements Component {
  mode: StatusMode = "IDLE";
  modelLabel = "default";
  effortLabel = "Off";
  phase = "idle";
  detail = "";
  plan = "";
  elapsed = 0;
  quiet_for = 0;
  steps: StepInfo[] = [];
  outTokens = 0;
  inTokens = 0;
  ctxTokens = 0;
  ctxWindow = 0;
  ctxHist = new CtxHistory();
  sessCost: number | null = null;
  liveTool: { name: string; seed: number; t0: number } | null = null;
  thinkVerb = "Thinking";
  autoMode = false;
  setAuto(on: boolean) { this.autoMode = !!on; }
  // live token counters during a run
  private costUsd = 0;
  private lastUsageEv: { in?: number; out?: number } = {};

  setMode(m: StatusMode) { this.mode = m; }
  setModel(label: string) { this.modelLabel = label || "default"; }
  setEffort(label: string) { this.effortLabel = label || "Off"; }
  setSessCost(n: number | null) { if (n != null) { this.sessCost = n; this.costUsd = n; } }
  setLiveTool(name: string, seed: number, t0: number) { this.liveTool = { name, seed, t0 }; }
  clearLiveTool() { this.liveTool = null; this.thinkVerb = nextThinkVerb(this.thinkVerb); }

  setCtx(tokens: number, window: number, session: string | null, runKey: unknown) {
    if (Number.isFinite(tokens)) this.ctxTokens = tokens;
    if (Number.isFinite(window) && window > 0) this.ctxWindow = window;
    if (session != null) this.ctxSession = session;
    if (Number.isFinite(tokens) && tokens > 0) this.ctxHist.sample(tokens, window || this.ctxWindow, this.ctxSession, runKey);
  }
  private ctxSession: string | null = null;
  setUsage(outTokens?: number, inTokens?: number) {
    if (outTokens != null) this.outTokens = outTokens;
    if (inTokens != null) this.inTokens = inTokens;
    this.lastUsageEv = { in: this.inTokens, out: this.outTokens };
  }

  // ↑ is the input of the latest step: the context the model last read. every step re-reads the whole
  // context, so adding the steps up would count the same text again on each tool call.
  // ↓ is the output summed over the run, plus the reply being written
  runIn = 0;
  runOut = 0;
  runDraft = 0;
  addUsage(out?: number, input?: number) {
    if (Number.isFinite(out)) this.runOut += out ?? 0;
    if (Number.isFinite(input)) this.runIn = input ?? 0;
  }
  setDraft(chars: number) { this.runDraft = Math.max(0, Math.round((chars || 0) / 4)); }
  resetRunTokens() { this.runIn = 0; this.runOut = 0; this.runDraft = 0; }

  update(ev: ChatEvent) {
    this.phase = ev.phase ?? this.phase;
    this.detail = ev.detail ?? this.detail;
    this.plan = ev.plan ?? this.plan;
    this.elapsed = ev.elapsed ?? this.elapsed;
    this.quiet_for = ev.quiet_for ?? this.quiet_for;
    if (Array.isArray(ev.steps)) this.steps = ev.steps;
    if (typeof ev.tokens === "number" || typeof ev.window === "number") {
      this.setCtx(ev.tokens ?? this.ctxTokens, ev.window ?? this.ctxWindow, null, null);
    }
  }
  reset() {
    this.phase = "idle"; this.detail = ""; this.plan = "";
    this.elapsed = 0; this.quiet_for = 0; this.steps = [];
    this.outTokens = 0; this.inTokens = 0;
    this.liveTool = null;
  }
  // always measured against the window we currently know about, so changing the
  // window (other model, other settings) moves the percentage right away
  ctxPct(): number {
    if (this.ctxWindow > 0 && this.ctxTokens > 0) return Math.round((this.ctxTokens / this.ctxWindow) * 1000) / 10;
    return this.ctxHist.pct();
  }

  private tokenText(): string {
    const out = this.runOut + (this.mode === "BUSY" ? this.runDraft : 0);
    if (!this.runIn && !out) return "";
    return dim("↑") + ocTokFmt(this.runIn) + dim(" ") + dim("↓") + ocTokFmt(out);
  }

  private costText(): string {
    return this.costUsd > 0 ? dim("$") + this.costUsd.toFixed(4) : "";
  }

  busyText(): string {
    const frames = ocLoaderFrames();
    const frame = frames[Math.floor(animClock() / animMs(90)) % frames.length] || "";
    const verb = this.liveTool ? toolVerb(this.liveTool.name) : this.thinkVerb;
    const base = `${frame} ${verb}…`;
    const tok = this.tokenText();
    return tok ? cyan(base) + "  " + tok : cyan(base);
  }

  render(width: number): string[] {
    const sep = dim(" • ");
    const left: string[] = [];
    if (CFG.vimStatusMode !== false) {
      const m = this.mode;
      const tone = m === "CMD" ? cyan : m === "QUEUED" ? green : dim;
      // while a run is going, the verb, spinner, timer and tokens live in the rule above the composer
      if (m !== "BUSY") left.push(tone(" " + m.toLowerCase() + " "));
    }
    if (CFG.vimStatusProject !== false) {
      try { const base = basename(process.cwd()); if (base) left.push(dim("in:" + base)); } catch {}
    }
    if (CFG.vimStatusGit) {
      const g = getGitBranch();
      if (g) left.push(dim("git:" + g));
    }
    if (this.autoMode) left.push(red("⚠ auto"));
    if (this.plan) left.push(dim(this.plan));
    if (this.quiet_for >= 5 && this.phase !== "done") left.push(dim(`quiet ${this.quiet_for}s`));

    const right: { key: string; text: string; priority: number }[] = [];
    if (CFG.vimStatusTokens !== false && (this.ctxTokens || this.outTokens)) {
      const tok = this.ctxTokens ? ocTokFmt(this.ctxTokens) : ocTokFmt(this.outTokens);
      const pctVal = this.ctxPct();
      const pct = this.ctxWindow ? ` · ${Number.isInteger(pctVal) ? String(pctVal) : pctVal.toFixed(1)}%` : "";
      right.push({ key: "tokens", text: `context ${tok}${pct}`, priority: 3 });
    }
    right.push({ key: "model", text: this.modelLabel || "default", priority: 1 });
    if (CFG.vimStatusCost !== false && this.sessCost != null) {
      right.push({ key: "cost", text: this.sessCost < 0.01 ? "<$0.01" : "$" + this.sessCost.toFixed(2), priority: 4 });
    }
    const joinLeft = () => left.join(" ");
    const joinRight = () => right.map((x) => x.text).join(sep);
    // the width in terminal cells, not characters: CJK and emoji take two cells
    const vis = (s: string) => visibleWidth(s.replace(/\x1b\[[0-9;]*m/g, ""));
    const maxWidth = Math.max(1, width - 2);
    const lineWidth = () => vis(joinLeft()) + (left.length && right.length ? vis(sep) : 0) + vis(joinRight());
    while (lineWidth() > maxWidth) {
      let idx = -1;
      for (let i = 0; i < right.length; i++) if (right[i].priority > 2 && (idx < 0 || right[i].priority > right[idx].priority)) idx = i;
      if (idx < 0) break;
      right.splice(idx, 1);
    }
    if (lineWidth() > maxWidth) {
      const m = right.find((x) => x.key === "model") as any;
      if (m) m.text = m.short || m.text;
    }
    if (lineWidth() > maxWidth) {
      const m = right.find((x) => x.key === "model");
      if (m) m.text = m.text.length > 8 ? m.text.slice(0, 7) + "…" : m.text;
    }
    let line = joinLeft() + (left.length && right.length ? sep : "") + joinRight();
    if (vis(line) > maxWidth) {
      const modePlain = left.length ? left[0].replace(/\x1b\[[0-9;]*m/g, "") : "";
      const spark = this.ctxHist.spark(width);
      const sparkPlain = spark.replace(/\x1b\[[0-9;]*m/g, "");
      const room = Math.max(1, maxWidth - vis(modePlain) - (modePlain ? 3 : 0));
      line = modePlain + (modePlain && sparkPlain ? " • " : "") + Array.from(sparkPlain).slice(-room).join("");
    }
    const padded = line + " ".repeat(Math.max(0, width - vis(line)));
    return [truncateToWidth(padded, width)];
  }
  invalidate() {}
}

// ---- toast bar ----
export class ToastBar implements Component {
  private manager: ToastManager;
  constructor(manager: ToastManager) { this.manager = manager; }
  render(width: number): string[] {
    const line = this.manager.line(width);
    if (!line) return [];
    // the toast hangs off the rail like a status line, so it reads as part of the timeline
    return [truncateToWidth(railRow(RAIL.branch, line), width)];
  }
  invalidate() {}
}

// ---- receipt lines component ----
export class ReceiptLines implements Component {
  private rec: Receipt;
  private sessModel: string;
  private totalTokens: number | null;
  constructor(rec: Receipt, sessModel: string, totalTokens: number | null) {
    this.rec = rec;
    this.sessModel = sessModel;
    this.totalTokens = totalTokens;
  }
  render(width: number): string[] {
    return ocReceiptLines(this.rec, width, { sessModel: this.sessModel, totalTokens: this.totalTokens });
  }
  invalidate() {}
}

// ---- tool card ----
export class ToolCard implements Component {
  name: string;
  target: string;
  args: Record<string, unknown>;
  seed: number;
  startedAt: number;
  secs = 0;
  state: "running" | "ok" | "denied" | "failed" = "running";
  // the sentence the model wrote just before this call, shown as its label
  narr = "";
  // the server's verb and summary for this call (status.tool_label)
  label: ToolLabel | null = null;
  out = "";
  private view: ChatView;
  // a card's lines only change when its state, timing or expanded-ness does, so
  // the wrapped/flickered result is kept and every frame just hands it back
  private cacheKey = "";
  private cacheLines: string[] = [];
  constructor(view: ChatView, name: string, target: string, args: Record<string, unknown> = {}) {
    this.view = view; this.name = name; this.target = target; this.args = args;
    this.seed = ocRand(997);
    this.startedAt = Date.now();
  }
  finish(out: string, denied: boolean) {
    this.secs = Math.round((Date.now() - this.startedAt) / 100) / 10;
    this.out = out ?? "";
    this.state = denied ? "denied" : /^\s*error/i.test(this.out) ? "failed" : "ok";
    this.cacheKey = "";
  }
  render(width: number, compact = false, lead = BRANCH.mid.lead, cont = BRANCH.mid.cont): string[] {
    // the running title shimmers, so it is rebuilt every frame instead of cached
    if (this.state === "running") return this.buildLines(width, compact, lead, cont);
    const key = `${width}|${compact ? 1 : 0}|${lead}|${cont}|${this.state}|${this.secs}|${this.out.length}|${this.view.expandTools ? 1 : 0}`;
    if (key === this.cacheKey) return this.cacheLines;
    const lines = this.buildLines(width, compact, lead, cont);
    this.cacheKey = key;
    this.cacheLines = lines;
    return lines;
  }
  private buildLines(width: number, compact: boolean, lead: string, cont: string): string[] {
    const argSummary = toolArgSummary(this.name, this.args);
    // the title is plain prose describing what this call is doing: the model's own
    // summary for the call when the server sent one, otherwise a verb + target sentence.
    // no parenthesised args here — those go on their own detail line underneath.
    const title = this.label?.summary || this.narr || [verbOf(this.name, this.label), this.target].filter(Boolean).join(" ");
    // a call that is still going shimmers like the run line above the composer
    const header = `${lead}${callGlyph(this.state)} ${this.state === "running" ? greyShimmer(title) : bold(title)}`;
    const lines = [truncateToWidth(header, width)];
    if (argSummary) lines.push(truncateToWidth(`${cont}  ${dim(argSummary)}`, width));
    
    if (this.state === "running") return lines;
    if (compact) return lines;
    
    const resultSummary = toolResultSummary(this.name, this.args, this.out, this.state);
    const resultPrefix = `${cont}${RAIL.result} `;
    const resultColor = this.state === "failed" || this.state === "denied" ? red : dim;
    lines.push(truncateToWidth(resultPrefix + resultColor(resultSummary), width));
    
    // show expanded output for failures or when explicitly expanded
    if ((this.state === "failed" || this.view.expandTools) && this.out.trim()) {
      const outputLines = ocCleanToolOut(this.out).slice(0, 20);
      for (const l of outputLines) {
        lines.push(truncateToWidth(cont + "  " + dim(l), width));
      }
      if (ocCleanToolOut(this.out).length > 20) {
        lines.push(truncateToWidth(cont + "  " + dim(`… ${ocCleanToolOut(this.out).length - 20} more lines`), width));
      }
    }
    
    return lines;
  }
  invalidate() { this.cacheKey = ""; }
}

// ---- tool group ----
export class ToolGroup implements Component {
  cards: ToolCard[] = [];
  private view: ChatView;
  private cacheKey = "";
  private cacheLines: string[] = [];
  constructor(view: ChatView) { this.view = view; }
  add(card: ToolCard) { this.cards.push(card); this.cacheKey = ""; }
  render(width: number): string[] {
    const cards = this.cards;
    // the same shape as the multi-card case: a lone call is compact too, unless the tools are expanded
    if (cards.length <= 1) return cards.flatMap((c) => c.render(width, !this.view.expandTools, BRANCH.mid.lead, BRANCH.mid.cont));
    const key = `${width}|${this.view.expandTools ? 1 : 0}|${cards.length}|` +
      cards.map((c) => c.state + ":" + c.secs + ":" + c.out.length).join(",");
    // a running call shimmers: rebuild while one is going
    if (!cards.some((c) => c.state === "running") && key === this.cacheKey) return this.cacheLines;
    const expanded = this.view.expandTools;
    
    // collapsed: each call gets its own row on the rail, the compact form (title + args, no result)
    if (!expanded) {
      const compactLines: string[] = [];
      cards.forEach((c) => compactLines.push(...c.render(width, true, BRANCH.mid.lead, BRANCH.mid.cont)));
      this.cacheKey = key;
      this.cacheLines = compactLines;
      return compactLines;
    }
    const lines: string[] = [];
    
    
    // expanded: show each card's full output
    lines.length = 0;
    cards.forEach((c, i) => {
      const b = BRANCH.mid; // the rail runs on past the group, so no └─ closes it
      lines.push(...c.render(width, false, b.lead, b.cont));
    });
    this.cacheKey = key;
    this.cacheLines = lines;
    return lines;
  }
  invalidate() { this.cacheKey = ""; }
}

// ---- chat log ----
type Role = "user" | "assistant" | "system" | "tool";

// where the still-growing reply can be cut into "finished" and "being written"
function stableCut(text: string): number {
  let cut = text.lastIndexOf("\n\n") + 2;
  if (cut < 2) return 0;
  let n = 0, last = -1;
  const re = /^```/gm;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) { n++; last = m.index; }
  if (n % 2 === 1) cut = Math.min(cut, last);
  return cut;
}

// a reply while it is still streaming in: finished paragraphs go through the
// markdown renderer once and are cached, the paragraph being written is just
// wrapped as plain text. keeps a long reply linear instead of re-parsing the
// whole thing on every delta.
class StreamingReply implements Component {
  private md: Markdown | null = null;
  private mdText = "";
  private tailText = "";
  private tailLines: { width: number; text: string; lines: readonly string[] } | null = null;

  setText(text: string, complete = false) {
    if (complete) {
      if (text !== this.mdText) {
        this.mdText = text;
        if (!this.md) this.md = new Markdown(text, 0, 0, markdownTheme);
        else this.md.setText(text);
      }
      this.tailText = "";
      this.tailLines = null;
      return;
    }
    const cut = stableCut(text);
    const stable = text.slice(0, cut);
    if (stable !== this.mdText) {
      this.mdText = stable;
      if (stable.trim()) {
        if (!this.md) this.md = new Markdown(stable, 0, 0, markdownTheme);
        else this.md.setText(stable);
      }
    }
    const tail = text.slice(cut);
    if (tail !== this.tailText) { this.tailText = tail; this.tailLines = null; }
  }

  render(width: number): string[] {
    const out: string[] = [];
    // reply text is bold, the same as the user's message
    const rail = (l: string) => (l.trim() ? RAIL_LINE + userTint(l) : RAIL_LINE.trimEnd());
    const w = Math.max(1, width - visibleWidth(RAIL_LINE));
    if (this.md && this.mdText.trim()) out.push(...this.md.render(w).map(rail));
    const tail = this.tailText.replace(/^\n+/, "");
    if (tail.trim()) {
      if (!this.tailLines || this.tailLines.width !== width || this.tailLines.text !== tail) {
        this.tailLines = { width, text: tail, lines: new Text(tail, 0, 0).render(Math.max(1, width - visibleWidth(RAIL_LINE))) };
      }
      if (out.length) out.push(RAIL_LINE.trimEnd());
      out.push(...(this.tailLines?.lines ?? []).map(rail));
    }
    // the reply's first line is its node on the timeline, in the accent colour so it
    // reads as the agent's, while the prompt's node stays the user's
    return out;
  }

  invalidate() { this.md?.invalidate(); this.tailLines = null; }
}


// how tool calls show in this chat: off hides them, on shows them, full always expands them
export type VerboseMode = "off" | "on" | "full";
// how thinking shows: hide leaves it out, collapse shows a summary, expand shows the text
export type ThinkMode = "hide" | "collapse" | "expand";
// the /settings choices map onto those modes
export const VERBOSE_FROM_TOOLS: Record<string, VerboseMode> = { hide: "off", show: "on", expand: "full" };
export const VERBOSE_NAMES: Record<VerboseMode, string> = { off: "hidden", on: "shown", full: "expanded" };

export class ChatView extends Container {
  showThinking = false;
  expandTools = false;
  verbose: VerboseMode = "on";
  thinkingMode: ThinkMode = "collapse";
  // tool cards kept off the timeline while tool calls are hidden; a failed one can still be let back in
  private hiddenCards = new Set<ToolCard>();
  title = "";
  onTitle?: (title: string) => void;
  readonly status = new StatusBar();
  readonly toastManager = new ToastManager();
  readonly toastBar = new ToastBar(this.toastManager);
  readonly runStatus = new RunStatusLine();

  sessionId: string | null = null;
  agentName = "";
  // same fallback the greeter uses: config.json, then the login name
  userName = CFG.username || process.env.USER || process.env.LOGNAME || process.env.USERNAME || "you";
  private headerShown = false;
  sessCost: number | null = null;
  sessModel = "";
  totalTokens: number | null = null;
  run: RunRecord | null = null;
  lastFinish: { ms: number; bits: string; isError: boolean } | null = null;
  private md: StreamingReply | null = null;
  private mdText = "";
  private reasoningAll: { box: ThinkingBlock; text: string }[] = [];
  private curReasoning: { box: ThinkingBlock; text: string } | null = null;
  private pendingArgs = new Map<string, Record<string, unknown>>();
  private cards = new Map<string, ToolCard>();
  private lastCard: ToolCard | null = null;
  private openGroup: ToolGroup | null = null;
  private lastRole: Role | "" = "";
  private transcript: { role: Role; text: string }[] = [];
  // how many messages the transcript holds: the client compares it with the transcript
  // the server sends, so an older snapshot cannot wipe what is already on screen
  get messageCount(): number { return this.transcript.length; }
  private lastCodeBlock: string | null = null;
  private lastReply = "";
  private estChars = 0;
  private finalModel: string | null = null;
  private finalMsgCost: number | null = null;
  private finalUsage: { input: number | null; output: number | null } | null = null;

  setSessionId(id: string) { this.sessionId = id; }
  setSessModel(m: string) { this.sessModel = m; this.status.setModel(m); }
  setEffort(label: string) { this.status.setEffort(label); }
  setAgent(name: string) { this.agentName = name; this.runStatus.setAgent(name); }

  // the agent's header: same bold node and column as the user's prompt node. shown once per turn,
  // just before its first user-facing message (the reply text); thinking and tool calls don't get it
  private agentHeader() {
    if (this.headerShown) return;
    this.headerShown = true;
    this.ensureGap("assistant");
    this.addChild(new Text(` ${RAIL.nodeNow} ${this.agentName || "agent"}`, 0, 0));
  }

  beginRun() {
    this.headerShown = false;
    // a queued message taking the next turn of the same run: keep the run line's clock going
    const continuing = Boolean(this.runStatus.isRunning() ||
      (this.run && this.run.idleAt && Date.now() - this.run.idleAt < 5000));
    if (this.run && !this.run.receipted && this.run.idleAt && Date.now() - this.run.idleAt < 5000) {
      this.run.idleAt = 0;
    } else {
      this.run = newRun(this.sessCost, this.totalTokens);
    }
    this.estChars = 0;
    this.finalModel = null; this.finalMsgCost = null; this.finalUsage = null;
    this.lastFinish = null;
    this.status.thinkVerb = thinkVerb();
    this.status.resetRunTokens();
    this.status.setMode("BUSY");
    this.runStatus.start(this.status.thinkVerb, continuing);
  }

  private ensureGap(role: Role) {
    // the rail keeps running between turns instead of leaving a blank gap
    if (this.lastRole && this.lastRole !== role) this.addChild(new Text(dim(" " + RAIL.line), 0, 0));
    this.lastRole = role;
  }

  private groupFor(): ToolGroup {
    if (!this.openGroup) {
      this.ensureGap("assistant");
      // if there's already a reply in this turn, add a blank line above the tool group
      if (this.md) this.addChild(new Text(dim(" " + RAIL.line), 0, 0));
      this.openGroup = new ToolGroup(this);
      this.addChild(this.openGroup);
    }
    return this.openGroup;
  }

  addUser(text: string, images: ImageRef[] = []) {
    this.headerShown = false;
    this.openGroup = null;
    this.ensureGap("user");
    this.transcript.push({ role: "user", text });
    this.addChild(new Text(` ${RAIL.node} ${this.userName}`, 0, 0));
    if (text) this.addChild(new Hang(new Markdown(text, 0, 0, markdownTheme), RAIL_LINE, RAIL_LINE, userTint));
    for (const img of images) this.addChild(new ImageBlock(img));
  }

  // a local shell command, shown as a tool call so it matches the rest of the transcript
  addShell(cmd: string, out: string, failed: boolean, name = "bash") {
    const card = new ToolCard(this, name, cmd, {});
    card.finish(out, false);
    if (failed) card.state = "failed";
    this.groupFor().add(card);
    this.openGroup = null;
    this.lastRole = "tool";
    this.md = null; this.mdText = "";
  }

  // a block that already draws its own rail (the greeter): added as-is, no extra prefix
  addBlock(text: string) {
    this.openGroup = null;
    this.ensureGap("system");
    this.transcript.push({ role: "system", text });
    this.addChild(new Text(text, 0, 0));
  }

  addSystem(text: string) {
    if (this.toastManager.maybeToast(text)) return;
    this.openGroup = null;
    this.ensureGap("system");
    this.transcript.push({ role: "system", text });
    if (hasMarkdown(text)) this.addChild(new Hang(new Markdown(text, 0, 0, systemMarkdownTheme), RAIL_LINE, RAIL_LINE));
    else this.addChild(new Hang(new Text(dim(text), 0, 0), RAIL_LINE, RAIL_LINE));
  }

  showToast(text: string) { this.toastManager.show(text); }
  getLastCodeBlock(): string | null { return this.lastCodeBlock; }
  getLastReply(): string { return this.lastReply; }

  searchTranscript(query: string): string[] {
    const q = query.toLowerCase();
    if (!q) return [];
    const out: string[] = [];
    for (const t of this.transcript) {
      for (const line of t.text.split("\n")) {
        if (line.toLowerCase().includes(q)) {
          out.push(`${t.role}: ${clip(line.trim(), 100)}`);
          if (out.length >= 20) return out;
        }
      }
    }
    return out;
  }

  reset() {
    this.clear();
    this.status.reset();
    this.md = null; this.mdText = "";
    this.curReasoning = null; this.reasoningAll = [];
    this.pendingArgs.clear(); this.cards.clear(); this.lastCard = null; this.openGroup = null;
    this.title = ""; this.lastRole = ""; this.transcript = [];
    this.lastCodeBlock = null; this.lastReply = "";
    this.run = null; this.lastFinish = null; this.estChars = 0;
    this.runStatus.stop();
  }

  toggleThinking() {
    this.showThinking = !this.showThinking;
    for (const r of this.reasoningAll) this.paintReasoning(r);
    const n = this.reasoningAll.length;
    this.showToast(this.showThinking
      ? `reasoning shown${n ? "" : " (none yet, shows on the next reply)"}`
      : `reasoning hidden${n ? "" : " (none yet)"}`);
  }
  toggleTools() { this.expandTools = !this.expandTools; }
  setVerbose(v: VerboseMode) { this.verbose = v; this.expandTools = v === "full"; }
  setThinking(m: ThinkMode) { this.thinkingMode = m; this.showThinking = m === "expand"; }
  // a tool card goes on the timeline unless tool calls are hidden in this chat
  private attachCard(card: ToolCard) {
    if (this.verbose === "off") this.hiddenCards.add(card);
    else this.groupFor().add(card);
  }

  private newSegment() { this.md = null; this.mdText = ""; this.curReasoning = null; this.openGroup = null; }
  private paintReasoning(r: { box: ThinkingBlock; text: string }) {
    r.box.set(this.showThinking, r.text);
  }
  private ensureReasoning() {
    if (!this.curReasoning) {
      this.curReasoning = { box: new ThinkingBlock(), text: "" };
      // one line of rail above the thinking block, so it sits apart from what came before
      if (this.thinkingMode !== "hide") {
        this.addChild(new Text(dim(" " + RAIL.line), 0, 0));
        this.addChild(this.curReasoning.box);
      }
      this.reasoningAll.push(this.curReasoning);
    }
    this.paintReasoning(this.curReasoning);
  }
  private ensureMarkdown() {
    if (!this.md) {
      this.agentHeader();
      this.ensureGap("assistant");
      this.openGroup = null;
      this.md = new StreamingReply();
      this.md.setText(replyText(this.mdText));
      // replies hang off the rail under their prompt node
      this.addChild(this.md);
    }
    return this.md;
  }
  // the rule above the composer carries the run's output tokens, so the top bar no longer needs them
  private syncRunTokens() {
    this.runStatus.setTokens(this.status.runIn, this.status.runOut + this.status.runDraft);
  }
  private noteCodeBlock(text: string) {
    if (!text.includes("```")) return;
    const found = lastCodeBlockIn(text);
    if (found) this.lastCodeBlock = found;
  }

  apply(ev: ChatEvent) {
    switch (ev.t) {
      case "echo": break;
      case "inject": {
        // a queued message that was pulled into the reply in progress with ctrl+enter
        const said = String((ev.msg && (ev.msg.text || ev.msg.content)) || "").trim();
        if (said) this.addUser(said);
        break;
      }
      case "status": this.status.update(ev); break;
      case "ctx": {
        const tokens = typeof ev.tokens === "number" ? ev.tokens : (typeof ev.ctxTokens === "number" ? ev.ctxTokens : 0);
        const window = typeof ev.window === "number" ? ev.window : (typeof ev.ctxWindow === "number" ? ev.ctxWindow : 0);
        if (tokens) {
          this.totalTokens = tokens;
          this.status.setCtx(tokens, window, this.sessionId, this.run || "idle");
          if (window) this.status.ctxTokens = tokens;
        }
        if (window && tokens) {
          const pct = Math.round(tokens / window * 100);
          const prev = (this as any)._lastCtxPct ?? 0;
          if (pct >= 95 && prev < 95) this.showToast(`context ${pct}% full, /compact or /new now`);
          else if (pct >= 80 && pct < 95 && prev < 80) this.showToast(`context ${pct}% full, consider /compact or /new`);
          (this as any)._lastCtxPct = pct;
        }
        break;
      }
      case "start": this.newSegment(); break;
      case "reasoning":
        this.ensureReasoning();
        this.curReasoning!.text += ev.text ?? "";
        this.paintReasoning(this.curReasoning!);
        break;
      case "delta":
        this.mdText += ev.text ?? "";
        this.estChars += String(ev.text ?? "").length;
        this.lastReply += ev.text ?? "";
        if (this.run) this.run.replySeen = true;
        this.ensureMarkdown().setText(replyText(this.mdText));
        this.noteCodeBlock(this.mdText);
        this.status.setDraft(this.mdText.length);
        this.syncRunTokens();
        break;
      case "usage": {
        const out = typeof ev.out === "number" ? ev.out : (typeof ev.output === "number" ? ev.output : undefined);
        const input = typeof ev.in === "number" ? ev.in : (typeof ev.input === "number" ? ev.input : (typeof ev.inputTokens === "number" ? ev.inputTokens : undefined));
        this.status.setUsage(out, input);
        this.status.addUsage(out, input);
        this.syncRunTokens();
        if (typeof ev.est === "number" && !this.status.outTokens) this.status.setUsage(ev.est, undefined);
        const costInfo = ev.cost != null || ev.costUsd != null || ev.estimatedCostUsd != null || ev.totalCostUsd != null || ev.usage ? (ev.usage && typeof ev.usage === "object" ? { ...ev.usage, model: ev.model || this.sessModel } : { ...ev, model: ev.model || this.sessModel }) : null;
        if (costInfo) {
          const c = ocCost(costInfo, this.sessModel);
          if (c.usd != null && c.usd >= 0) {
            if ((costInfo as any).costUsd != null || (costInfo as any).estimatedCostUsd != null || (costInfo as any).totalCostUsd != null) this.sessCost = Math.max(this.sessCost ?? 0, c.usd);
            this.status.setSessCost(this.sessCost);
          }
        }
        const snap = ocUsageSnapshot(ev.usage ? { usage: ev.usage } : ev);
        if (snap) this.finalUsage = snap;
        if (ev.model && typeof ev.model === "string") this.finalModel = ev.model;
        break;
      }
      case "calls": {
        this.md = null; this.mdText = "";
        this.status.setDraft(0);
        for (const c of (ev.calls ?? []) as { id: string; name: string; args: Record<string, unknown> }[]) {
          const args = c.args ?? {};
          this.pendingArgs.set(c.id, args);
          const card = new ToolCard(this, c.name, targetOf(c.name, args), args);
          card.narr = String((c as { narr?: string }).narr ?? "");
          card.label = ((c as { label?: ToolLabel }).label) ?? null;
          this.cards.set(c.id, card);
          this.lastCard = card;
          this.attachCard(card);
          if (this.run) {
            this.run.tools++;
            this.run.calls.push({ name: String(c.name || ""), t0: Date.now(), t1: null, failed: false });
          }
        }
        // the run line names the tool that is about to work
        const firstTool = ((ev.calls ?? []) as { name?: string }[]).find((c) => c.name && c.name !== "set_status");
        if (firstTool?.name) this.runStatus.setToolName(String(firstTool.name));
        break;
      }
      case "tool": {
        if (ev.name === "set_status") break;   // narration, never a card
        let card = this.cards.get(ev.id);
        if (!card) {
          const args = this.pendingArgs.get(ev.id) ?? {};
          card = new ToolCard(this, ev.name ?? "tool", targetOf(ev.name ?? "", args), args);
          card.label = (ev as { label?: ToolLabel }).label ?? null;
          this.attachCard(card);
        }
        card.finish(String(ev.out ?? ""), Boolean(ev.denied));
        // another tool still running: name it. none left: back to thinking
        const still = [...this.cards.values()].filter((c) => c.state === "running");
        if (still.length) this.runStatus.setToolName(still[still.length - 1].name);
        else this.runStatus.setVerb(this.status.thinkVerb);
        // a hidden tool call still shows when it fails, if keepFailedTools is on in /settings
        if (this.hiddenCards.has(card) && (card.state === "failed" || card.state === "denied") && CFG.keepFailedTools) {
          this.hiddenCards.delete(card);
          this.groupFor().add(card);
        }
        this.lastRole = "tool";
        this.transcript.push({ role: "tool", text: `${ev.name ?? "tool"}: ${String(ev.out ?? "")}` });
        const call = this.run?.calls.find((x) => x.t1 == null && x.name === (ev.name ?? ""));
        if (call) { call.t1 = Date.now(); call.failed = Boolean(ev.denied) || /^\s*error/i.test(String(ev.out ?? "")); }
        if (this.run) {
          const st = ocDiffStat(ev.name ?? "", this.pendingArgs.get(ev.id) ?? {});
          if (st) { for (const f of st.files) this.run.files.add(f); this.run.add += st.add; this.run.del += st.del; }
          if (Boolean(ev.denied) || /^\s*error/i.test(String(ev.out ?? ""))) this.run.failed++;
        }
        this.md = null; this.mdText = "";
        break;
      }
      case "phase": if (ev.text) this.addSystem(ev.text); break;
      case "plan_note": if (ev.text) this.addSystem(ev.text); break;
      case "title":
        if (ev.title) { this.title = ev.title; this.onTitle?.(ev.title); }
        break;
      case "final":
        if (typeof ev.content === "string" && ev.content.trim()) {
          this.mdText = ev.content;
          this.lastReply = ev.content;
          if (this.run) this.run.replySeen = true;
          this.ensureMarkdown().setText(replyText(this.mdText), true);
          this.transcript.push({ role: "assistant", text: ev.content });
          this.noteCodeBlock(ev.content);
          this.status.setDraft(0);
        }
        if (ev.model && typeof ev.model === "string") this.finalModel = ev.model;
        if (ev.usage && typeof ev.usage === "object") {
          const snap = ocUsageSnapshot({ usage: ev.usage });
          if (snap) this.finalUsage = snap;
          if (typeof ev.usage.cost?.total === "number") this.finalMsgCost = ev.usage.cost.total;
        }
        break;
      case "error":
        this.openGroup = null;
        this.ensureGap("system");
        this.addChild(new Hang(new Text(red("error: " + (ev.text ?? "unknown")), 0, 0), RAIL_LINE, RAIL_LINE));
        if (this.run && !this.run.providerError) this.run.providerError = String(ev.text ?? "");
        break;
      case "queued": this.addSystem(`queued (position ${ev.position ?? "?"})`); break;
      default: break;
    }
  }

  finish(): { ms: number; bits: string; isError: boolean } {
    this.status.update({ t: "status", phase: "done", detail: "done" });
    this.status.clearLiveTool();
    this.status.setMode("IDLE");
    this.runStatus.stop();
    // the last paragraph streams in as plain text; once the reply is over, render the whole
    // thing as markdown so *italics*, **bold** and the rest show up
    if (this.md && this.mdText.trim()) this.md.setText(replyText(this.mdText), true);
    if (this.mdText.trim()) {
      // the final event already pushed this reply: pushing it again doubles every search hit
      const last = this.transcript[this.transcript.length - 1];
      if (!(last && last.role === "assistant" && last.text === this.mdText)) {
        this.transcript.push({ role: "assistant", text: this.mdText });
      }
    }
    const run = this.run;
    let result = { ms: 0, bits: "", isError: false };
    if (run) {
      const fin = ocFinishRun(run, "done");
      result = fin;
      run.idleAt = Date.now();
      // the receipt closes the turn on the rail: time, tools, files, tokens. one per run
      const rec = ocMakeReceipt(run, {
        totalTokens: this.totalTokens, sessCost: this.sessCost,
        finalModel: this.finalModel, finalMsgCost: this.finalMsgCost,
        finalUsage: this.finalUsage, estChars: this.estChars,
      });
      if (rec) this.addChild(new ReceiptLines(rec, this.sessModel, this.totalTokens));
    }
    this.lastFinish = result;
    return result;
  }

  abort() {
    this.addSystem("run aborted");
    this.status.update({ t: "status", phase: "done", detail: "aborted" });
    this.status.clearLiveTool();
    this.status.setMode("IDLE");
    this.runStatus.stop();
    if (this.run) this.run.idleAt = Date.now();
  }

  // a run ended without a finish() we could see (stream dropped, snapshot says idle):
  // drop the live line and any live tool so nothing is left sitting above the composer
  clearRun() {
    this.status.clearLiveTool();
    this.status.setMode("IDLE");
    this.runStatus.stop();
  }
}
export { diffDim, diffBold, diffRed, diffGreen, ocDurFine };

