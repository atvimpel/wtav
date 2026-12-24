import { truncateToWidth, type Component } from "@earendil-works/pi-tui";
import { hintLine, cyan } from "./style.ts";
import { darkPalette, terminalInk } from "./theme.ts";
import { RAIL, RAIL_CHILD, node, railRow } from "./layout.ts";
import { greyShimmer } from "./shimmer.ts";

export interface PlanState {
  steps: string[];
  current: number;
  status: string;
  note: string;
  // 1-based step numbers the user hopped over: kept in the list, struck through
  skipped: number[];
}

export function normalizePlan(p: any): PlanState | null {
  if (!p || typeof p !== "object") return null;
  const raw = Array.isArray(p.steps) ? p.steps : typeof p.steps === "string" ? p.steps.split("\n") : [];
  const steps = raw.map((s: unknown) => String(s).trim()).filter(Boolean);
  if (!steps.length) return null;
  return {
    steps,
    current: Number.parseInt(String(p.current ?? 0), 10) || 0,
    status: String(p.status ?? ""),
    note: String(p.note ?? ""),
    skipped: Array.isArray(p.skipped) ? p.skipped.map((v: unknown) => Number(v)).filter((v: number) => v > 0) : [],
  };
}

function stepClass(plan: PlanState, i: number): "done" | "now" | "todo" | "skipped" {
  const n = plan.steps.length;
  const l = plan.status === "done" ? n : clampCur(plan.current, n);
  if (plan.skipped.includes(i + 1)) return "skipped";
  if (plan.status === "done" || i + 1 < l) return "done";
  if (i + 1 === l) return "now";
  return "todo";
}
function clampCur(c: number, n: number): number {
  return Math.max(0, Math.min(c, n));
}

const sgr = (open: number, close: number) => (s: string) => `\x1b[${open}m${s}\x1b[${close}m`;
// read on each call, so the colours follow the scheme picked in /settings
const green = (s: string) => terminalInk(darkPalette().success)(s);
const red = (s: string) => terminalInk(darkPalette().error)(s);
const bold2 = sgr(1, 22), dim = sgr(2, 22);

const BASE = process.env.OC_URL || "http://127.0.0.1:8800";

export async function postPlan(
  sid: string,
  action: "next" | "skip" | "finish" | "clear" | "edit",
  extra: { steps?: string[] } = {},
): Promise<{ plan: unknown }> {
  const r = await fetch(`${BASE}/api/plan`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sid, action, ...extra }),
  });
  if (!r.ok) throw new Error(String(r.status));
  return (await r.json()) as { plan: unknown };
}

export class PlanBar implements Component {
  private plan: PlanState | null = null;
  open = false;
  // set by index.ts: is a reply running right now? the current step only shimmers while it is
  isActive: () => boolean = () => false;

  set(p: unknown) {
    this.plan = normalizePlan(p);
  }
  get(): PlanState | null {
    return this.plan;
  }
  toggle() {
    this.open = !this.open;
  }

  render(width: number): string[] {
    const p = this.plan;
    if (!p) return [];
    const n = p.steps.length;
    const done = p.status === "done";
    const blocked = p.status === "blocked";
    const l = done ? n : clampCur(p.current, n);

    const now = done ? "all steps done, you legend" : blocked ? "stuck on something, hmm" : l ? p.steps[l - 1] : "not started yet";
    const live = !done && !blocked && l > 0 && this.isActive();
    const nowStyled = live ? greyShimmer(now) : bold2(now);
    const chev = cyan(this.open ? "▾" : "▸");

    // closed: one line on the rail, no bar: just where things stand
    if (!this.open) return [truncateToWidth(railRow(RAIL.branch, `${chev} ${nowStyled}  ${dim(`(${l}/${n})`)}`), width)];

    const dot = done ? green(RAIL.node) : blocked ? red(RAIL.node) : l ? cyan(RAIL.nodeNow) : dim(RAIL.nodeOpen);
    const label = done ? "progress complete" : blocked ? "progress blocked" : "progress";
    const head = railRow(RAIL.branch, `${chev} ${dot} ${dim(label)}  ${nowStyled}  ${dim(`${l}/${n}`)}`);

    const lines = [truncateToWidth(head, width)];

    // each step is a node on the rail: filled when done, current when it's in hand, hollow when upcoming
    p.steps.forEach((text, i) => {
      const cls = stepClass(p, i);
      const glyph = cls === "done" ? green(node("done")) : cls === "now" ? cyan(node("now")) : cls === "skipped" ? dim("⊘") : dim(node("todo"));
      const body = cls === "done" ? dim(text) : cls === "skipped" ? dim(strike(text)) : cls === "now" ? (live ? greyShimmer(text) : bold2(cyan(text))) : text;
      const num = dim(String(i + 1).padStart(2) + ".");
      lines.push(truncateToWidth(`${RAIL_CHILD}${glyph} ${num} ${body}`, width));
    });
    if (p.note) lines.push(truncateToWidth(RAIL_CHILD + dim(p.note), width));
    lines.push(truncateToWidth(railRow(RAIL.line, hintLine(["/progress next", "skip", "edit", "clear"], width)), width));
    return lines;
  }

  invalidate() {}
}

function visibleLen(s: string): number {
  return s.replace(/\x1b\[[0-9;]*m/g, "").length;
}

// a skipped step stays readable but crossed out
const strike = (s: string) => `\x1b[9m${s}\x1b[29m`;
