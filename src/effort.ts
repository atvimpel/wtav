import type { SelectItem } from "@earendil-works/pi-tui";

export type EffortLevel = 0 | 1 | 2 | 3 | 4 | 5;

export interface EffortDef {
  v: EffortLevel;
  name: string;
  sub: string;
  rec?: boolean;
  warn?: string;
  // hidden: only reached by holding right on the slider
  hidden?: boolean;
}

export const EFFORTS: EffortDef[] = [
  { v: 1, name: "Low", sub: "quick answers, light thinking" },
  { v: 2, name: "Mid", sub: "the sweet spot, easy does it", rec: true },
  { v: 3, name: "Intense", sub: "ooh, let's really dig in" },
  { v: 4, name: "Extra", sub: "deep end, we're going deep", warn: "eats more of your budget" },
  { v: 5, name: "Hypercode", sub: "the top stop, unlocked by holding past Extra", hidden: true },
];

export const EFFORT_NAMES = ["Low", "Mid", "Intense", "Extra", "Hypercode"] as const;
export const EFFORT_SUBS = [
  "quick answers, light thinking",
  "the sweet spot, easy does it",
  "ooh, let's really dig in",
  "deep end, we're going deep",
  "full send, eats more of your budget",
] as const;

export const EFFORT_REASONING: (string | null)[] = [null, "low", "medium", "high", "high", "max"];

export function clampEffort(v: unknown): EffortLevel {
  const n = Math.max(0, Math.min(5, Number(v) || 0));
  return n as EffortLevel;
}

function stopFor(level: unknown): EffortDef | undefined {
  const v = clampEffort(level);
  return EFFORTS.find((e) => e.v === v);
}

export function effortName(level: unknown): string {
  return stopFor(level)?.name ?? "Low";
}

export function effortSub(level: unknown): string {
  return stopFor(level)?.sub ?? "quick answers, light thinking";
}

export function effortReasoning(level: unknown): string | null {
  return EFFORT_REASONING[clampEffort(level)] ?? null;
}

export function effortSettings(level: unknown): { thinking_level: EffortLevel; reasoning_effort?: string } {
  const l = clampEffort(level);
  const r = effortReasoning(l);
  return r ? { thinking_level: l, reasoning_effort: r } : { thinking_level: l };
}

export function effortSummary(level: unknown): string {
  const l = clampEffort(level);
  const r = effortReasoning(l);
  return `${effortName(l)} · reasoning_effort=${r ?? "(omitted)"}`;
}

export function parseEffort(input: string): EffortLevel | null {
  const q = String(input ?? "").trim().toLowerCase();
  if (!q) return null;
  // 5 (hypercode) is not typed; it is only reached by holding right on the slider
  if (/^[0-4]$/.test(q)) return Number(q) as EffortLevel;
  const byName: Record<string, EffortLevel> = {
    off: 0, none: 0,
    low: 1,
    medium: 2, med: 2, mid: 2, balanced: 2,
    high: 3, intense: 3,
    extra: 4, max: 4,
    // hypercode is not typed: it is only reached by holding right on the slider
  };
  return byName[q] ?? null;
}

export function effortPickerItems(): SelectItem[] {
  return EFFORTS.map((e) => {
    let desc = e.sub;
    if (e.rec) desc += " · Recommended";
    if (e.warn) desc += ` · ⚠ ${e.warn}`;
    return { value: String(e.v), label: e.name, description: desc };
  });
}

