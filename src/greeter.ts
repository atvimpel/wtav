import { execSync, type ExecSyncOptionsWithStringEncoding } from "node:child_process";
import * as path from "node:path";
import { truncateToWidth, type Component } from "@earendil-works/pi-tui";
import { CFG, darkPalette, hotStops, animClock, animMs, animOn } from "./theme.ts";
import { greyShimmer } from "./shimmer.ts";
import { RAIL } from "./layout.ts";

// title icon: a right-pointing triangle (U+25B6)
export const OC_ICON = "\u25B6";

const cache: { bucket: number | null; text: string } = { bucket: null, text: "" };

const pick = (...xs: string[]) => xs[Math.floor(Math.random() * xs.length)];

// one tip per session, so it stays put while you work
const TIPS = [
  "esc stops me mid-sentence · / for commands · ctrl+c bails out",
  "ctrl+t peeks at my thinking, if you're nosy",
  "/find <text> digs through the chat for you",
  "ctrl+g grabs the last code block, quick and easy",
  "/tuning is how hard i think and how fast i go",
  "/context shows what's packed into my head right now",
  "/depth hide, show or expand sets tool detail for this chat",
  "/progress shows the plan, or: next, finish, edit, clear",
];
const SESSION_TIP = pick(...TIPS);

export function ocSessionTip(): string {
  return SESSION_TIP;
}

function gitState(): string {
  try {
    const opts: ExecSyncOptionsWithStringEncoding = { cwd: process.cwd(), stdio: ["ignore", "pipe", "ignore"], encoding: "utf8" as const };
    const branch = execSync("git rev-parse --abbrev-ref HEAD", opts).trim();
    if (!branch) return "";
    const dirty = execSync("git status --porcelain", opts).trim().length > 0;
    return `${branch} ${dirty ? "●" : "✓"}`;
  } catch {
    return "";
  }
}

export function ocGreeting(now?: Date): string {
  const hour = (now ?? new Date()).getHours();
  const bucket = Math.floor(hour / 2) + (hour === 17 ? 100 : 0);
  if (cache.bucket === bucket) return cache.text;

  const user = CFG.username || process.env.USER || process.env.LOGNAME || process.env.USERNAME || "you";
  // options that ask something end in "?", the rest in "." after the name
  let greet: string;
  if (hour < 2) greet = pick("psst, still up?", "midnight coding, respect", "night owl spotted");
  else if (hour < 4) greet = pick("still up?? legend", "the 3am crew, hiii");
  else if (hour < 6) greet = pick("up before the birds??", "early bird mode activated");
  else if (hour < 8) greet = pick("morning! coffee first?", "rise and shine, sunshine", "hiya, early one");
  else if (hour < 12) greet = pick("morning! what are we breaking today?", "heyyy, morning", "how's the morning treating you?");
  else if (hour < 14) greet = pick("afternoon! lunch done yet?", "hiya, what's cooking?", "how's the day going so far?");
  else if (hour < 18) greet = pick("afternoon! back for more?", "heyyy, welcome back", "what's the plan this afternoon?");
  else if (hour < 22) greet = pick("evening! how was the day?", "hiya, evening crew", "wind down or fire up?");
  else greet = pick("night! one more thing?", "late one, huh");

  const d = now ?? new Date();
  // the clock and the git state are read fresh: the greeting is cached for a couple of hours,
  // the time of day is not
  const clock = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const git = gitState();

  const dir = path.basename(process.cwd());
  const asks = greet.endsWith("?");
  const base = greet.replace(/[?.]$/, "");
  const line = [`${base}, ${user}${asks ? "?" : "."}`, dir, git, clock].filter(Boolean).join(" · ");
  cache.bucket = bucket;
  cache.text = line;
  return line;
}

// the vimpel's bulb, the top of the rail: lit in the scheme's hottest colour, the rail runs down from it
function bulb(): string {
  const stops = hotStops();
  const [r, g, b] = stops[stops.length - 1];
  return `\x1b[38;2;${r};${g};${b}m${RAIL.nodeNow}\x1b[39m`;
}

// the poles and branches are the chat's own rail, so the start screen hangs off the same line the rest of the chat does
const ACCENT = (s: string) => {
  const accent = darkPalette().accent;
  return accent ? `\x1b[${accent}m${s}\x1b[39m` : s;
};

// the start screen: a bulb at the top, the rail running down from it, the name and greeting, the folder, git state and
// clock, and the tip at the foot of the rail. every line is cut to the terminal's width, so a narrow window clips
export function ocGreeterBlock(now?: Date): string {
  const cols = process.stdout.columns || 80;
  const fit = (line: string) => truncateToWidth(line, cols);
  const text = ocGreeting(now);
  const cut = text.indexOf(" · ");
  const greet = cut < 0 ? text : text.slice(0, cut);
  const meta = cut < 0 ? "" : text.slice(cut + 3);
  const version = CFG.version ? `  \x1b[2m${CFG.version}\x1b[22m` : "";
  const brand = `\x1b[1m${CFG.brand}\x1b[22m${version}`;
  const tip = `\x1b[2m${ocSessionTip()}\x1b[22m`;
  const line = ACCENT(RAIL.line);
  return [
    fit(` ${bulb()} ${brand}`),
    fit(` ${line} \x1b[1m${greet}\x1b[22m`),
    fit(` ${line} ${meta ? `\x1b[2m${meta}\x1b[22m` : ""}`),
    fit(` ${line}`),
    fit(` ${ACCENT(RAIL.last)} ${tip}`),
  ].join("\n");
}

// the launch card: the start screen with a loading line under it while the app connects. it stops on its own
// once finish() is called, and the greeter stays in place
export class LaunchCard implements Component {
  private done = false;
  private timer: ReturnType<typeof setInterval> | null = null;
  constructor(private redraw: () => void, private label = "getting things ready") {
    if (animOn()) this.timer = setInterval(() => this.redraw(), animMs(120));
  }
  finish(): void {
    if (this.done) return;
    this.done = true;
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    this.redraw();
  }
  render(width: number): string[] {
    const block = ocGreeterBlock().split("\n");
    if (this.done) return block;
    const frames = RAIL.frames;
    const frame = frames[Math.floor(animClock() / animMs(120)) % frames.length];
    const cols = process.stdout.columns || width || 80;
    return [...block, "", truncateToWidth(`  ${ACCENT(frame)} ${greyShimmer(this.label + "…")}`, cols)];
  }
  invalidate(): void {}
}
