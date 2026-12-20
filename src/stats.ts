import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

// daily prompt and token totals, kept in the data folder's usage.json
// ($VIMPEL_DATA_DIR, else $PCCHAT_DATA, else $PCCHAT_DIR, else ~/.pcchat)
type Day = { prompts: number; in: number; out: number };
type StatsFile = { version: 1; days: Record<string, Day> };

const DATA = process.env.VIMPEL_DATA_DIR || process.env.PCCHAT_DATA || process.env.PCCHAT_DIR || path.join(os.homedir(), ".pcchat");
const FILE = path.join(DATA, "usage.json");
let data: StatsFile = { version: 1, days: {} };

try {
  const parsed = JSON.parse(fs.readFileSync(FILE, "utf8"));
  if (parsed && parsed.days && typeof parsed.days === "object") data = { version: 1, days: parsed.days };
} catch {}

const DAY_MS = 86400000;
const keyOf = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const startOf = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate());

function today(): Day {
  const k = keyOf(new Date());
  return (data.days[k] ??= { prompts: 0, in: 0, out: 0 });
}

function save(): void {
  try {
    fs.mkdirSync(path.dirname(FILE), { recursive: true });
    fs.writeFileSync(FILE, JSON.stringify(data, null, 2));
  } catch {}
}

export function recordPrompt(): void {
  today().prompts += 1;
  save();
}

export function recordTokens(input: number, output: number): void {
  const d = today();
  d.in += Math.max(0, Math.round(input) || 0);
  d.out += Math.max(0, Math.round(output) || 0);
  save();
}

// consecutive days with at least one prompt, counting back from today (or yesterday if today is empty)
function streak(now: Date): number {
  let n = 0;
  const cur = startOf(now);
  if (!data.days[keyOf(cur)]?.prompts) cur.setDate(cur.getDate() - 1);
  while (data.days[keyOf(cur)]?.prompts) {
    n++;
    cur.setDate(cur.getDate() - 1);
  }
  return n;
}

const fmt = (n: number) => (n >= 1e6 ? (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M" : n >= 1e3 ? (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k" : String(n));

// GitHub-style grid: one column per week (oldest left), rows Mon..Sun, last column is the current week
export function renderStats(weeks = 12, now = new Date()): string[] {
  const t = startOf(now);
  const dow = (t.getDay() + 6) % 7;
  const thisMon = new Date(t.getTime() - dow * DAY_MS);
  // use calendar arithmetic so DST changes don't shift the grid
  const start = new Date(thisMon.getFullYear(), thisMon.getMonth(), thisMon.getDate() - (weeks - 1) * 7);

  const cellVal = (d: Date): number | null => {
    if (d > t) return null;
    const day = data.days[keyOf(d)];
    return day ? day.in + day.out : 0;
  };

  const values: number[] = [];
  for (let w = 0; w < weeks; w++) for (let r = 0; r < 7; r++) {
    const v = cellVal(new Date(start.getFullYear(), start.getMonth(), start.getDate() + w * 7 + r));
    if (v && v > 0) values.push(v);
  }
  values.sort((a, b) => a - b);
  const q = (p: number) => (values.length ? values[Math.min(values.length - 1, Math.floor(values.length * p))] : 0);
  const [q1, q2, q3] = [q(0.25), q(0.5), q(0.75)];
  const glyph = (v: number | null): string => {
    if (v === null) return " ";
    if (v === 0) return "·";
    if (v >= q3) return "█";
    if (v >= q2) return "▓";
    if (v >= q1) return "▒";
    return "░";
  };

  const dayNames = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const lines: string[] = [];
  // header with week numbers, aligned to 2-char columns
  const header = Array.from({ length: weeks }, (_, i) => {
    const w = String(i + 1);
    // right-align in 2 chars so W1/W10 line up with glyphs
    return w.padStart(2, " ");
  }).join(" ");
  lines.push(`      ${header}`);
  for (let r = 0; r < 7; r++) {
    let row = `  ${dayNames[r]} `;
    for (let w = 0; w < weeks; w++) {
      const d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + w * 7 + r);
      row += glyph(cellVal(d)) + " ";
    }
    lines.push(row.replace(/\s+$/, ""));
  }
  lines.push(`  less ${"░▒▓█"} more`);

  let prompts = 0, inTok = 0, outTok = 0, active = 0;
  const cutoff = new Date(start.getFullYear(), start.getMonth(), start.getDate());
  for (const [k, day] of Object.entries(data.days)) {
    const [y, m, d] = k.split("-").map(Number);
    const when = new Date(y, m - 1, d);
    if (when < cutoff || when > t) continue;
    prompts += day.prompts;
    inTok += day.in;
    outTok += day.out;
    if (day.prompts > 0) active++;
  }
  lines.push("");
  lines.push(`  prompts ${prompts} · active days ${active}/${weeks * 7} · streak ${streak(now)}d`);
  lines.push(`  tokens in ${fmt(inTok)} · out ${fmt(outTok)}`);
  return lines;
}
