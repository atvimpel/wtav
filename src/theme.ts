import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

// config.json in the data folder ($VIMPEL_DATA_DIR, else $PCCHAT_DATA, else $PCCHAT_DIR, else ~/.pcchat): { "username": "...", "version": "..." }
function loadPcchatConfig(): { username?: string; version?: string } {
  try {
    const dir = process.env.VIMPEL_DATA_DIR || process.env.PCCHAT_DATA || process.env.PCCHAT_DIR || path.join(os.homedir(), ".pcchat");
    const parsed = JSON.parse(fs.readFileSync(path.join(dir, "config.json"), "utf8"));
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch { return {}; }
}
const PCCHAT = loadPcchatConfig();

export interface Palette {
  text: string; dim: string; accent: string; accentSoft: string;
  border: string; userBg: string; userText: string; systemText: string;
  toolPendingBg: string; toolSuccessBg: string; toolErrorBg: string;
  toolTitle: string; toolOutput: string; quote: string; quoteBorder: string;
  code: string; codeBlock: string; codeBorder: string; link: string;
  error: string; success: string; heading: string; body: string;
  metadata: string; label: string;
  // whole-screen colours (set with OSC 10/11, so the terminal background changes too); absent means the terminal's own
  bg?: string; fg?: string;
  // a light background: the animations and greys flip to dark tones
  light?: boolean;
  // animation colour stops as [r, g, b]: the thinking heat, the hypercode charge and the ultra bolt
  hot?: [number, number, number][]; charged?: [number, number, number][]; bolt?: [number, number, number][];
  // the bolt glyph colour (SGR)
  warm?: string;
}

export const PALETTES: Record<string, Palette> = {
  terminal: {
    text: "", dim: "dim", accent: "", accentSoft: "", border: "dim", userBg: "", userText: "", systemText: "dim",
    toolPendingBg: "", toolSuccessBg: "", toolErrorBg: "", toolTitle: "", toolOutput: "dim", quote: "dim", quoteBorder: "dim",
    code: "", codeBlock: "", codeBorder: "dim", link: "", error: "31", success: "", heading: "", body: "", metadata: "dim", label: "",
  },
};

// the colour schemes the settings menu offers. "terminal" keeps the terminal's own colours; every other scheme
// sets the screen background and text colour, plus the accent colours. values are SGR codes (16-colour, 38;5;n or 38;2;r;g;b)
const rgb = (hex: string) => `38;2;${parseInt(hex.slice(1, 3), 16)};${parseInt(hex.slice(3, 5), 16)};${parseInt(hex.slice(5, 7), 16)}`;
const triple = (hex: string): [number, number, number] =>
  [parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16)];
interface SchemeSpec {
  bg: string; fg: string; accent: string; link: string; success: string; error: string; codeBorder: string;
  light?: boolean; warm?: string;
}
// hex colours for the screen; SGR codes for the accents
const scheme = (o: SchemeSpec): Partial<Palette> => ({
  bg: o.bg, fg: o.fg, light: !!o.light, warm: o.warm,
  accent: o.accent, link: o.link, codeBorder: o.codeBorder, success: o.success, error: o.error,
});
const hexAccent = (o: { accent: string; link: string; success: string; error: string; codeBorder: string }) => ({
  accent: rgb(o.accent), link: rgb(o.link), success: rgb(o.success), error: rgb(o.error), codeBorder: rgb(o.codeBorder),
});
const SCHEME_COLOURS: Record<string, Partial<Palette>> = {
  dark: scheme({ bg: "#111418", fg: "#d0d4dc", accent: "36", link: "36", codeBorder: "36", success: "32", error: "31" }),
  light: scheme({ bg: "#fbfbf9", fg: "#222428", accent: "34", link: "34", codeBorder: "34", success: "32", error: "31", light: true, warm: "38;5;166" }),
  "solarized dark": scheme({ bg: "#002b36", fg: "#839496", accent: "38;5;37", link: "38;5;33", codeBorder: "38;5;37", success: "38;5;64", error: "38;5;160" }),
  "solarized light": scheme({ bg: "#fdf6e3", fg: "#657b83", accent: "38;5;33", link: "38;5;33", codeBorder: "38;5;33", success: "38;5;64", error: "38;5;160", light: true, warm: "38;5;166" }),
  "tokyo night": scheme({ bg: "#1a1b26", fg: "#c0caf5", accent: "38;5;111", link: "38;5;117", codeBorder: "38;5;111", success: "38;5;114", error: "38;5;203" }),
  "gruvbox dark": { bg: "#282828", fg: "#ebdbb2", light: false, ...hexAccent({ accent: "#8ec07c", link: "#83a598", success: "#b8bb26", error: "#fb4934", codeBorder: "#fabd2f" }) },
  "gruvbox light": { bg: "#fbf1c7", fg: "#3c3836", light: true, warm: "38;2;175;58;3", ...hexAccent({ accent: "#076678", link: "#076678", success: "#79740e", error: "#9d0006", codeBorder: "#b57614" }) },
  nord: { bg: "#2e3440", fg: "#d8dee9", ...hexAccent({ accent: "#88c0d0", link: "#81a1c1", success: "#a3be8c", error: "#bf616a", codeBorder: "#8fbcbb" }) },
  dracula: { bg: "#282a36", fg: "#f8f8f2", ...hexAccent({ accent: "#bd93f9", link: "#8be9fd", success: "#50fa7b", error: "#ff5555", codeBorder: "#ff79c6" }) },
  "one dark": { bg: "#282c34", fg: "#abb2bf", ...hexAccent({ accent: "#61afef", link: "#56b6c2", success: "#98c379", error: "#e06c75", codeBorder: "#c678dd" }) },
  "rose pine": { bg: "#191724", fg: "#e0def4", ...hexAccent({ accent: "#c4a7e7", link: "#9ccfd8", success: "#f6c177", error: "#eb6f92", codeBorder: "#ebbcba" }) },
  "catppuccin mocha": { bg: "#1e1e2e", fg: "#cdd6f4", ...hexAccent({ accent: "#89b4fa", link: "#89dceb", success: "#a6e3a1", error: "#f38ba8", codeBorder: "#cba6f7" }) },
  "catppuccin latte": { bg: "#eff1f5", fg: "#4c4f69", light: true, warm: "38;2;254;100;11", ...hexAccent({ accent: "#1e66f5", link: "#04a5e5", success: "#40a02b", error: "#d20f39", codeBorder: "#8839ef" }) },
  "github light": { bg: "#ffffff", fg: "#1f2328", light: true, warm: "38;2;154;103;0", ...hexAccent({ accent: "#0969da", link: "#0969da", success: "#1a7f37", error: "#cf222e", codeBorder: "#8250df" }) },
  "high contrast": { bg: "#000000", fg: "#ffffff", text: "97", dim: "37", quote: "37", accent: "1;96", link: "1;94", codeBorder: "1;96", success: "1;92", error: "1;91" },
};
export const COLOR_SCHEMES = ["terminal", ...Object.keys(SCHEME_COLOURS)];
for (const [name, colours] of Object.entries(SCHEME_COLOURS)) {
  PALETTES[name] = { ...PALETTES.terminal, ...colours } as Palette;
}
// the plain text, dim and grey tokens of each scheme come from its background and text colour, so the composer,
// the chat bar and the menus take the scheme's colours instead of the terminal's own. the grey sits 45% of the way
// from the text to the background
const mixHex = (a: string, b: string, t: number): string => {
  const ca = triple(a), cb = triple(b);
  return "#" + ca.map((v, i) => Math.round(v + (cb[i] - v) * t).toString(16).padStart(2, "0")).join("");
};
for (const name of Object.keys(SCHEME_COLOURS)) {
  const p = PALETTES[name];
  if (p.bg && p.fg) {
    p.text = rgb(p.fg);
    p.dim = rgb(mixHex(p.fg, p.bg, 0.45));
    p.quote = p.dim;
  }
}

const ORANGE_IDX = [196, 197, 202, 203, 208, 209, 214, 215, 220, 221, 222,
                    221, 220, 215, 214, 209, 208, 203, 202, 197];
export const ORANGE_RAMP: string[] = ORANGE_IDX.map((n) => `38;5;${n}`);

export function terminalInk(spec: string | undefined): (s: string) => string {
  const v = String(spec ?? "").trim();
  if (!v) return (s: string) => s;
  if (v === "dim") return (s: string) => `\x1b[2m${s}\x1b[22m`;
  // a spec can carry more than a colour ("1;96" is bold cyan): every attribute it sets
  // has to be closed again, or the rest of the terminal keeps the bold
  const close = (codes: string, tail: string): string => {
    const parts = codes.split(";").map((p) => Number(p));
    let out = tail;
    if (parts.includes(1) || parts.includes(2)) out = "\x1b[22m" + out;
    if (parts.includes(3)) out = "\x1b[23m" + out;
    if (parts.includes(4)) out = "\x1b[24m" + out;
    return out;
  };
  if (v.startsWith("bg:")) {
    const codes = v.slice(3);
    return (s: string) => `\x1b[${codes}m${s}${close(codes, "\x1b[49m")}`;
  }
  if (/^[\d;]+$/.test(v)) return (s: string) => `\x1b[${v}m${s}${close(v, "\x1b[39m")}`;
  return (s: string) => s;
}

function loadPrices(): Record<string, { in?: number; out?: number; input?: number; output?: number }> {
  try {
    const raw = process.env.OC_PRICES_JSON;
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch { return {}; }
}

export const CFG = {
  // display name shown in the splash and UI; internal ids (data dirs, env vars, service) stay "vimpel"
  brand: "wtav",
  username: typeof PCCHAT.username === "string" ? PCCHAT.username : "",
  version: typeof PCCHAT.version === "string" ? PCCHAT.version : "",
  prices: loadPrices(),
  receiptIndent: 2,
  // /settings: the colour scheme (a name from COLOR_SCHEMES) and whether a message sent mid-reply waits or goes straight in
  colorScheme: "terminal",
  queuedMessages: "queue" as "queue" | "send-immediately",
  // thinking and hypercode animations: fast, medium, slow or off (frozen)
  animationSpeed: "medium" as "fast" | "medium" | "slow" | "off",
  // "terminal" keeps earlier output in the terminal's scrollback; "app" uses the app's own scrolling viewport
  scrolling: "terminal" as "terminal" | "app",
  // the start screen (the vimpel and greeting) at the top of a new chat
  startScreen: true,
  // the bar under the composer: which items show (missing means on)
  statusLine: {} as Record<string, boolean>,
  receiptTimeline: true,
  receiptGlyph: "\u25b0",
  receiptLegend: true,
  receiptVia: "auto" as "auto" | "always" | "never",
  // /settings defaults for a new chat: tool calls hide | show | expand, thinking hide | collapse | expand
  toolCalls: "show" as "hide" | "show" | "expand",
  thinkingBlocks: "collapse" as "hide" | "collapse" | "expand",
  // a failed tool call stays visible even when tool calls are hidden
  keepFailedTools: true,
  glyphPack: (process.env.OC_GLYPH_PACK as string) || "blocks",
  loaderFrames: ["◐", "◓", "◑", "◒"] as string[],
  sparkGlyphs: "pack" as string,
  diffSplitMin: 140,
  inlineDiff: "auto" as "auto" | true | false,
  groupMin: 3,
  groupTools: false,
  outputCollapseThreshold: 0,
  maxCollapseLines: 5,
  agentPulseDot: true,
  vimStatusBar: true,
  vimStatusMode: true,
  vimStatusTokens: true,
  vimStatusCost: true,
  vimStatusClock: true,
  vimStatusGit: true,
  vimStatusProject: true,
  // ---- chat bar (composer) — patch "Vimpel composer design" + "chat bar border" ----
  inputCounter: true,
  inputBudget: 2000,
  tokenEstimate: true,
  multiLineIndicator: true,
  pasteIndicator: true,
  pasteTimeout: 2000,
  cmdPrefix: true,
  barMargin: 0,
  cmdPrefixColor: "",
  terminalTitle: true,
  bellAfterMs: 30000,
  notifyOnCompletion: true,
  notifyAfterMs: 20000,
  focusReporting: true,
  awayDigest: true,
  awayMinMs: 600000,
  toastPatterns: ["^model\\b.*\\b(set|switch|chang)", "\\bcop(y|ied)\\b", "\\brenam", "^session (label|name)"],
  toastSwallow: true,
  yaps: [
    "hiya! what are we building today?", "throw me a problem, the weirder the better",
    "i brought a terminal and SO much enthusiasm", "your move! i'll bring the tools",
    "type / and see what i can do", "ctrl+x folds the tool details if it gets busy",
    "ctrl+t shows what i was thinking, nosy", "ctrl+f finds the line that started it all",
    "small prompt, big fun", "let's make the computer work for its electricity",
    "no ceremony, just vibes and code", "i can be quick. i can also show my working",
  ],
  closers: ["see ya! the terminal goes quiet", "bye for now, go rest those eyes", "until the next fun problem", "tidier than we found it, nice", "ctrl+c with a little wave", "go stretch, you've earned it"],
  completionVerbs: ["all done, nice one!", "that's a wrap!", "clean run, love it", "boom, sorted", "done and dusted", "ta-da! what's next?", "tidied up nicely", "we're cooking nowww", "neat, that's in the bag", "the machine delivers"],
  toolVerbs: {
    "read": ["reading the fine print", "following the paper trail", "peeking under the hood", "eyes on the source", "dusting off the files"],
    "write": ["putting thought to disk", "making it official", "ink to filesystem", "drafting the next move"],
    "edit|apply_patch": ["precision surgery", "making the diff behave", "one careful cut", "straightening the wiring", "less chaos, more craft"],
    "bash|exec|process": ["asking the shell nicely", "letting the terminal cook", "rattling the pipes", "hands on the machinery"],
    "code_execution": ["testing the theory", "science, but reproducible", "checking the landing", "running the numbers"],
    "web_search": ["out past the local filesystem", "consulting the wider world", "following a lead", "trawling the signal"],
    "web_fetch|api": ["waiting on the wire", "bringing back the bytes", "knocking on the endpoint", "pulling the thread"],
    "browser|canvas": ["taking the scenic route through the web", "driving the browser", "clicking with intent"],
    "image": ["reading the pixels", "inspecting the evidence", "looking closer"],
    "image_generate": ["teaching pixels some manners", "building a picture from a thought", "mixing light and math"],
    "pdf": ["turning pages without the paper cuts", "working through the document", "reading the tiny print"],
    "memory_search|memory_get": ["checking the memory shelves", "retracing our steps", "looking up the old notes"],
    "cron": ["setting the clockwork", "tending the schedule", "putting time to work"],
    "sessions_list|sessions_send|sessions_history|sessions_spawn|sessions_yield|subagents|agents_list|transcripts": ["getting the crew in sync", "passing the baton", "checking in with the other minds"],
    "message": ["sending it down the line", "composing the signal", "putting words in motion"],
    "update_plan|get_goal|create_goal|update_goal": ["plotting the route", "turning the mess into a plan", "finding the next rung"],
    "music_generate|video_generate|tts": ["opening the little studio", "tuning the output", "setting the scene"],
    "nodes|gateway": ["checking the connection", "tapping the wire", "calling home"],
    "attach": ["bringing the file aboard", "checking the payload"],
    "session_status": ["taking the system's pulse", "checking the gauges"],
    "skill_workshop": ["at the workbench", "sharpening the toolkit"],
    "_default": ["working the problem", "turning the gears", "making a little progress", "on it; one thing at a time"],
  } as Record<string, string[]>,
};

// settings.json in the data folder: changes made in /settings, applied over the defaults above
function settingsFile(): string {
  const dir = process.env.VIMPEL_DATA_DIR || process.env.PCCHAT_DATA || process.env.PCCHAT_DIR || path.join(os.homedir(), ".pcchat");
  return path.join(dir, "settings.json");
}
const SAVED: Record<string, unknown> = (() => {
  try {
    const p = JSON.parse(fs.readFileSync(settingsFile(), "utf8"));
    return p && typeof p === "object" ? p : {};
  } catch { return {}; }
})();
for (const [k, v] of Object.entries(SAVED)) if (k in CFG) (CFG as any)[k] = v;

// a function run when a setting changes, for settings that need the app to act (for example, switching the screen)
const listeners: Record<string, ((v: unknown) => void)[]> = {};
export function onSettingChange(key: string, fn: (v: unknown) => void): void {
  (listeners[key] ??= []).push(fn);
}

// takes effect at once (the composer and receipt read CFG on every render) and is kept for next time
export function setSetting(key: string, value: unknown): void {
  (CFG as any)[key] = value;
  SAVED[key] = value;
  for (const fn of listeners[key] ?? []) { try { fn(value); } catch {} }
  if (key === "colorScheme") paintTerminal();
  try {
    fs.mkdirSync(path.dirname(settingsFile()), { recursive: true });
    fs.writeFileSync(settingsFile(), JSON.stringify(SAVED, null, 2));
  } catch {}
}

export function paletteName(): string { return PALETTES[CFG.colorScheme] ? CFG.colorScheme : "terminal"; }

// the colours the animations and greys use, read from the current scheme so they follow it
const DEFAULT_STOPS = {
  hot: [[242, 54, 37], [255, 154, 60], [255, 209, 102]],
  charged: [[52, 211, 153], [190, 242, 100]],
  bolt: [[255, 209, 102], [255, 154, 60], [255, 209, 102]],
} as const;
function stops(kind: "hot" | "charged" | "bolt"): [number, number, number][] {
  const p = PALETTES[paletteName()];
  const own = p[kind];
  const base = (own && own.length ? own : DEFAULT_STOPS[kind]) as [number, number, number][];
  // on a light background the same colours sit too bright, so they are darkened
  return p.light ? base.map(([r, g, b]) => [Math.round(r * 0.72), Math.round(g * 0.72), Math.round(b * 0.72)] as [number, number, number]) : base;
}
export const hotStops = () => stops("hot");
export const chargedStops = () => stops("charged");
export const boltStops = () => stops("bolt");
// the bolt glyph colour
export function warmSgr(): string { return PALETTES[paletteName()].warm || "38;5;214"; }
// the grey shimmer's two ends as [r, g, b]: the scheme's dim grey and its text colour, so it sits on the theme.
// the terminal scheme keeps its own greys
export function greyPair(): [[number, number, number], [number, number, number]] {
  const p = PALETTES[paletteName()];
  if (p.bg && p.fg) return [triple(mixHex(p.fg, p.bg, 0.45)), triple(p.fg)];
  return [[96, 96, 96], [220, 220, 220]];
}

// paints the screen background and text colour (OSC 10/11) for the current scheme, and gives them back on exit.
// terminals that do not support OSC 10/11 keep their own colours
export function paintTerminal(): void {
  if (!process.stdout.isTTY) return;
  const p = PALETTES[paletteName()];
  try {
    process.stdout.write(p.bg ? `\x1b]11;${p.bg}\x07` : "\x1b]111\x07");
    process.stdout.write(p.fg ? `\x1b]10;${p.fg}\x07` : "\x1b]110\x07");
  } catch {}
}
if (process.stdout.isTTY) process.once("exit", () => { try { process.stdout.write("\x1b]111\x07\x1b]110\x07"); } catch {} });

// animation clock: the frame timers read these, so the speed setting applies to all of them
const ANIM_FACTOR: Record<string, number> = { fast: 0.5, medium: 1, slow: 2, off: 1 };
export function animMs(ms: number): number { return Math.round(ms * (ANIM_FACTOR[CFG.animationSpeed] ?? 1)); }
export function animOn(): boolean { return CFG.animationSpeed !== "off"; }
export function animClock(): number { return CFG.animationSpeed === "off" ? 0 : Date.now(); }
export function darkPalette(): Palette { return PALETTES[paletteName()]; }
export function detectLightTerminal(): boolean { return process.env.OC_LIGHT === "1"; }

export const OC_GLYPH_PACKS: Record<string, { spark: string; loader: string[] | null }> = {
  braille: { spark: "⠀⡀⡄⡆⡇⣇⣧⣿", loader: ["⠁⠃⠇⠏⠟⠿⠟⠏", "⠃⠇⠏⠟⠿⠟⠏⠁", "⠇⠏⠟⠿⠟⠏⠁⠃", "⠏⠟⠿⠟⠏⠁⠃⠇", "⠟⠿⠟⠏⠁⠃⠇⠏", "⠿⠟⠏⠁⠃⠇⠏⠟", "⠟⠏⠁⠃⠇⠏⠟⠿", "⠏⠁⠃⠇⠏⠟⠿⠟"] },
  blocks: { spark: "▁▂▃▄▅▆▇█", loader: null },
  minimal: { spark: "·······●", loader: ["····●···", "·····●··", "······●·", "·······●", "●·······", "·●······", "··●·····", "···●····"] },
  ascii: { spark: ".:-=+*#@", loader: ["[>       ]", "[=>      ]", "[==>     ]", "[===>    ]", "[====>   ]", "[=====>  ]", "[======> ]", "[=======>]"] },
};
export function ocGlyphPack() { return OC_GLYPH_PACKS[CFG.glyphPack] || OC_GLYPH_PACKS.braille; }
export function ocLoaderFrames(): string[] {
  const own = CFG.loaderFrames;
  if (Array.isArray(own) && own.length) return own;
  const pack = ocGlyphPack();
  if (Array.isArray(pack.loader)) return pack.loader;
  const bars = pack.spark || "▁▂▃▄▅▆▇█";
  return Array.from({ length: 8 }, (_, k) => Array.from({ length: 8 }, (_, i) => bars[Math.round((bars.length - 1) / 2 + (bars.length - 1) / 2 * Math.sin((i + k) * Math.PI / 4))]).join(""));
}

export const ocRand = (n: number) => Math.floor(Math.random() * n);
export function ocDur(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return s + "s";
  const m = Math.floor(s / 60);
  if (m < 60) return m + "m " + String(s % 60).padStart(2, "0") + "s";
  return Math.floor(m / 60) + "h " + String(m % 60).padStart(2, "0") + "m";
}
export function ocDurFine(ms: number): string { return ms < 60000 ? (ms / 1000).toFixed(1) + "s" : ocDur(ms); }
export function ocTokFmt(n: number): string { return n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, "") + "k" : String(n); }
export function ocUsd(x: number): string { return x < 0.01 ? "<$0.01" : "$" + (x < 10 ? x.toFixed(x < 0.1 ? 3 : 2) : x.toFixed(1)); }
export function ocAgo(ms: number): string {
  const m = Math.round(ms / 60000);
  if (m < 60) return m + "m";
  const h = Math.round(m / 60);
  return h < 48 ? h + "h" : Math.round(h / 24) + "d";
}
