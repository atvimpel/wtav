import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { truncateToWidth, visibleWidth, type Component } from "@earendil-works/pi-tui";
import { titleLine, hintLine, cyan, bold, dim } from "./style.ts";
import { RAIL, railRow } from "./layout.ts";
import { EFFORT_NAMES } from "./effort.ts";

const sgr = (open: number, close: number) => (t: string) => `\x1b[${open}m${t}\x1b[${close}m`;
const dimC = dim, boldC = bold, cyanC = cyan, yellowC = sgr(33, 39), redC = sgr(31, 39);

export interface Tier { id: string; name: string; blurb: string; five: number; week: number; session: number; off?: boolean; }
export const TIERS: Tier[] = [
  { id: "pole",     name: "glance",   blurb: "a light look at your rhythm",      five: 9_000_000,  week: 72_000_000, session: 5_000_000 },
  { id: "pennant",  name: "steady",  blurb: "steady insight for everyday work",     five: 30_000_000,  week: 240_000_000, session: 20_000_000 },
  { id: "flagship", name: "deep",   blurb: "deeper pattern tracking",               five: 90_000_000,  week: 720_000_000, session: 66_000_000 },
  { id: "armada",   name: "full",   blurb: "the full picture",        five: 240_000_000, week: 1_920_000_000, session: 160_000_000 },
  { id: "off",      name: "off",      blurb: "hide the usage insights",                    five: 0, week: 0, session: 0, off: true },
];
export const DEFAULT_TIER = "pole";
export function tierById(id: string | null | undefined): Tier {
  return TIERS.find((t) => t.id === id) ?? TIERS.find((t) => t.id === DEFAULT_TIER)!;
}
export const FIVE_HOUR_CAP = tierById(DEFAULT_TIER).five;
export const WEEK_CAP = tierById(DEFAULT_TIER).week;
export const SESSION_CAP = tierById(DEFAULT_TIER).session;
export const FIVE_HOURS_MS = 5 * 3600 * 1000;
export const WEEK_MS = 7 * 24 * 3600 * 1000;
const BAR_WIDTH = 20;

export const THINK_WEIGHT = [1.0, 1.15, 1.4, 1.8, 2.5];
export const MSG_COST = 1500;
export const SECOND_COST = 40;
const DURATION_CAP_S = 600;
const BURST_WINDOW_MS = 10 * 60 * 1000;
const BURST_FREE = 5;
const REF_WINDOW = 200_000;

export function thinkWeight(level: number): number {
  const i = Math.max(0, Math.min(THINK_WEIGHT.length - 1, Math.round(Number(level) || 0)));
  return THINK_WEIGHT[i];
}
export function ctxWeight(window: number): number {
  if (!window || window <= 0) return 1;
  return Math.max(0.5, Math.min(2.5, 0.5 + 0.5 * (window / REF_WINDOW)));
}
export function modelWeight(label: string): number {
  const l = String(label || "").toLowerCase();
  if (/fable|mythos/.test(l)) return 3.0;
  if (/opus/.test(l)) return 2.2;
  if (/sonnet/.test(l)) return 1.5;
  if (/haiku/.test(l)) return 1.0;
  return 1.5;
}
export function rateFactor(recentMessages: number): number {
  return recentMessages <= BURST_FREE ? 1 : Math.min(1.5, 1 + 0.1 * (recentMessages - BURST_FREE));
}

type SessionRec = { ctx: number; window: number; input: number; cost?: number; updated: number };
type InputEntry = { t: number; sid: string; input: number; cost?: number; msg?: boolean };
type StoreData = { version: 1; entries: InputEntry[]; sessions: Record<string, SessionRec>; tier?: string };

export function usageFile(): string | null {
  try {
    return path.join(process.env.OPENCLAW_STATE_DIR || path.join(os.homedir(), ".openclaw"), "vimpel-tui-usage");
  } catch { return null; }
}

function fmtTokens(n: number): string {
  if (!isFinite(n) || n < 0) n = 0;
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1_000) return (n / 1_000).toFixed(1).replace(/\.0$/, "") + "k";
  return String(Math.round(n));
}

function fmtDur(ms: number): string {
  if (ms <= 0) return "now";
  const totalMin = Math.round(ms / 60000);
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  if (h <= 0) return `${m}m`;
  if (m === 0) return `${h}h`;
  return `${h}h ${m}m`;
}

function bar(pct: number): string {
  const clamped = Math.max(0, Math.min(1, pct));
  const filled = Math.round(clamped * BAR_WIDTH);
  return "█".repeat(filled) + "░".repeat(BAR_WIDTH - filled);
}

export function createUsageStore(filePath: string | null) {
  let data: StoreData = { version: 1, entries: [], sessions: {}, tier: DEFAULT_TIER };
  let dirty = false;
  let lastWrite = 0;
  let flushTimer: ReturnType<typeof setTimeout> | null = null;

  function load() {
    if (!filePath) return;
    try {
      const parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
      if (parsed && Array.isArray(parsed.entries) && parsed.sessions && typeof parsed.sessions === "object") {
        data = { version: 1, entries: parsed.entries, sessions: parsed.sessions, tier: tierById(parsed.tier).id };
      }
    } catch {}
  }
  load();

  function prune(now: number) {
    const cutoff = now - WEEK_MS;
    if (data.entries.some((e) => e.t < cutoff)) {
      data.entries = data.entries.filter((e) => e.t >= cutoff);
      dirty = true;
    }
  }

  function persist(force = false) {
    if (!filePath || !dirty) return;
    const now = Date.now();
    if (!force && now - lastWrite < 5000) {
      // the write is throttled: keep the change and flush it when the window opens,
      // so the last update of a session is never dropped on the floor
      if (!flushTimer) {
        flushTimer = setTimeout(() => { flushTimer = null; persist(true); }, 5000 - (now - lastWrite) + 50);
        (flushTimer as any).unref?.();
      }
      return;
    }
    try {
      prune(now);
      fs.mkdirSync(path.dirname(filePath), { recursive: true });
      // write beside the file and rename it over: a crash mid-write cannot leave a half-written usage.json
      const tmp = filePath + ".tmp";
      fs.writeFileSync(tmp, JSON.stringify(data));
      fs.renameSync(tmp, filePath);
      dirty = false;
      lastWrite = now;
    } catch {}
  }

  function recordInput(sid: string, input: number, opts: { thinking?: number; window?: number; model?: string } = {}, t = Date.now()) {
    const n = Math.round(Number(input) || 0);
    if (n <= 0) return;
    const rec = data.sessions[sid] ?? (data.sessions[sid] = { ctx: 0, window: 0, input: 0, updated: t });
    const win = opts.window && opts.window > 0 ? opts.window : rec.window;
    const cost = Math.round(n * thinkWeight(opts.thinking ?? 0) * ctxWeight(win) * modelWeight(opts.model ?? ""));
    data.entries.push({ t, sid, input: n, cost });
    rec.input += n;
    rec.cost = (rec.cost ?? 0) + cost;
    rec.updated = t;
    dirty = true;
    persist();
  }

  function recordMessage(sid: string, t = Date.now()) {
    const recent = data.entries.filter((e) => e.msg && e.t >= t - BURST_WINDOW_MS).length + 1;
    const cost = Math.round(MSG_COST * rateFactor(recent));
    data.entries.push({ t, sid, input: 0, cost, msg: true });
    const rec = data.sessions[sid] ?? (data.sessions[sid] = { ctx: 0, window: 0, input: 0, updated: t });
    rec.cost = (rec.cost ?? 0) + cost;
    rec.updated = t;
    dirty = true;
    persist();
  }

  let lastReplyMs = 0;
  function recordDuration(sid: string, ms: number, t = Date.now()) {
    const secs = Math.max(0, Math.min(DURATION_CAP_S, ms / 1000));
    if (secs <= 0) return;
    lastReplyMs = ms;
    const cost = Math.round(secs * SECOND_COST);
    data.entries.push({ t, sid, input: 0, cost });
    const rec = data.sessions[sid] ?? (data.sessions[sid] = { ctx: 0, window: 0, input: 0, updated: t });
    rec.cost = (rec.cost ?? 0) + cost;
    rec.updated = t;
    dirty = true;
    persist();
  }

  let live = { thinking: 0, window: 0 };
  function setLive(v: { thinking: number; window: number }) { live = v; }

  function recordCtx(sid: string, ctx: number, window: number, t = Date.now()) {
    const c = Math.round(Number(ctx) || 0);
    const w = Math.round(Number(window) || 0);
    if (c < 0) return;
    const rec = data.sessions[sid] ?? (data.sessions[sid] = { ctx: 0, window: 0, input: 0, updated: t });
    rec.ctx = c;
    if (w > 0) rec.window = w;
    rec.updated = t;
    dirty = true;
    persist();
  }

  function flush() { persist(true); }

  // "5h" clears only the last five hours, "week" clears everything the week counts,
  // "session" clears the per-chat counters. "all" is week + session
  function reset(scope: "5h" | "week" | "session" | "all" = "5h", sid?: string, now = Date.now()) {
    // "5h" clears the last five hours: the entries inside the window go, the older ones stay
    // (that is what resets the 5-hour meter, and leaves the week meter alone)
    if (scope === "5h") data.entries = data.entries.filter((e) => e.t < now - FIVE_HOURS_MS);
    if (scope === "week" || scope === "all") data.entries = [];
    if (scope === "session" || scope === "all") {
      data.sessions = {};
      // the session meter counts this chat's entries, so those go too
      if (sid) data.entries = data.entries.filter((e) => e.sid !== sid);
    }
    dirty = true;
    persist(true);
  }

  function getTier(): Tier { return tierById(data.tier); }
  function setTier(id: string) {
    data.tier = tierById(id).id;
    dirty = true;
    persist(true);
  }

  function getUsage(currentSid: string, now = Date.now()) {
    prune(now);
    const cutoff = now - FIVE_HOURS_MS;
    const inWindow = data.entries.filter((e) => e.t >= cutoff);
    const fiveUsed = inWindow.reduce((sum, e) => sum + (e.cost ?? e.input), 0);
    const weekStart = now - WEEK_MS;
    const weekEntries = data.entries.filter((e) => e.t >= weekStart);
    const weekUsed = weekEntries.reduce((sum, e) => sum + (e.cost ?? e.input), 0);
    const weekOldest = weekEntries.length ? Math.min(...weekEntries.map((e) => e.t)) : null;
    const weekResetsIn = weekOldest == null ? null : WEEK_MS - (now - weekOldest);
    const oldest = inWindow.length ? Math.min(...inWindow.map((e) => e.t)) : null;
    const fiveResetsIn = oldest == null ? null : FIVE_HOURS_MS - (now - oldest);

    const mine = data.sessions[currentSid];
    const myCtx = mine?.ctx ?? 0;
    const myWindow = mine?.window ?? 0;
    const myCtxPct = myWindow > 0 ? Math.min(1, myCtx / myWindow) : 0;
    const mineCost = inWindow.filter((e) => e.sid === currentSid).reduce((sum, e) => sum + (e.cost ?? e.input), 0);
    const otherSids = new Set(inWindow.filter((e) => e.sid !== currentSid && (e.cost ?? e.input) > 0).map((e) => e.sid));
    const otherCount = otherSids.size;
    const otherInput = fiveUsed - mineCost;
    const sessionUsed = mineCost;

    const t = tierById(data.tier);
    if (t.off) {
      const none = { used: 0, cap: 0, pct: 0, resetsIn: null };
      return {
        tier: t,
        five: none,
        week: none,
        session: { used: 0, cap: 0, pct: 0, myCtx, ctxPct: myCtxPct, otherInput, otherCount },
      };
    }
    return {
      tier: t,
      five: { used: fiveUsed, cap: t.five, pct: fiveUsed / t.five, resetsIn: fiveResetsIn },
      week: { used: weekUsed, cap: t.week, pct: weekUsed / t.week, resetsIn: weekResetsIn },
      session: { used: sessionUsed, cap: t.session, pct: sessionUsed / t.session, myCtx, ctxPct: myCtxPct, otherInput, otherCount },
    };
  }

  function renderUsage(currentSid: string, now = Date.now()): string {
    const u = getUsage(currentSid, now);
    if (u.tier.off) return "**usage insights** · off. pick a level with /level to show them";
    const lines: string[] = [];
    lines.push(`**usage insights** · ${u.tier.name}, across models and sessions`);
    const fivePct = Math.round(u.five.pct * 100);
    lines.push(`- 5-hour pace   [${bar(u.five.pct)}] ${fivePct}%${u.five.pct > 1 ? " - running hot" : ""}`);
    const fiveReset = u.five.resetsIn == null ? "window is empty" : `oldest drops off in ${fmtDur(u.five.resetsIn)}`;
    lines.push(`  ${fmtTokens(u.five.used)} / ${fmtTokens(u.five.cap)} tokens in · ${fiveReset}`);
    const sessPct = Math.round(u.session.pct * 100);
    lines.push(`- this chat     [${bar(u.session.pct)}] ${sessPct}%${u.session.pct > 1 ? " - running hot" : ""}`);
    const otherBit = u.session.otherCount > 0
      ? ` · ${fmtTokens(u.session.myCtx)} context here + ${fmtTokens(u.session.otherInput)} from ${u.session.otherCount} other session${u.session.otherCount === 1 ? "" : "s"}`
      : ` · ${fmtTokens(u.session.myCtx)} context here`;
    lines.push(`  ${fmtTokens(u.session.used)} / ${fmtTokens(u.session.cap)} tokens${otherBit}`);
    lines.push("- /reset-insights <5h|week|session|all> clears a window");
    return lines.join("\n");
  }

  // the usage panel on the rail: a section, one child per limit with its detail hanging under it,
  // then the settings. the label column is the same for every row so the meters line up
  function panel(currentSid: string): Component {
    return {
      render(width: number): string[] {
        const u = getUsage(currentSid);
        const w = Math.max(44, width);
        const cut = (t: string) => truncateToWidth(t, w);
        const LABEL = 10;
        const PCT = 5;
        const barW = Math.max(8, w - 4 - LABEL - 1 - PCT - 2);
        const tone = (pct: number) => (pct >= 1 ? redC : pct >= 0.6 ? yellowC : cyanC);
        const meter = (pct: number) => {
          const filled = Math.round(Math.max(0, Math.min(1, pct)) * barW);
          return tone(pct)("━".repeat(filled)) + dimC("─".repeat(barW - filled));
        };
        const pctCell = (pct: number) => {
          const p = (Math.round(pct * 100) + "%").padStart(PCT);
          return pct >= 1 ? redC(boldC(p)) : tone(pct)(p);
        };
        // a limit row: label, meter, percentage, all on the child grid
        const limit = (label: string, pct: number) =>
          cut(railRow(RAIL.branch, boldC(label.padEnd(LABEL)) + meter(pct) + " " + pctCell(pct)));
        // detail under a limit, on the same column as its meter
        const detail = (text: string) => cut(railRow(RAIL.line, " ".repeat(LABEL) + text));
        const note = (pct: number, text: string) => (pct > 1 ? yellowC("running hot, keep going") : dimC(text));

        if (u.tier.off) {
          return [
            cut(` ${RAIL.start} ${boldC("usage insights")} ${dimC("off")}`),
            cut(railRow(RAIL.line, dimC("no insights shown · /level brings them back"))),
            cut(railRow(RAIL.branch, dimC("esc close"))),
          ];
        }

        const five = u.five, week = u.week, sess = u.session;
        const fiveTxt = five.resetsIn == null ? "window is empty" : `oldest drops off in ${fmtDur(five.resetsIn)}`;
        const weekTxt = week.resetsIn == null ? "window is empty" : `oldest drops off in ${fmtDur(week.resetsIn)}`;
        const otherTxt = sess.otherCount > 0
          ? `${sess.otherCount} other chat${sess.otherCount === 1 ? "" : "s"} in this window`
          : "no other chats in this window";
        // level 0 is off, 1..5 are the effort names — the same list the slider shows
        const names = ["off", ...EFFORT_NAMES];
        const now = Date.now();
        const recent = data.entries.filter((e) => e.msg && e.t >= now - BURST_WINDOW_MS).length;
        const winTxt = live.window > 0 ? `${fmtTokens(live.window)} window ×${ctxWeight(live.window).toFixed(1)}` : "window ?";
        const thinkTxt = `thinking ${names[Math.round(live.thinking)] ?? "off"} ×${thinkWeight(live.thinking).toFixed(1)}`;
        const rateTxt = `${recent} msg${recent === 1 ? "" : "s"} in 10m ×${rateFactor(recent).toFixed(1)}`;
        const timeTxt = lastReplyMs > 0 ? `last reply ${(lastReplyMs / 1000).toFixed(0)}s` : "no reply yet";

        const out: string[] = [];
        // the section starts on the rail: the tier is the title, the scope sits at the right edge
        const head = `${boldC("usage insights")} ${dimC("· " + u.tier.name)}`;
        const scope = dimC("across models and sessions");
        const gap = Math.max(1, w - 3 - visibleWidth(head) - visibleWidth(scope));
        out.push(cut(` ${RAIL.start} ${head}${" ".repeat(gap)}${scope}`));

        out.push(limit("5-hour pace", five.pct));
        out.push(detail(note(five.pct, fiveTxt)));
        out.push(limit("week", week.pct));
        out.push(detail(note(week.pct, weekTxt)));
        out.push(limit("this chat", sess.pct));
        out.push(detail(note(sess.pct, `context ${Math.round(sess.ctxPct * 100)}% full · ${otherTxt}`)));

        out.push(cut(railRow(RAIL.line, "")));
        out.push(cut(railRow(RAIL.branch, dimC(thinkTxt + " · " + winTxt))));
        out.push(cut(railRow(RAIL.branch, dimC(rateTxt + " · " + timeTxt))));
        out.push(cut(railRow(RAIL.branch, dimC("/reset-insights <scope> · esc close"))));
        return out;
      },
      invalidate() {},
    };
  }

  return { recordInput, recordMessage, recordDuration, setLive, recordCtx, flush, reset, getUsage, renderUsage, panel, getTier, setTier };
}

