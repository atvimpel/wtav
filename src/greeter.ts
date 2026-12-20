import { execSync, type ExecSyncOptionsWithStringEncoding } from "node:child_process";
import * as path from "node:path";
import { CFG, darkPalette, terminalInk } from "./theme.ts";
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
  const clock = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const git = gitState();

  const dir = path.basename(process.cwd());
  const asks = greet.endsWith("?");
  const base = greet.replace(/[?.]$/, "");
  const line = [`${base}, ${user}${asks ? "?" : "."}`, dir, git, clock].filter(Boolean).join(" · ");
  cache.bucket = bucket;
  cache.text = line;
  return cache.text;
}

export function ocGreeterBlock(now?: Date): string {
  const text = ocGreeting(now);
  const cut = text.indexOf(" · ");
  const greet = cut < 0 ? text : text.slice(0, cut);
  const meta = cut < 0 ? "" : text.slice(cut + 3);
  const accent = terminalInk(darkPalette().accent);
  // the greeting is a section on the rail: the brand is the start node, the greeting hangs off it
  const brand = `${accent(RAIL.nodeNow)} \x1b[1m${CFG.brand}\x1b[22m \x1b[38;2;255;154;60m▌\x1b[39m${CFG.version ? ` \x1b[2m${CFG.version}\x1b[22m` : ""}`;
  const greetLine = `\x1b[1m${greet}\x1b[22m`;
  const metaLine = meta ? `\x1b[2m${meta}\x1b[22m` : "";
  const tip = `\x1b[2m${ocSessionTip()}\x1b[22m`;
  const lines = [` ${brand}`, ` ${RAIL.line}`, ` ${RAIL.branch} ${greetLine}`];
  if (metaLine) lines.push(` ${RAIL.line}  ${metaLine}`);
  lines.push(` ${RAIL.line}`, ` ${RAIL.line}  ${tip}`);
  return lines.join("\n");
}
