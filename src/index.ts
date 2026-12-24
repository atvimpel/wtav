import {
  ProcessTerminal,
  TuiMainScreen,
  truncateToWidth,
  visibleWidth,
  type Component,
  type SelectItem,
} from "@earendil-works/pi-tui";
import { RAIL, RAIL_GUTTER, railGap } from "./layout.ts";
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, join } from "node:path";
import { ContextOverlay } from "./context-overlay.ts";
import { ChatView, parseGitStatus, pushPromptHistory } from "./chat.ts";
import { findImagePaths, imageMime, MAX_IMAGE_BYTES, clipboardImage, clipboardText } from "./attach.ts";
import { type ImageRef } from "./image-block.ts";
import { streamChat, uploadAttachment, type AttMeta, streamBus, postStop, postTouchpoint, waitForStop, newSid, listModels, listSessions, loadSession, getConfig, getContext, postConfig, postChatSettings, postQueue, injectQueue, getQueue, clearQueue, modelLabelFromList, listRewind, postRewind, listCommands, type ModelList, type SessionRow, type ChatEvent, type QueueRow } from "./client.ts";
import { openPicker, pickerOpen } from "./picker.ts";
import { CFG, ocDur, ocRand, ORANGE_RAMP, animMs, animOn, boltStops, warmSgr, paintTerminal, setSetting, onSettingChange } from "./theme.ts";
import { ocGreeterBlock, ocSessionTip, LaunchCard } from "./greeter.ts";
import { clampEffort, effortName, effortSettings, effortPickerItems, parseEffort, effortSummary, type EffortLevel } from "./effort.ts";
import { ChatBarChips, QueueBar, chatBarBorderColor, chatBarShortIds, type ChatBarSeg } from "./chatbar.ts";
import { Composer, normalizeKey } from "./composer.ts";
import { suggestFor, setCustomCommands, SLASH } from "./suggest.ts";
import { SettingsPanel } from "./settings.ts";
import { VERBOSE_FROM_TOOLS, VERBOSE_NAMES, type VerboseMode, type ThinkMode } from "./chat.ts";
import { EffortBoltPanel, ModePanel, chargedAt } from "./slider.ts";
import { Questionnaire, parseAsk, type AskQuestion } from "./questionnaire.ts";
import { spawn, spawnSync } from "node:child_process";
import { ocAwayDigest, ocSeenRead, ocSeenWrite } from "./receipt.ts";
import { PlanBar, postPlan } from "./plan.ts";
import { approvalFromEvent, postApprove, type ApprovalRequest } from "./permissions.ts";
import { createUsageStore, usageFile, TIERS } from "./usage.ts";
import { recordPrompt, recordTokens, renderStats } from "./stats.ts";

const usage = createUsageStore(usageFile());

// custom slash commands live in <data>/commands/*.md; fetched once the server is up
let customCmds: { name: string; description: string }[] = [];
void listCommands().then((cs) => { customCmds = cs; setCustomCommands(cs); }).catch(() => {});

let chatBarBusy = false;

const HELP = [
  "**commands:**",
  "- **/shell <command>** — run a command in your local shell; the output shows here and the agent doesn't see it",
  "- **/queue** — clear queued messages · Ctrl-Enter sends the oldest into the reply in progress",
  "- **/tpt <what you want>** — the agent uses your desktop to do that, for 15 min, locked to the vision model (Nemotron 3.5 Super VL) · **/tpt on [minutes] [observe|navigate|input]** sets the time and scopes (input = click and type, asked every time) · **/tpt off** ends it · **/tpt** shows what's on",
  "- **/history** — pick a past prompt to load it into the composer, edit it, and send it as a new message · esc cancels the edit",
  "- **/stats** — prompts and tokens in/out per day as a contribution grid, saved to the data folder's usage.json",
  "- **/rewind** — a snapshot of the workspace is saved before each turn; pick one to put the files back. undone files are rewritten, files added since are removed",
  "- **your own commands** — a markdown file in the data folder's commands/ becomes a slash command, e.g. commands/review.md -> **/review** · $ARGUMENTS is replaced by what you typed after it",
  "- **hooks** — executable scripts in the data folder's hooks/turn_start, pre_tool, post_tool and turn_end run on those events (JSON on stdin, cwd is the workspace) · a pre_tool hook exiting 2 blocks the call",
  "- **@file** — type @ in the composer to pick a file; its text is read into the prompt",
  "- **headless** — **vimpel -p \"do the thing\"** answers on stdout, no TUI · --json for events · --yolo to auto-approve · --sid <id> to continue a chat",
  "- **chat bar** — input border dims when idle, accent while the agent is busy · below the input: session · think · run status · current time, plus char count · ≈tok · +N more · 📋 paste flash · empty box shows a rotating hint",
  "- **Ctrl-o** — scroll mode · j/k lines · Ctrl-d/Ctrl-u half page · gg/G top/bottom · / find · q/Esc back to typing · mouse wheel works too, Shift-drag still selects\n",
  "- **Tab** — autocomplete below the input (slash commands on `/`, file paths elsewhere) · ↑↓ pick · Enter/Tab apply · Esc dismiss",
].join("\n");

const EXIT_TEXTS = [
  "later —",
  "done for now. see you next time.",
  "bye — your chats are saved.",
  "ok, shutting down. 👋",
];
const pickRandom = <T>(xs: T[]): T => xs[Math.floor(Math.random() * xs.length)];

// the window title: the app name, the chat it's showing, and a dot while a reply is running
let titleChat = "";
function setTitle(title: string) {
  if (!CFG.terminalTitle) return;
  process.stdout.write(`\x1b]0;${title}\x07`);
}
function refreshTitle() {
  const name = CFG.brand || "vimpel";
  const chat = titleChat.replace(/\s+/g, " ").trim();
  const dot = busy ? "● " : "";
  setTitle(chat ? `${dot}${chat} — ${name}` : `${dot}${name}`);
}
function copyOSC52(text: string) {
  const b64 = Buffer.from(text, "utf8").toString("base64");
  process.stdout.write(`\x1b]52;c;${b64}\x07`);
}

const DATA_DIR = process.env.VIMPEL_DATA_DIR || process.env.PCCHAT_DATA || process.env.PCCHAT_DIR || join(homedir(), ".pcchat");
const CRASH_LOG = join(DATA_DIR, "crash.log");
function writeCrashLog(kind: string, err: unknown) {
  try {
    mkdirSync(DATA_DIR, { recursive: true });
    const detail = err instanceof Error ? (err.stack || err.message) : String(err);
    const dims = `${process.stdout.columns ?? "?"}x${process.stdout.rows ?? "?"}`;
    appendFileSync(
      CRASH_LOG,
      `\n=== ${new Date().toISOString()} [${kind}] pid=${process.pid} tty=${dims} ===\n${detail}\n`,
      "utf8",
    );
  } catch {}
}

const terminal = new ProcessTerminal();
const tui = new TuiMainScreen(terminal);
// Send pi-tui render-overflow crash dumps to the persistent data dir instead of /tmp.
(tui as unknown as { logDirectory?: string }).logDirectory = DATA_DIR;
process.on("uncaughtException", (err) => {
  writeCrashLog("uncaughtException", err);
  try { tui.stop(); } catch {}
  try { process.stderr.write(`vimpel crashed — log saved to ${CRASH_LOG}\n${err?.stack || err}\n`); } catch {}
  process.exit(1);
});
process.on("unhandledRejection", (reason) => {
  writeCrashLog("unhandledRejection", reason);
});
// a full redraw clears the screen, which wipes what is above the app when the terminal keeps no scrollback. in terminal
// scrolling mode the app redraws only what changed; the app's own viewport can still force a full redraw
const redraw = () => tui.requestRender(CFG.scrolling === "app");
const view = new ChatView();
let agentModeName = "";   // the agent mode, when it is not the default
const chatBarState = {
  getText: (): string => {
    try {
      return editor.getText();
    } catch { return ""; }
  },
  getBottomSegs: (): ChatBarSeg[] => {
    // the status line: each item is on unless the settings menu turned it off
    const on = (k: string) => (CFG.statusLine as Record<string, boolean>)[k] !== false;
    const segs: ChatBarSeg[] = [];
    // while a run is going, its state is shown only in the rule above the composer
    // once a reply has finished, the bar shows just its result (time and tools are on the receipt)
    if (on("done") && !chatBarBusy && lastDone && lastDone.bits) segs.push({ p: 0, t: lastDone.isError ? "✗ error" : "✓ done", k: lastDone.isError ? "red" : "dim" });
    if (on("agent") && agent && showAgentInBar) segs.push({ p: -1, t: agent, k: "agent" });
    // the thinking level sits next to the name from 2 (Mid) up: below that the bar stays quiet.
    // at 5 (Hypercode) the label carries the charged shimmer, like the think segment does
    if (on("agent") && effort >= 2) segs.push({ p: -0.9, t: effortSegText(), k: "effort" });
    const boltText = boltSegText();
    if (on("bolt") && boltText) segs.push({ p: 1.5, t: boltText, k: "bolt" });
    if (on("thinking")) segs.push({ p: 2, t: thinkSegText(), k: "dim" });
    if (on("clock")) segs.push({ p: 0, t: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }), k: "dim" });
    if (on("incognito") && incognito) segs.push({ p: 3, t: "incognito · no images", k: "session" });
    // moved out of the old standalone status bar: active model and the run summary.
    // tokens in/out live only in run-status.ts's rule above the composer now — that one is
    // the accurate, live-updating count (it includes the in-flight streaming draft); this
    // spot was a stale cumulative snapshot sitting right next to it looking like a duplicate.
    if (on("mode") && agentModeName) segs.push({ p: 2.4, t: agentModeName, k: "dim" });
    if (on("model") && modelLabel) segs.push({ p: 2.6, t: modelLabel, k: "dim" });
    return segs;
  },
  getImages: (): string[] => pendingImages.map((p) => p.ref.name),
};
const chatBarChips = new ChatBarChips(chatBarState);
function ocStripLeadingPadding(line: string): string {
  let out = "";
  let i = 0;
  let seenVisible = false;
  while (i < line.length) {
    if (line[i] === "\x1b" && line[i + 1] === "[") {
      const j = line.indexOf("m", i);
      if (j < 0) break;
      out += line.slice(i, j + 1);
      i = j + 1;
      continue;
    }
    if (!seenVisible && line[i] === " ") { i++; continue; }
    seenVisible = true;
    out += line[i];
    i++;
  }
  return out;
}
class OcChatBarStrip implements Component {
  render(width: number): string[] {
    const lines = chatBarChips.render(width).filter((l) => visibleWidth(l) > 0);
    if (!lines.length) return [];
    return lines.map((l) => {
      // keep the leading padding: it is the rail inset (receipt lines are
      // " " + corner), and stripping it shifted this strip, and the toast
      // under it, one column left of the composer rail above
      const line = truncateToWidth(l, width);
      // a toast sits under this strip as the last branch of the same rail,
      // so the corner here becomes a tee while one is showing
      return view.toastManager.current ? line.replace(RAIL.foot, "┣━") : line;
    });
  }
  invalidate() { chatBarChips.invalidate?.(); }
}
const chatBarChipsStrip = new OcChatBarStrip();
class OcToastStrip implements Component {
  // toasts live at the very bottom, directly under the composer bar, as part
  // of the same connected block, on the same rail inset as the receipt
  // (" " + corner), instead of floating in the transcript.
  render(width: number): string[] {
    const lines = view.toastBar.render(width).filter((l) => visibleWidth(l) > 0);
    if (!lines.length) return [];
    // align the toast's corner under the composer rail's corner, measured
    // from the chips strip as rendered, so the two form one tree:
    //   ├─ 20:39 · think mid · ...
    //   └─ + model: ...
    const chips = chatBarChips.render(width).map((l) => l.replace(/\x1b\[[0-9;]*m/g, ""));
    // same indent as the composer foot above, then the receipt's last-child
    // lead (RAIL.last): " " + "└─" + " " + text, exactly rail(text, "last")
    let indent = RAIL_GUTTER;
    for (const l of chips) {
      const m = /^(\s*)\S/.exec(l);
      if (m) { indent = m[1]; break; }
    }
    return lines.map((l, i) => {
      const branch = i === 0 ? `${RAIL.last} ` : " ".repeat(RAIL.last.length + 1);
      const line = l.replace(/^((?:\x1b\[[0-9;]*m)*)\s*[⊢├└┤│╰╠┗┣][─━\s]*/, `$1${indent}${branch}`);
      return truncateToWidth(line, width);
    });
  }
  invalidate() { view.toastBar.invalidate?.(); }
}
const toastStrip = new OcToastStrip();
class OcComposerGap implements Component {
  // the gap above the composer is part of the rail, not a blank row that cuts it
  render(_width: number): string[] { return [railGap()]; }
  invalidate() {}
}
const composerGap = new OcComposerGap();
let ocScrollTop = 0;
let ocScrollStick = true;
// the title moves into the status bar, as its first element, when the greeter isn't on the page
function ocViewTop(lines: string[], h: number): number {
  const maxTop = Math.max(0, lines.length - h);
  return ocScrollStick ? maxTop : Math.min(Math.max(0, ocScrollTop), maxTop);
}
// blank rows above the first message, so the transcript does not start on the terminal's top edge
const CHAT_TOP_PAD = 1;
class OcScrollableChat implements Component {
  render(width: number): string[] {
    const lines = [...Array<string>(CHAT_TOP_PAD).fill(""), ...view.render(width)];
    const h = ocAvailableRows(width);
    // hand back at most h rows; the bottom components follow the transcript
    // no padding: a short transcript starts at the top of the screen and the composer follows
    // its last line down, the way a log grows, instead of sitting at the bottom edge
    const fill = (rows: string[]) => rows;
    // the scroll position never goes past the last full page, so a slice is only ever short
    // when the whole transcript is shorter than the viewport
    const maxTop = Math.max(0, lines.length - h);
    if (ocScrollStick) {
      ocScrollTop = maxTop;
      return fill(lines.slice(ocScrollTop));
    }
    ocScrollTop = ocViewTop(lines, h);
    if (ocScrollTop >= maxTop) ocScrollStick = true;
    return fill(lines.slice(ocScrollTop, ocScrollTop + h));
  }
  invalidate() { view.invalidate?.(); }
  scrollToBottom() { ocScrollStick = true; tui.requestRender(); }
  wheelBy(n: number) { ocScrollStick = false; ocScrollTop = Math.max(0, ocScrollTop + n); tui.requestRender(); }
}
const ocScrollableChat = new OcScrollableChat();
// the chat gets whatever rows the components below it don't use, measured each frame,
// so a growing composer, plan bar or picker shrinks the chat instead of covering it
function ocBottomComponents(): Component[] {
  return [composerGap, planBar, queueBar, view.runStatus, editor, chatBarChipsStrip, toastStrip];
}
function ocAvailableRows(width: number): number {
  const rows = process.stdout.rows || (terminal as unknown as { height?: number }).height || 24;
  const below = ocBottomComponents().reduce((n, c) => n + c.render(width).length, 0);
  return Math.max(3, rows - below);
}
// the terminal's own scrollback is the default: the app stays on the main screen, so earlier output scrolls back.
// /scroll switches to the app's own viewport (the alternate screen)
let nativeScroll = CFG.scrolling !== "app";
// switches the screen: native true leaves the alternate screen (terminal scrollback), false enters it (the app's viewport)
function setScrollMode(native: boolean): void {
  if (!process.stdout.isTTY) return view.showToast("not a terminal");
  if (native === nativeScroll) return;
  nativeScroll = native;
  if (native) {
    process.stdout.write("\x1b[?1006l\x1b[?1000l\x1b[?1049l");
    view.showToast("terminal scrollback on · /scroll to return");
  } else {
    process.stdout.write("\x1b[?1049h\x1b[?1000h\x1b[?1006h");
    ocScrollableChat.scrollToBottom();
    view.showToast("internal scrolling on");
  }
  tui.requestRender(true); // switching screens always repaints in full
}
function toggleNativeScroll() {
  // /scroll and the Scrolling setting share one value, so both stay in step
  setSetting("scrolling", nativeScroll ? "app" : "terminal");
}
// the Scrolling setting switches the screen when it changes in /settings
onSettingChange("scrolling", (v) => setScrollMode(v !== "app"));

const editor = new Composer({
  state: chatBarState,
  borderColor: () => chatBarBorderColor(chatBarBusy),
  suggest: suggestFor,
  commandHint: (name) => (name === "model" ? modelLabel : ""),
});
let sid: string = newSid();

// ---- pictures: /image <path>, or a dragged or pasted picture path. they go with the next message ----
type PendingImage = { ref: ImageRef; upload: Promise<AttMeta | null> };
let pendingImages: PendingImage[] = [];
let shownImages: ImageRef[] = [];   // drawn under our own message when the server echoes it back

function attachBytes(name: string, mime: string, bytes: Buffer): void {
  if (bytes.length > MAX_IMAGE_BYTES) {
    view.showToast(`${name} is over 8 MB`);
    return;
  }
  const ref: ImageRef = { name };
  const upload = uploadAttachment(sid, name, mime, bytes).then(
    (att) => att,
    (e) => { view.showToast(`couldn't attach ${name}: ${e}`); return null; },
  );
  pendingImages.push({ ref, upload });
  view.showToast(`attached ${name}`);
  tui.requestRender();
}

function attachImage(path: string): void {
  const name = basename(path);
  const mime = imageMime(path);
  if (!mime) {
    view.showToast(`${name} isn't a picture (png, jpg, gif or webp)`);
    return;
  }
  let bytes: Buffer;
  try { bytes = readFileSync(path); } catch {
    view.showToast(`can't read ${name}`);
    return;
  }
  attachBytes(name, mime, bytes);
}


const planBar = new PlanBar();
// the plan bar's current step shimmers while a reply is running, like the run line
planBar.isActive = () => busy || liveRemote || chatBarBusy;
let planEditing = false;

// ---- message queue: enter while a reply is going parks the message, ctrl+enter pulls it in ----
const queueBar = new QueueBar();
let queueItems: QueueRow[] = [];
function setQueue(rows?: QueueRow[] | null): void {
  queueItems = Array.isArray(rows) ? rows : [];
  queueBar.items = queueItems;
}

async function queuePrompt(text: string): Promise<void> {
  try {
    const r = await postQueue(sid, hasPath(text) ? `[working directory: ${process.cwd()}]\n\n${text}` : text);
    setQueue(r.queue);
    view.showToast("queued · ctrl+↵ puts it into the reply in progress");
  } catch (e) { view.showToast(`could not queue it: ${e}`); }
  tui.requestRender();
}

function echoTextOf(ev: ChatEvent): string {
  const t = String((ev.msg && (ev.msg.text ?? ev.msg.content)) ?? "");
  return t.replace(/^\[working directory: [^\]\n]+\]\n\n/, "").trim();
}

async function injectNext(): Promise<void> {
  const next = queueItems.find((q) => !q.inject);
  if (!next) return view.showToast(queueItems.length ? "already on its way into the reply" : "nothing queued to send in");
  try {
    const r = await injectQueue(sid, next.id);
    setQueue(r.queue);
    view.showToast("sent in — the model reads it at its next step");
  } catch (e) { view.showToast(`could not send it in: ${e}`); }
  tui.requestRender();
}

async function queueCommand(arg: string): Promise<void> {
  if (arg && arg.toLowerCase() !== "clear") {
    view.showToast("usage: /queue [clear]");
    return;
  }
  try {
    await clearQueue(sid);
    setQueue(await getQueue(sid));
    view.showToast("queue cleared");
  } catch (e) {
    view.showToast(`could not clear the queue: ${e}`);
  }
  tui.requestRender();
}

editor.onCtrlEnter = async () => {
  if (!busy) return view.showToast("nothing is running to slip it into");
  void injectNext();
};

// a pasted or dragged picture path attaches the picture and stays out of the text
editor.onPaste = (text: string) => {
  const found = findImagePaths(text);
  for (const p of found.paths) attachImage(p);
  return found.text;
};

// ctrl+v: a picture on the clipboard becomes an attachment, text goes in like a normal paste
editor.onClipboardPaste = () => {
  const pic = clipboardImage();
  if (pic) { attachBytes(pic.name, pic.mime, pic.bytes); return; }
  return clipboardText();
};



const approvalQueue: ApprovalRequest[] = [];
let approvalOpen = false;
// switching chats takes the old chat's pending work with it: an approval or a question
// left over from the previous chat must not pop up in the new one
function clearSessionState(): void {
  approvalQueue.length = 0;
  approvalOpen = false;
  pendingAsk = null;
  editor.setOverlay(null);
}
function showNextApproval() {
  if (approvalOpen || !approvalQueue.length) return;
  const a = approvalQueue.shift()!;
  approvalOpen = true;
  let answered = false;
  const firstLine = a.code.split("\n").find((l) => l.trim()) ?? "";
  const title = `approve · ${a.reason || "a tool wants to run"}`.slice(0, 70);
  openPicker({
    tui, above: editor, title,
    flat: true,
    items: [
      { value: "allow", label: "allow", description: firstLine.slice(0, 60) },
      { value: "deny", label: "deny" },
    ],
    onClose: () => {
      setTimeout(() => {
        if (!answered) void postApprove(a.id, false).catch(() => {});
        approvalOpen = false;
        refocusEditor();
        showNextApproval();
      }, 0);
    },
    onPick: (item) => {
      answered = true;
      postApprove(a.id, item.value === "allow").catch(() => view.showToast("could not send the answer"));
    },
  });
}
function setPlan(p: unknown) {
  // the plan comes either as the plan itself or wrapped in its event
  const plan = p && typeof p === "object" && "plan" in (p as Record<string, unknown>)
    ? (p as Record<string, unknown>).plan
    : p;
  planBar.set(plan);
  tui.requestRender();
}
async function planAction(action: "next" | "skip" | "finish" | "clear" | "edit", extra: { steps?: string[] } = {}) {
  if (busy) return view.showToast("wait for the reply to finish first");
  try {
    const r = await postPlan(sid, action, extra);
    setPlan(r.plan ?? null);
  } catch {
    view.showToast("could not update the plan");
  }
}
let incognito = false;
const incognitoIds = new Set<string>();
let busy = false;
let lastPrompt = "";
// the text of our own last message: the bus echoes it back, and that echo is not a
// message from another device
let lastOwnEcho = "";
// the request of the run that is going, so /stop can abort it
let runAbort: AbortController | null = null;
// set while /again resubmits the last prompt, so the retry does not double the history
let retrying = false;
let model: string | null = null;
let modelLabel = "default";
let modelListCache: ModelList | null = null;
function friendlyModelLabel(backend: string, model: string): string {
  const c = (modelListCache?.custom ?? []).find((x) => x.backend === backend && x.model === model);
  return c ? (c.name || c.alias) : `${backend}/${model}`;
}

let lastDone: { ms: number; bits: string; isError: boolean } | null = null;

let pendingAsk: { key: string; qs: AskQuestion[] } | null = null;
const dismissedAsks = new Set<string>();
function openPendingAsk(): void {
  const ask = pendingAsk;
  if (!ask || busy || dismissedAsks.has(ask.key)) return;
  view.status.setMode("PICKER");
  editor.setOverlay(new Questionnaire({
    qs: ask.qs,
    onSubmit: (text) => {
      editor.setOverlay(null);
      pendingAsk = null;
      refocusEditor();
      void editor.onSubmit?.(text);
    },
    onDismiss: () => {
      dismissedAsks.add(ask.key);
      editor.setOverlay(null);
      refocusEditor();
    },
  }));
  redraw();
}

let effort: EffortLevel = 2;
let effortLoaded = false;
// bolt: how fast replies come. off is the normal pace; on skips visible thinking and keeps
// answers short; ultra is the fastest, with the shortest answers. Sent with every prompt.
type Bolt = "off" | "on" | "ultra";
let bolt: Bolt = "off";
// the agent this chat is bound to ("" for none). Agents live in ~/agents, one folder each.
// every conversation starts with the default agent; another agent is picked by starting a new chat with it.
// the default is AGENT_DEFAULT if set, else the one saved by /agent default, else "default"
const AGENTS_ROOT = process.env.AGENTS_ROOT || join(homedir(), "agents");
const DEFAULT_FILE = join(DATA_DIR, "default_agent");
function readDefaultAgent(): string {
  const env = (process.env.AGENT_DEFAULT || "").trim();
  if (env) return env;
  try {
    const saved = readFileSync(DEFAULT_FILE, "utf8").trim();
    if (saved) return saved;
  } catch {}
  return "default";
}
let DEFAULT_AGENT = readDefaultAgent();
let agent = DEFAULT_AGENT;
view.setAgent(agent);
view.setVerbose(VERBOSE_FROM_TOOLS[CFG.toolCalls] ?? "on");
view.setThinking(CFG.thinkingBlocks);
// the agent shows in the composer bar only for a session that is just starting, not one being resumed
let showAgentInBar = false;
const AGENT_NAME = /^[a-z0-9][a-z0-9_-]{0,39}$/;
// the three files every .soul folder expects: identity.md, personality.md, user.md
const STARTER_SOUL: Record<string, string> = {
  "identity.md": "# Identity\n\nWho this agent is, in a few lines: its name, its role, and who it works for.\n",
  "personality.md": "# Personality\n\nHow it should act: tone, how much to explain, when to ask before acting, and what it will not do.\n",
  "user.md": "# User\n\nWho it is working with: their preferences, their context, and how they like to be addressed.\n",
};

// every agent: a folder in ~/agents that has a .soul folder
function listAgents(): string[] {
  try {
    return readdirSync(AGENTS_ROOT).filter((n) => AGENT_NAME.test(n) && existsSync(join(AGENTS_ROOT, n, ".soul")) && statSync(join(AGENTS_ROOT, n, ".soul")).isDirectory()).sort();
  } catch {
    return [];
  }
}

// makes ~/agents/<name>/.soul with starter files; refuses to overwrite an existing agent
function createAgent(name: string): string | null {
  const n = name.trim().toLowerCase();
  if (!AGENT_NAME.test(n)) return "agent names use lowercase letters, digits, '-' and '_' (max 40 characters)";
  const soul = join(AGENTS_ROOT, n, ".soul");
  if (existsSync(soul)) return `agent '${n}' already exists`;
  mkdirSync(soul, { recursive: true });
  for (const [file, body] of Object.entries(STARTER_SOUL)) writeFileSync(join(soul, file), body, "utf8");
  return null;
}

// starts a new conversation with an agent. Conversations are separate: switching agent never
// changes the chat you are in, it opens a fresh one that begins with the agent you picked.
function startNewChat(name: string): void {
  if (busy) return view.showToast("wait for the reply to finish before starting a new chat");
  incognito = false;
  agent = name || DEFAULT_AGENT;
  view.setAgent(agent);
  showAgentInBar = true;
  sid = newSid(); view.setSessionId(sid);
  clearSessionState();
  view.reset(); view.setSessModel(modelLabel); view.setEffort(effortName(effort));
  setPlan(null);
  view.setVerbose(VERBOSE_FROM_TOOLS[CFG.toolCalls] ?? "on");
  view.setThinking(CFG.thinkingBlocks);
  if (CFG.startScreen !== false) view.addBlock(ocGreeterBlock());
  if (name && name !== DEFAULT_AGENT) view.showToast(`new chat with ${agent}`);
  tui.requestRender();
}
const BOLTS: { id: Bolt; name: string; blurb: string }[] = [
  { id: "off", name: "off", blurb: "the normal pace, with thinking when the effort level asks for it" },
  { id: "on", name: "on", blurb: "no visible thinking, shorter answers, starts sooner" },
  { id: "ultra", name: "ultra", blurb: "the fastest it goes: shortest answers, uses more of your budget" },
];

const stats = { start: Date.now(), tools: 0, failed: 0, ctxHits: 0 };
// every error line reads the same way as the timeline's failed tool calls: ✗ what failed: why
const fail = (what: string, e: unknown) => `${RAIL.fail} ${what}: ${e instanceof Error ? e.message : String(e)}`;
let focused = true;


const HYPERCODE = 5;
let hotTimer: ReturnType<typeof setInterval> | null = null;
function syncHotTimer(): void {
  // a running reply always ticks: elapsed has to move even with animations off
  const wanted = busy || chatBarBusy || (effort === HYPERCODE && animOn());
  if (wanted && !hotTimer) {
    hotTimer = setInterval(() => tui.requestRender(), animOn() ? animMs(90) : 250);
    (hotTimer as any).unref?.();
  } else if (!wanted && hotTimer) {
    clearInterval(hotTimer);
    hotTimer = null;
  }
}
function thinkSegText(): string {
  const word = "think " + effortName(effort).toLowerCase();
  if (effort !== HYPERCODE) return word;
  const phase = (Date.now() / 900) % 1;
  return Array.from(word)
    .map((ch, k) => {
      const [r, g, b] = chargedAt(phase - k * 0.06);
      return `\x1b[38;2;${r};${g};${b}m${ch}\x1b[39m`;
    })
    .join("");
}

// the level word next to the agent name: plain from 2 to 4, charged at 5
function effortSegText(): string {
  const word = effortName(effort).toLowerCase();
  if (effort !== HYPERCODE) return word;
  const phase = (Date.now() / 900) % 1;
  return Array.from(word)
    .map((ch, k) => {
      const [r, g, b] = chargedAt(phase - k * 0.06);
      return `\x1b[38;2;${r};${g};${b}m${ch}\x1b[39m`;
    })
    .join("");
}

function applyEffort(level: unknown, opts: { announce?: boolean; persist?: boolean } = {}): void {
  const next = clampEffort(level);
  const changed = next !== effort || !effortLoaded;
  effort = next;
  effortLoaded = true;
  syncHotTimer();
  view.setEffort(effortName(effort));
  if (opts.persist && changed && !incognito) {
    // the saved default is 0 to 4 (off to max); hypercode is a look, not a server level, so it saves as max
    postConfig({ thinking_level: Math.min(effort, 4) }).catch(() => {});
    const settings: Record<string, unknown> = {
      ...(model ? { model } : {}),
      ...effortSettings(effort),
      show_thinking: view.showThinking,
      expand_tools: view.expandTools,
    };
    postChatSettings(sid, settings).catch(() => {});
  }
  if (opts.announce) view.showToast(`thinking: ${effortSummary(effort)}`);
  tui.requestRender();
}

async function loadEffortFromServer(): Promise<void> {
  try {
    const cfg = await getConfig();
    if (cfg && typeof cfg.thinking_level === "number") applyEffort(cfg.thinking_level);
    else { effortLoaded = true; view.setEffort(effortName(effort)); }
  } catch {
    effortLoaded = true;
    view.setEffort(effortName(effort));
  }
  tui.requestRender();
}
void loadEffortFromServer();

async function loadModelFromServer(): Promise<void> {
  try {
    const list = await listModels();
    modelListCache = list;
    const label = modelLabelFromList(list, model ?? undefined);
    if (label) {
      modelLabel = label;
      view.setSessModel(modelLabel);
    }
  } catch {
  }
  tui.requestRender();
}
void loadModelFromServer();

function chatSettingsForSend(): Record<string, unknown> | null {
  const base = { bolt, agent, verbose: view.verbose, thinking: view.thinkingMode };
  // the server binds a chat to its agent on the first prompt; later prompts just repeat it
  if (!effortLoaded) return model ? { model, ...base } : base;
  return {
    ...base,
    ...(model ? { model } : {}),
    ...effortSettings(effort),
    bolt,
    show_thinking: view.showThinking,
    expand_tools: view.expandTools,
  };
}


// a message that points at a path, with or without the @ (the composer drops it on confirm)
function hasPath(text: string): boolean {
  return /(^|\s)@?\S*\/\S*/.test(text) || /(^|\s)@\S/.test(text);
}

// /behave: how it acts (agent_mode) and how it replies (output_style) in one place, with the
// same values the settings page uses. bare /behave opens the list; /behave <value> sets it directly.
const MODE_OPTIONS: [string, string][] = [
  ["default", "asks before changes"],
  ["auto", "makes changes alone"],
  ["accept-edits", "lets file edits through"],
  ["plan", "changes nothing"],
];
const REPLY_STYLE_OPTIONS: [string, string][] = [
  ["default", "plain answers"],
  ["explanatory", "explains each change"],
  ["concise", "leads with the result"],
];

async function applyAgentMode(v: string): Promise<void> {
  try {
    await postConfig({ agent_mode: v });
    view.status.setAuto(v === "auto");
    agentModeName = v === "default" ? "" : v;
    view.showToast(
      v === "auto" ? "auto mode on: writes and commands run without asking"
      : v === "plan" ? "plan mode: reads and answers, changes nothing"
      : v === "accept-edits" ? "accept-edits: file edits go through without asking"
      : "manual mode: asks before new tools and sites",
    );
  } catch {
    view.showToast("could not change the mode");
  }
  tui.requestRender();
}

async function applyReplyStyle(v: string): Promise<void> {
  try {
    await postConfig({ output_style: v });
    view.showToast(`reply style: ${v}`);
  } catch {
    view.showToast("could not change the reply style");
  }
  tui.requestRender();
}

async function openMode(arg = ""): Promise<void> {
  let mode = "default";
  let style = "default";
  try {
    const c = await getConfig();
    mode = String(c.agent_mode || (c.auto ? "auto" : "default"));
    style = String(c.output_style || "default");
  } catch {}
  // typed form: /behave plan · /behave concise · /behave reply concise
  const words = arg.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length) {
    const want = words[0] === "reply" || words[0] === "style" ? (words[1] ?? "") : words[0];
    if (MODE_OPTIONS.some(([v]) => v === want)) { void applyAgentMode(want); return; }
    if (REPLY_STYLE_OPTIONS.some(([v]) => v === want)) { void applyReplyStyle(want); return; }
    view.showToast(`no mode called "${arg.trim()}" — try /behave for the list`);
    return;
  }
  view.status.setMode("PICKER");
  editor.setOverlay(new ModePanel({
    mode: MODE_OPTIONS.map(([v, d]) => ({ value: v, label: v, description: d })),
    style: REPLY_STYLE_OPTIONS.map(([v, d]) => ({ value: v, label: v, description: d })),
    modeCurrent: mode,
    styleCurrent: style,
    onPick: ({ mode: picked, style: pickedStyle }) => {
      editor.setOverlay(null);
      refocusEditor();
      if (pickedStyle !== style) void applyReplyStyle(pickedStyle);
      if (picked === mode) return;
      if (picked !== "auto") { void applyAgentMode(picked); return; }
      openPicker({
        tui, above: editor, title: "enable auto mode?",
        flat: true,
        items: [
          { value: "enable", label: "enable auto mode", description: "file writes and shell commands run without asking" },
          { value: "keep", label: `keep ${mode}` },
        ],
        onClose: refocusEditor,
        onPick: (choice) => { if (choice.value === "enable") void applyAgentMode("auto"); },
      });
    },
    onClose: () => { editor.setOverlay(null); refocusEditor(); },
  }));
  redraw();
}

function notifyInit() {
  if (!CFG.focusReporting || !process.stdout.isTTY) return;
  try { process.stdout.write("\x1b[?1004h"); } catch {}
  process.once("exit", () => { try { if (process.stdout.isTTY) process.stdout.write("\x1b[?1004l"); } catch {} });
}
// the runs that have already notified, so a run only ever gets one notification
const notifiedFor = new Set<string>();
function notifyDone(ms: number, tools: number) {
  if (!CFG.notifyOnCompletion) return;
  if (!(ms >= (CFG.notifyAfterMs ?? 20000))) return;
  if (CFG.focusReporting && focused) return;
  const title = CFG.brand + " done";
  const body = ocDur(ms) + (tools ? " · " + tools + " tools" : "");
  // one notification per run: the terminal's own OSC 9 is the notification. OSC 777 is the same
  // message in another dialect, so writing both made terminals show it twice. notify-send is only
  // the fallback for a terminal we can't reach, so it doesn't stack on top of OSC 9 in a known terminal
  const known = Boolean(process.env.TERM_PROGRAM || process.env.KITTY_WINDOW_ID || process.env.WT_SESSION);
  if (process.stdout.isTTY) { try { process.stdout.write("\x1b]9;" + title + " (" + body + ")\x07"); } catch {} }
  if (!known && !process.env.SSH_CLIENT && (process.env.DISPLAY || process.env.WAYLAND_DISPLAY)) {
    try {
      const ch = spawn("notify-send", [title, body], { stdio: "ignore", detached: true });
      if (ch.unref) ch.unref();
    } catch {}
  }
}
function exitText(): string {
  const crises = stats.failed + stats.ctxHits;
  const bits = [
    ocDur(Date.now() - stats.start),
    stats.tools + " tool call" + (stats.tools === 1 ? "" : "s"),
    crises + " existential " + (crises === 1 ? "crisis" : "crises"),
  ];
  const line = "☾ " + bits.join(" · ");
  const closer = CFG.closers.length ? CFG.closers[ocRand(CFG.closers.length)] : "";
  return "\n" + line + (closer ? " — " + closer : "") + "\n";
}

function quit() {
  try { if (process.stdout.isTTY) process.stdout.write("\x1b[?2004l\x1b[?1006l\x1b[?1000l\x1b[?1049l"); } catch {}
  tui.stop();
  console.log(pickRandom(EXIT_TEXTS));
  if (Date.now() - stats.start > 3000) process.stdout.write(exitText());
  refreshTitle();
  process.exit(0);
}

function refocusEditor() {
  view.status.setMode(busy ? "BUSY" : "IDLE");
  tui.setFocus(editor);

}

if (process.stdin.isTTY) {
  process.stdin.on("data", (chunk: Buffer) => {
    const key = chunk.toString("utf8");
    if (key.startsWith("\x1b[<")) {
      if (nativeScroll) return;
      const mm = /\x1b\[<(\d+);(\d+);(\d+)([Mm])/.exec(key);
      if (mm && mm[4] === "M") {
        if (mm[1] === "64") ocScrollableChat.wheelBy(-3);
        if (mm[1] === "65") ocScrollableChat.wheelBy(3);
      }
      return;
    }
  });
}

tui.addChild(ocScrollableChat);
tui.addChild(composerGap);
tui.addChild(planBar);
tui.addChild(queueBar);
tui.addChild(view.runStatus);
tui.addChild(editor);
tui.addChild(chatBarChipsStrip);
tui.addChild(toastStrip);
tui.setFocus(editor);

view.status.setMode("IDLE");
view.setSessModel(modelLabel);
view.setEffort(effortName(effort));
view.setSessionId(sid);
// the launch card shows the start screen with a loading line under it: two seconds at most, or until the config answers
const launchCard = CFG.startScreen !== false ? new LaunchCard(() => tui.requestRender()) : null;
if (launchCard) view.addChild(launchCard);
setTimeout(() => launchCard?.finish(), 2000).unref?.();
refreshTitle();
view.onTitle = (title) => { titleChat = title; refreshTitle(); };
notifyInit();
if (CFG.statusLine.clock !== false && animOn()) setInterval(() => tui.requestRender(), 30000).unref?.();
getConfig().then((c) => {
  launchCard?.finish();
  view.status.setAuto(!!c.auto);
  const mode = String((c as any).agent_mode ?? "");
  agentModeName = mode && mode !== "default" ? mode : "";
  tui.requestRender();
}).catch(() => {});
view.toastManager.onChange = () => {
  tui.requestRender();
  const cur = view.toastManager.current;
  if (cur) setTimeout(() => tui.requestRender(), cur.ms + 50);
};

async function awayDigestAtLoad() {
  try {
    if (!CFG.awayDigest) return;
    const since = ocSeenRead();
    ocSeenWrite();
    setInterval(ocSeenWrite, 60000).unref?.();
    if (!since || Date.now() - since < (CFG.awayMinMs || 600000)) return;
    const rows = await listSessions().catch(() => []);
    const text = ocAwayDigest(
      (rows || []).map((r: any) => ({ id: String(r.id), updated: Number(new Date(r.updated).getTime()) })),
      sid, since,
    );
    if (text && !busy) view.addSystem(text);
    tui.requestRender();
  } catch {}
}
void awayDigestAtLoad();

const promptHistory: string[] = [];
let historyPos = -1;
let historyDraft = "";
// set when a past prompt has been loaded for editing. sending it posts a new message: the original turn stays in the transcript
let editingPrompt: string | null = null;
function recallPrompt(dir: -1 | 1): boolean {
  const n = promptHistory.length;
  if (!n || pickerOpen() || pendingAsk) return false;
  const text = editor.getText();
  if (historyPos === -1) {
    if (dir === 1 || text !== "") return false;
    historyDraft = text;
    historyPos = n;
  } else if (text !== promptHistory[historyPos]) {
    historyPos = -1;
    return false;
  }
  const next = historyPos + dir;
  if (next >= n) {
    historyPos = -1;
    editor.setText(historyDraft);
  } else {
    historyPos = Math.max(0, next);
    editor.setText(promptHistory[historyPos]);
  }
  tui.requestRender();
  return true;
}
function openPromptHistory() {
  if (!promptHistory.length) { view.showToast("no prompt history yet"); tui.requestRender(); return; }
  view.status.setMode("PICKER");
  openPicker({
    tui, above: editor, title: "history",
    flat: true,
    items: promptHistory.map((p) => {
      const first = p.split("\n")[0] ?? "";
      const label = first.length > 70 ? first.slice(0, 69) + "…" : first;
      return { value: p, label, description: p.includes("\n") ? `${p.split("\n").length} lines` : "" };
    }),
    onClose: refocusEditor,
    onPick: (item) => {
      editor.setText(item.value);
      editingPrompt = item.value;
      view.showToast("editing a past prompt · enter sends it as a new message · esc cancels");
      tui.requestRender();
    },
  });
}

function gitDiffFor(path: string, status: string): string {
  try {
    if (status === "??") {
      const r = spawnSync("git", ["diff", "--no-index", "--", "/dev/null", path], { encoding: "utf8", timeout: 5000 });
      return r.stdout || "(no diff)";
    }
    const r = spawnSync("git", ["diff", "--", path], { encoding: "utf8", timeout: 5000 });
    return r.stdout || "(no diff)";
  } catch (e) { return String(e); }
}
function openChanges() {
  let files: { status: string; path: string }[] | null = null;
  try {
    const r = spawnSync("git", ["status", "--porcelain"], { encoding: "utf8", timeout: 3000 });
    if (r.status === 0) files = parseGitStatus(r.stdout);
  } catch {}
  if (files === null) { view.showToast("not a git repo (or git failed)"); tui.requestRender(); return; }
  if (!files.length) { view.showToast("no changes"); tui.requestRender(); return; }
  view.status.setMode("PICKER");
  openPicker({
    tui, above: editor, title: "changes",
    flat: true,
    items: files.map((f) => ({ value: `${f.status}\t${f.path}`, label: f.path, description: f.status })),
    onClose: refocusEditor,
    onPick: (item) => {
      const [status, path] = item.value.split("\t");
      const diff = gitDiffFor(path ?? "", status ?? "");
      const lines = diff.replace(/\s+$/, "").split("\n");
      const shown = lines.length > 200 ? [...lines.slice(0, 200), `… ${lines.length - 200} more lines`] : lines;
      view.addSystem(`**changes · ${path}**\n\`\`\`diff\n${shown.join("\n")}\n\`\`\``);
      tui.requestRender();
    },
  });
}

// esc stops a reply only when held: terminals repeat a held key, so the
// stop fires once Esc repeats have been sustained for ESC_HOLD_MS. a tap,
// or a double-tap, never spans that long with enough repeats, so a stray
// esc (closing a menu, cancelling an edit) can't stop a run by itself.
const ESC_HOLD_MS = 450;      // how long the repeats must span
const ESC_HOLD_GAP_MS = 900;  // a longer silence than this ends the hold
let escHeldSince = 0;
let escLastAt = 0;
let escRepeats = 0;
let escArmTimer: ReturnType<typeof setTimeout> | null = null;
function disarmEsc(): void {
  escHeldSince = 0;
  escLastAt = 0;
  escRepeats = 0;
  if (escArmTimer) { clearTimeout(escArmTimer); escArmTimer = null; }
}
// how many bare Esc presses are in this chunk. a fast double-press often
// arrives coalesced as "\x1b\x1b" in ONE input event, and kitty-protocol
// terminals send Esc as CSI 27 u instead of a bare byte: an exact
// data === "\x1b" check misses both, which made double-esc do nothing.
function escPresses(data: string): number {
  // kitty event types: :1 press, :2 repeat, :3 release. a release is not a
  // press, so strip those before flattening the rest to bare esc bytes.
  const flat = data
    .replace(/\x1b\[27(?:;\d+)?:3[u~]/g, "")
    .replace(/\x1b\[27(?:;\d+(?::\d+)*)?[u~]/g, "\x1b");
  return /^\x1b+$/.test(flat) ? flat.length : 0;
}
function isEscRelease(data: string): boolean {
  return /\x1b\[27(?:;\d+)?:3[u~]/.test(data);
}
// terminal chatter that is not a keypress: mouse reports, focus in/out,
// cursor-position and device-attribute replies, OSC replies, paste markers.
// any of these used to disarm the first Esc, so moving the mouse between
// presses silently cancelled the stop.
function isTerminalNoise(data: string): boolean {
  return /^\x1b\[</.test(data) || /^\x1b\[[IO]$/.test(data)
    || /^\x1b\[\d+;\d+R$/.test(data) || /^\x1b\[\?[\d;]*c$/.test(data)
    || data.startsWith("\x1b]") || /^\x1b\[20[01]~$/.test(data);
}

tui.addInputListener((raw) => {
  const data = normalizeKey(raw);
  const escs = escPresses(data) || escPresses(raw);
  if (isEscRelease(data) || isEscRelease(raw)) disarmEsc();
  if (!escs && !isTerminalNoise(data) && !isTerminalNoise(raw)) disarmEsc();
  if (data === "\x1b[I") { focused = true; return {}; }
  if (data === "\x1b[O") { focused = false; return {}; }
  if (data === "\x03" || data === "\x04") quit();
  if (escs && planEditing && !busy) { planEditing = false; editor.setText(""); view.showToast("plan edit cancelled"); tui.requestRender(); return {}; }
  if (escs && editingPrompt !== null && !busy) { editingPrompt = null; editor.setText(""); view.showToast("edit cancelled"); tui.requestRender(); return {}; }
  // holding esc stops the reply, full stop. no overlay/slash-text
  // exclusions: the first press still closes any open menu (the composer
  // sees it too), and keeping it held stops the run.
  if (escs && busy) {
    const now = Date.now();
    if (!escHeldSince || now - escLastAt > ESC_HOLD_GAP_MS) {
      escHeldSince = now;
      escRepeats = 0;
      view.showToast("hold esc to stop");
      tui.requestRender();
    }
    escLastAt = now;
    escRepeats += escs;
    if (escArmTimer) clearTimeout(escArmTimer);
    escArmTimer = setTimeout(disarmEsc, ESC_HOLD_GAP_MS);
    if (escRepeats >= 3 && now - escHeldSince >= ESC_HOLD_MS) {
      disarmEsc();
      stopActiveRun();
    }
  }
  if (data === "\x14") { view.toggleThinking(); redraw(); }
  if (data === "\x0f") { view.toggleTools(); redraw(); }
  if (data === "\x18") { view.toggleTools(); redraw(); }
  if (data === "\x06") { view.showToast("use /find <text> — e.g. /find diff"); redraw(); }
  if (data === "\x07") { copyLastCodeBlock(); redraw(); }
  if (data === "\x19") { copyLastReply(); redraw(); }
  if (data === "\x1by" || data === "\x1bY") { copyLastCodeBlock(); redraw(); }
  if (data === "\x1bh" || data === "\x1bH") { openPromptHistory(); redraw(); }
  // arrow history only when nothing is behind the bar — a picker/menu owns up/down while open
  if (!busy && !editor.overlayOpen && (data === "\x1b[A" || data === "\x1bOA") && recallPrompt(-1)) return {};
  if (!busy && !editor.overlayOpen && (data === "\x1b[B" || data === "\x1bOB") && recallPrompt(1)) return {};
  if (data === "\x1bg" || data === "\x1bG") { openChanges(); redraw(); }
  if (data === "\x12") { showCtxOverlay(); redraw(); }
  return {};
});


function copyLastCodeBlock() {
  const block = view.getLastCodeBlock();
  if (!block) { view.showToast("no code block yet"); return; }
  copyOSC52(block);
  const lines = block.split("\n").length;
  view.showToast(`copied last code block (${lines} line${lines === 1 ? "" : "s"})`);
}
function copyLastReply() {
  const reply = view.getLastReply();
  if (!reply) { view.showToast("nothing to copy yet"); return; }
  copyOSC52(reply);
  view.showToast(`reply copied · ${reply.length} chars`);
}
function showCtxOverlay() {
  const s = view.status;
  const overlay = new ContextOverlay({
    pct: s.ctxPct(),
    tokens: s.ctxTokens ?? 0,
    window: s.ctxWindow ?? 0,
    outTokens: s.outTokens || undefined,
    cost: view.sessCost ?? null,
    model: view.sessModel ?? null,
    effort: effortSummary(effort),
    history: s.ctxHist.spark(40) || undefined,
  }, () => {
    editor.setOverlay(null);
    refocusEditor();
    redraw();
  });
  editor.setOverlay(overlay);
  redraw();
}

function openTier() {
  if (busy) return view.showToast("wait for the reply to finish first");
  const current = usage.getTier().id;
  view.status.setMode("PICKER");
  openPicker({
    tui, above: editor, title: "level",
    flat: true,
    items: TIERS.map((t) => ({
      value: t.id,
      label: t.id === current ? `${t.name} · current` : t.name,
      description: t.off
        ? t.blurb
        : `${t.blurb} · up to ${fmtM(t.five)} tokens / 5h, ${fmtM(t.week)} / week`,
    })),
    onClose: refocusEditor,
    onPick: (item) => {
      const t = TIERS.find((x) => x.id === item.value);
      if (!t) return;
      usage.setTier(t.id);
      view.showToast(t.off ? "insights hidden" : `insights level: ${t.name}`);
      tui.requestRender();
    },
  });
}

// /tier with a name sets the level directly, no picker
function setTierByName(name: string) {
  const t = TIERS.find((x) => x.id === name.toLowerCase() || x.name === name.toLowerCase());
  if (!t) return view.addSystem(`usage: /level [${TIERS.map((x) => x.name).join("|")}]`);
  usage.setTier(t.id);
  view.showToast(t.off ? "insights hidden" : `insights level: ${t.name}`);
  tui.requestRender();
}

const fmtM = (n: number) => (n >= 1e6 ? (n / 1e6).toFixed(n % 1e6 ? 1 : 0).replace(/\.0$/, "") + "M" : Math.round(n / 1e3) + "k");

function showUsageOverlay() {
  usage.setLive({ thinking: effort, window: view.status.ctxWindow ?? 0 });
  const panel = usage.panel(sid);
  view.status.setMode("PICKER");
  editor.setOverlay({
    render: (w: number) => panel.render(w),
    handleInput: (data: string) => {
      if (normalizeKey(data) !== "\x1b") return;
      editor.setOverlay(null);
      refocusEditor();
      redraw();
    },
  });
  redraw();
}

function textOf(m: any): string {
  if (typeof m.text === "string") return m.text;
  if (typeof m.content === "string") return m.content;
  if (Array.isArray(m.content)) {
    return m.content.filter((b: any) => b && b.type === "text" && typeof b.text === "string").map((b: any) => b.text).join("");
  }
  if (Array.isArray(m.text)) return m.text.filter((t: any) => typeof t === "string").join("");
  return "";
}
function reasoningOf(m: any): string {
  if (typeof m.reasoning === "string") return m.reasoning;
  if (typeof m.thinking === "string") return m.thinking;
  if (Array.isArray(m.content)) {
    return m.content.filter((b: any) => b && (b.type === "reasoning" || b.type === "thinking") && typeof b.text === "string").map((b: any) => b.text).join("");
  }
  return "";
}
function callsOf(m: any): { id: string; name: string; args: Record<string, unknown>; narr?: string; label?: { verb: string; summary: string } | null }[] {
  const raw = m.tool_calls ?? m.calls ?? [];
  if (Array.isArray(raw) && raw.length) {
    // set_status lines are narration: they ride on the call after them, not as tools of their own
    const out: { id: string; name: string; args: Record<string, unknown>; narr?: string; label?: { verb: string; summary: string } | null }[] = [];
    let narr: string | undefined;
    raw.forEach((c: any, i: number) => {
      const name = String(c.name ?? c.function?.name ?? c.tool ?? "tool");
      const args = (c.args ?? c.input ?? c.function?.arguments ?? {}) as Record<string, unknown>;
      if (name === "set_status") { narr = String(args.text ?? "").trim() || undefined; return; }
      out.push({ id: String(c.id ?? c.tool_call_id ?? `replayed-${i}`), name, args, narr, label: c.label ?? null });
      narr = undefined;
    });
    return out;
  }
  if (Array.isArray(m.content)) {
    return m.content.filter((b: any) => b && b.type === "tool_use").map((b: any, i: number) => ({
      id: String(b.id ?? `replayed-${i}`),
      name: String(b.name ?? "tool"),
      args: (b.input ?? {}) as Record<string, unknown>,
    }));
  }
  return [];
}

// the model a chat was using, as a readable label. a saved "provider::model" reads well even before the list loads
function labelForSpec(spec: string | null): string {
  if (!spec) return "default";
  const sep = spec.indexOf("::");
  if (sep >= 0) return friendlyModelLabel(spec.slice(0, sep), spec.slice(sep + 2));
  if (modelListCache) return modelLabelFromList(modelListCache, spec) ?? spec;
  return spec;
}

// a chat's own settings win over whatever the last chat used: a chat with no model set goes back to the default
function applyChatSettings(st?: Record<string, unknown>): void {
  if (!st) return;
  model = typeof st.model === "string" && st.model ? st.model : null;
  if (typeof st.thinking_level === "number") effort = clampEffort(st.thinking_level);
  if (typeof st.bolt === "string" && BOLTS.some((x) => x.id === st.bolt)) bolt = st.bolt as Bolt;
  if (typeof st.agent === "string" && st.agent) agent = st.agent;
  view.setAgent(agent);
  showAgentInBar = false;
  if (typeof st.show_thinking === "boolean") view.showThinking = st.show_thinking;
  if (typeof st.expand_tools === "boolean") view.expandTools = st.expand_tools;
  // a chat keeps its own tool and thinking display; chats saved before these existed take the /settings defaults
  view.setVerbose(typeof st.verbose === "string" && ["off", "on", "full"].includes(st.verbose) ? (st.verbose as VerboseMode) : (VERBOSE_FROM_TOOLS[CFG.toolCalls] ?? "on"));
  view.setThinking(typeof st.thinking === "string" && ["hide", "collapse", "expand"].includes(st.thinking) ? (st.thinking as ThinkMode) : CFG.thinkingBlocks);
  modelLabel = labelForSpec(model);
}

function replay(title: string, msgs: any[], opts: { quiet?: boolean; settings?: Record<string, unknown> } = {}) {
  // the server's saved transcript can lag behind the messages already on screen (a run
  // that has not been written to disk yet): a snapshot with fewer messages must not
  // wipe what is there, so it is left alone
  if (view.messageCount > 0 && msgs.length < view.messageCount && view.sessionId === sid) {
    applyChatSettings(opts.settings);
    return;
  }
  view.reset();
  if (!incognito) {
    for (const m of msgs) {
      const t = textOf(m);
      if (m.role === "user" && t.trim() && !t.trim().startsWith("/")) pushPromptHistory(promptHistory, t.trim());
    }
  }
  applyChatSettings(opts.settings);
  view.setSessModel(modelLabel || "default");
  view.setEffort(effortName(effort));
  // labels live on the assistant's calls; a replayed tool result takes its label from the call it answers
  const labelById = new Map<string, { verb: string; summary: string } | null>();
  for (const m of msgs) {
    const text = textOf(m);
    if (m.role === "user") { if (text.trim()) view.addUser(text); }
    else if (m.role === "assistant") {
      const reasoning = reasoningOf(m);
      if (reasoning.trim()) view.apply({ t: "reasoning", text: reasoning });
      const calls = callsOf(m);
      for (const c of calls) labelById.set(c.id, c.label ?? null);
      if (calls.length) view.apply({ t: "calls", calls });
      if (text.trim()) { view.apply({ t: "start" }); view.apply({ t: "delta", text }); }
    } else if (m.role === "tool") {
      if (String(m.name ?? m.tool ?? "") === "set_status") continue;
      view.apply({
        t: "tool", id: String(m.id ?? m.tool_call_id ?? m.tool_use_id ?? "replayed"),
        name: String(m.name ?? m.tool ?? "tool"), out: text, denied: Boolean(m.denied),
        label: labelById.get(String(m.id ?? m.tool_call_id ?? m.tool_use_id ?? "replayed")) ?? null,
      });
    } else if (m.role === "system") { if (text.trim()) view.addSystem(text); }
  }
  if (!opts.quiet) view.showToast(`resumed: ${title || "untitled"}`);
}

// ---- live sync -------------------------------------------------------------
// one event-stream subscription per open chat: a reply that keeps going after
// the window is closed, or a message sent from another device, shows up here.
let liveCtl: AbortController | null = null;
let liveSid = "";
let liveSince = -1;
let liveLocal = false;      // this client's own POST is streaming into the view
let liveRemote = false;     // following a run that was started somewhere else
let liveReplay = false;     // holding bus events while the transcript is refetched
let liveLabel = "";         // announced once the snapshot for it lands
const liveHeld: ChatEvent[] = [];

function attachLive(id: string): void {
  liveCtl?.abort();
  liveSid = id;
  liveSince = -1;
  liveRemote = false;
  liveReplay = false;
  liveHeld.length = 0;
  const ctl = new AbortController();
  liveCtl = ctl;
  void liveLoop(id, ctl.signal);
}

async function liveLoop(id: string, signal: AbortSignal): Promise<void> {
  while (!signal.aborted && id === liveSid) {
    try {
      for await (const { id: seq, ev } of streamBus(id, liveSince, signal)) {
        if (signal.aborted || id !== liveSid) return;
        if (seq != null) liveSince = seq;
        onBusEvent(ev);
      }
    } catch { /* dropped pipe or the server restarted: resubscribe below */ }
    if (signal.aborted || id !== liveSid) return;
    await new Promise((r) => setTimeout(r, 1200));
  }
}

function onBusEvent(ev: ChatEvent): void {
  if (liveReplay) { liveHeld.push(ev); return; }
  if (ev.t === "queue") { setQueue(ev.queue); return; }     // the waiting list, from any device
  if (liveLocal) return;                     // our own reply is feeding the view
  if (ev.t === "snapshot") { void applySnapshot(ev); return; }
  if (ev.t === "hello") { if (ev.running && !busy) attachLive(sid); return; }
  if (ev.t === "resync") { attachLive(sid); return; }
  if (ev.t === "echo") {
    // our own message comes back on the bus too: it is not a message from another device
    const said = String(ev.msg?.text ?? (typeof ev.msg?.content === "string" ? ev.msg.content : "")).trim();
    if (said && said === lastOwnEcho) return;
    if (!busy) void followRemote(ev);
    return;
  }
  if (liveRemote) applyLiveEvent(ev);
}

// the snapshot is the truth about a chat: transcript so far, and whether a run
// is still going. it's also how a closed window finds its way back in.
async function applySnapshot(ev: ChatEvent): Promise<void> {
  const msgs: any[] = Array.isArray(ev.msgs) ? ev.msgs : [];
  const live: ChatEvent[] = Array.isArray(ev.live) ? ev.live : [];
  const running = Boolean(ev.running);
  const label = liveLabel;
  liveLabel = "";
  if (!msgs.length && !running) { if (label) view.showToast(`resumed: ${label}`); return; }
  replay(label, msgs, { quiet: !label, settings: ev.settings });
  setQueue(ev.queue);
  if (running) {
    liveRemote = true;
    busy = true;
    refreshTitle();
    chatBarBusy = true;
    syncHotTimer();
    view.status.setMode("BUSY");
    view.beginRun();
    const since = Number((ev as { since?: number }).since || 0);
    if (since > 0) view.runStatus.setStart(Math.round(since * 1000));
    if (live.length) view.addSystem("this reply was already going — picked it back up mid-way");
    for (const e of live) applyLiveEvent(e);
  } else if (!liveLocal) {
    // the snapshot says nothing is running: never leave an old line or busy flag behind
    liveRemote = false;
    busy = false;
    chatBarBusy = false;
    view.clearRun();
    syncHotTimer();
    view.status.setMode("IDLE");
  }
  tui.requestRender();
}

// another device sent a message: pull the transcript, then follow the run.
async function followRemote(echo?: ChatEvent): Promise<void> {
  if (busy || liveRemote) return;
  const said = String(echo?.msg?.text ?? (typeof echo?.msg?.content === "string" ? echo.msg.content : "")).trim();
  liveReplay = true;
  liveHeld.length = 0;
  let running = true;
  try {
    const s = await loadSession(sid);
    if (busy) { liveReplay = false; return; }
    running = s.running !== false;
    replay("", s.msgs ?? [], { quiet: true, settings: s.settings });
    const users = (s.msgs ?? []).filter((m: any) => m.role === "user");
    const lastUser = users.length ? String(users[users.length - 1].text ?? users[users.length - 1].content ?? "") : "";
    if (said && !lastUser.includes(said)) view.addUser(said);
    setPlan(s.plan ?? null);
  } catch { /* nothing saved yet: the stream will draw it */ }
  liveReplay = false;
  if (!running) { for (const e of liveHeld.splice(0)) if (e.t !== "turn_end") applyLiveEvent(e); return; }
  liveRemote = true;
  busy = true;
  stopRequested = false;
  disarmEsc();
  refreshTitle();
  chatBarBusy = true;
  syncHotTimer();
  view.status.setMode("BUSY");
  view.beginRun();
  view.showToast("a message came in from another device");
  for (const e of liveHeld.splice(0)) applyLiveEvent(e);
  tui.requestRender();
}

// the same event shapes the POST stream gives us, minus the local-only bookkeeping
function applyLiveEvent(ev: ChatEvent): void {
  if (ev.t === "echo" || ev.t === "snapshot" || ev.t === "hello") return;
  if (ev.t === "queue") { setQueue(ev.queue); return; }
  if (ev.t === "turn_end") { finishRemote(); return; }
  if (ev.t === "ctx") {
    const tokens = typeof ev.tokens === "number" ? ev.tokens : 0;
    const window = typeof ev.window === "number" ? ev.window : 0;
    if (tokens) {
      view.status.setCtx(tokens, window, sid, view.run || "idle");
      view.status.ctxTokens = tokens;
    }
    return;
  }
  if (ev.t === "usage") {
    const out = typeof ev.out === "number" ? ev.out : 0;
    const input = typeof ev.in === "number" ? ev.in : 0;
    if (out || input) {
      view.status.setUsage(out, input);
      view.status.addUsage(out, input);
    }
    return;
  }
  if (ev.t === "calls") {
    stats.tools += (ev.calls ?? []).length;
    for (const c of ev.calls ?? []) {
      if (c.name !== "ask_user") continue;
      const qs = parseAsk(c.args);
      if (qs.length) pendingAsk = { key: String(c.id ?? Date.now()), qs };
    }
  }
  if (ev.t === "tool" && (ev.denied || /^\s*error/i.test(String(ev.out ?? "")))) stats.failed++;
  if (ev.t === "plan") { setPlan(ev); return; }
  if (ev.t === "approve") { approvalQueue.push(approvalFromEvent(ev)); showNextApproval(); return; }
  if (ev.t === "change") { view.showToast(`changed ${ev.name || "a file"}`); return; }
  view.apply(ev);
  tui.requestRender();
}

function finishRemote(): void {
  if (!liveRemote) return;
  liveRemote = false;
  // the run is over, so a question it asked can now be answered
  openPendingAsk();
  const fin = view.finish();
  lastDone = fin;
  busy = false;
  refreshTitle();
  chatBarBusy = false;
  view.status.setMode("IDLE");
  syncHotTimer();
  stopRequested = false;
  tui.requestRender();
}

// the window depends on the model and the chat settings, so ask the server for it
// whenever either changes instead of waiting for the next reply to tell us
async function refreshCtx(id = sid): Promise<void> {
  try {
    const r = await getContext(id);
    if (id !== sid) return;
    view.status.setCtx(Number(r.tokens) || 0, Number(r.window) || 0, id, view.run || "idle");
    tui.requestRender();
  } catch { /* server not up yet: the next reply will send it */ }
}

function openChat(id: string, label: string): void {
  if (busy) return view.showToast("wait for the reply to finish first");
  sid = id;
  incognito = false;
  // the previous chat's transcript goes now, not when the snapshot lands: until then the
  // screen still shows the old chat under the new session id
  view.reset();
  setPlan(null);
  clearSessionState();
  view.setSessionId(sid);
  liveLabel = label || "untitled";
  attachLive(sid);                  // the snapshot replays the transcript and announces it
  void refreshCtx(sid);
  tui.requestRender();
}

// on start: hand the last chats back, so closing the window by accident costs nothing
async function startup(): Promise<void> {
  // start on a fresh chat with no picker; saved chats are still reachable through /sessions
  attachLive(sid);
  void refreshCtx(sid);
}

async function openModels() {
  const midRun = busy;
  view.status.setMode("PICKER");
  const h = openPicker({
    tui, above: editor, title: midRun ? "model · next step" : "model",
    flat: true,
    currentValue: model ?? undefined,
    onClose: refocusEditor,
    onPick: (item) => {
      model = item.value;
      if (item.value.startsWith("alias:")) modelLabel = item.label;
      else {
        const sep = item.value.indexOf("::");
        modelLabel = sep >= 0 ? friendlyModelLabel(item.value.slice(0, sep), item.value.slice(sep + 2)) : item.label;
      }
      view.setSessModel(modelLabel);
      view.status.ctxWindow = 0;
      view.status.ctxTokens = 0;
      // save the pick to the chat first: the context window follows the model
      const st = chatSettingsForSend();
      if (st && !incognito) postChatSettings(sid, st).then(() => refreshCtx()).catch(() => void refreshCtx());
      else void refreshCtx();
      view.showToast(midRun ? `model: ${modelLabel} · next step` : `model: ${modelLabel}`);
      tui.requestRender();
    },
  });
  try {
    const list = await listModels();
    modelListCache = list;
    const items: SelectItem[] = [];
    for (const c of list.custom ?? []) items.push({ value: `alias:${c.id}`, label: c.name || c.alias, description: `${c.alias} · ${c.backend}` });
    const configured = new Set((list.custom ?? []).map((c) => `${c.backend}::${c.model}`));
    for (const g of list.groups ?? []) for (const m of g.models) {
      if (configured.has(`${g.backend}::${m}`)) continue;
      items.push({ value: `${g.backend}::${m}`, label: m, description: g.label });
    }
    if (!items.length) { h.close(); return view.showToast("no models configured"); }
    h.setItems(items);
  } catch (e) {
    h.fail(fail("couldn't load models", e));
  }
}

// the agent picker: none first, then every agent in ~/agents; the bound one is marked
function openAgent(): void {
  if (busy) return view.showToast("wait for the reply to finish first");
  const names = listAgents();
  openPicker({
    tui, above: editor, title: "agent", flat: true, currentValue: agent,
    items: [
      { value: DEFAULT_AGENT, label: DEFAULT_AGENT, description: "the default agent every conversation starts with" },
      ...names.filter((n) => n !== DEFAULT_AGENT).map((n) => ({ value: n, label: n, description: join(AGENTS_ROOT, n) })),
    ],
    onClose: refocusEditor,
    onPick: (item) => startNewChat(String(item.value)),
  });
}

// the bolt glyph: ↯ (one cell wide) when on; "ultra" next to it shimmers yellow to orange
const BOLT_GLYPH = "↯";
let boltTick = 0;
let boltTimer: ReturnType<typeof setInterval> | null = null;

function boltShimmer(text: string): string {
  const chars = Array.from(text);
  const BOLT_HOT = boltStops();
  return chars.map((ch, k) => {
    const t = ((boltTick / 14 - k * 0.12) % 1 + 1) % 1;
    const x = t * (BOLT_HOT.length - 1);
    const i = Math.floor(x), f = x - i;
    const a = BOLT_HOT[i], b = BOLT_HOT[Math.min(i + 1, BOLT_HOT.length - 1)];
    const c = a.map((v, j) => Math.round(v + (b[j] - v) * f));
    return `\x1b[38;2;${c[0]};${c[1]};${c[2]}m${ch}`;
  }).join("") + "\x1b[39m";
}

function boltSegText(): string {
  if (bolt === "off") return "";
  if (bolt === "on") return `\x1b[${warmSgr()}m${BOLT_GLYPH}\x1b[39m`;
  return `\x1b[${warmSgr()}m${BOLT_GLYPH}\x1b[39m ${boltShimmer("ultra")}`;
}

// redraw while ultra is on so the shimmer moves; stop as soon as it isn't ultra
function syncBoltTimer(): void {
  if (bolt === "ultra" && !boltTimer) {
    boltTimer = setInterval(() => { boltTick++; tui.requestRender(); }, animMs(120));
    (boltTimer as any).unref?.();
  } else if (bolt !== "ultra" && boltTimer) {
    clearInterval(boltTimer);
    boltTimer = null;
  }
}

function setBolt(next: Bolt): void {
  bolt = next;
  syncBoltTimer();
  view.showToast(next === "off" ? "bolt off" : `bolt ${next}`);
  tui.requestRender();
}

function openEffort(): void {
  openEffortBolt("effort");
}

// effort and bolt in one overlay: up/down switch menus, enter commits both
// /depth [hide|show|expand]: how much tool detail shows in this chat, in the same words as the Tool calls setting.
// it's saved with the chat, so it holds for the session
function setDepthCommand(arg: string): void {
  const v = arg.trim().toLowerCase();
  if (!v) return view.addSystem(`tool calls are ${VERBOSE_NAMES[view.verbose]} · usage: /depth [hide|show|expand]`);
  const mode = VERBOSE_FROM_TOOLS[v];
  if (!mode) return view.addSystem(`unknown depth "${arg.trim()}" — use /depth hide, show or expand`);
  view.setVerbose(mode);
  if (!incognito) postChatSettings(sid, { verbose: mode }).catch(() => {});
  view.showToast(`tool calls ${VERBOSE_NAMES[mode]}`);
  tui.requestRender();
}

// /settings: changes take effect at once; the panel closes back to the composer
function openSettings(): void {
  // behaviour and permission rows are saved on the server; the panel shows each change at once
  const panel = new SettingsPanel(
    () => { editor.setOverlay(null); refocusEditor(); redraw(); },
    () => tui.requestRender(),
    (patch) => {
      // a thinking level picked in settings also applies to this chat, so the menu and /tuning agree
      if (typeof patch.thinking_level === "number") applyEffort(patch.thinking_level, { persist: true });
      if ("agent_mode" in patch) {
        view.status.setAuto(patch.agent_mode === "auto");
        agentModeName = patch.agent_mode === "default" ? "" : String(patch.agent_mode);
      }
      postConfig(patch).catch(() => view.showToast("could not save that setting"));
    },
  );
  editor.setOverlay(panel);
  redraw();
  getConfig().then((c) => { panel.setServer(c as any); }).catch(() => view.showToast("could not read the server settings"));
}

function openEffortBolt(focus: "effort" | "bolt"): void {
  if (busy) return view.showToast("wait for the reply to finish first");
  view.status.setMode("PICKER");
  editor.setOverlay(new EffortBoltPanel({
    effort: effortPickerItems(),
    effortCurrent: effort,
    bolt: BOLTS.map((x) => ({ value: x.id, label: x.name, description: x.blurb })),
    boltCurrent: bolt,
    focus,
    redraw: () => tui.requestRender(),
    onPick: ({ effort: nextEffort, bolt: nextBolt }) => {
      editor.setOverlay(null);
      refocusEditor();
      if (nextBolt !== bolt) setBolt(nextBolt as Bolt);
      if (nextEffort !== effort) applyEffort(nextEffort, { persist: true, announce: true });
    },
    onClose: () => {
      editor.setOverlay(null);
      refocusEditor();
    },
  }));
  redraw();
}

async function openRewind(): Promise<void> {
  if (busy) return view.showToast("wait for the reply to finish first");
  view.status.setMode("PICKER");
  const h = openPicker({
    tui, above: editor, title: "rewind",
    flat: true,
    onClose: refocusEditor,
    onPick: async (item) => {
      try {
        const res = await postRewind({ sid, action: "restore", i: Number(item.value) });
        if (res.error) return view.showToast(String(res.error));
        view.addSystem(`rewound to checkpoint #${item.value}: ${res.restored?.length ?? 0} restored, ${res.removed?.length ?? 0} removed`);
      } catch (e) {
        view.addSystem(fail("couldn't rewind", e));
      }
      tui.requestRender();
    },
  });
  try {
    const rows = (await listRewind(sid)).checkpoints ?? [];
    if (!rows.length) { h.close(); return view.showToast("no checkpoints yet: one is saved before each turn"); }
    h.setItems(rows.slice().reverse().map((c) => ({
      value: String(c.i),
      label: `#${c.i} ${new Date(c.t * 1000).toLocaleString()}`,
      description: [
        c.turns > 1 ? `${c.turns} turns` : "",
        `${c.nchanged} changed`,
        c.nadded ? `${c.nadded} added since` : "",
        c.label,
      ].filter(Boolean).join(" · "),
    })));
  } catch (e) {
    h.fail(fail("couldn't load checkpoints", e));
  }
}

async function openSessions() {
  if (busy) return view.showToast("wait for the reply to finish first");
  view.status.setMode("PICKER");
  const h = openPicker({
    tui, above: editor, title: "chats",
    flat: true,
    onClose: refocusEditor,
    onPick: async (item) => {
      openChat(item.value, item.label);
    },
  });
  try {
    const rows = (await listSessions()).filter((r) => !incognitoIds.has(r.id));
    if (!rows.length) { h.close(); return view.showToast("no saved chats yet"); }
    h.setItems(rows.map((r) => {
      const cwd = (r as { cwd?: string }).cwd ?? (r as { workdir?: string }).workdir;
      const model = (r as { model?: string }).model;
      const parts = [new Date(r.updated).toLocaleString(), cwd, model].filter((p): p is string => !!p);
      return { value: r.id, label: r.title || "untitled", description: parts.join(" • ") };
    }));
  } catch (e) {
    h.fail(fail("couldn't load chats", e));
  }
}

async function askAside(question: string): Promise<void> {
  const aside = newSid();
  incognitoIds.add(aside);
  let streamed = "";
  let final = "";
  let failed = "";
  view.showToast("asking on the side…");
  try {
    for await (const ev of streamChat({ sid: aside, text: question, settings: chatSettingsForSend(), temporary: true })) {
      if (ev.t === "delta") streamed += ev.text ?? "";
      else if (ev.t === "final" && typeof ev.content === "string") final = ev.content;
      else if (ev.t === "error") failed = String(ev.text ?? "unknown error");
    }
  } catch (e) {
    failed = String(e);
  }
  const answer = (final || streamed).trim();
  // the aside is a card on the timeline, the same as a shell call: the question is its title, the answer hangs under it
  view.addShell(question, failed ? fail("aside failed", failed) : answer || "no answer", Boolean(failed), "aside");
  tui.requestRender();
}

function runCommand(full: string): void {
  const [cmd, ...rest] = full.split(/\s+/);
  const arg = rest.join(" ").trim();
  switch (cmd) {
    case "/exit":
    case "/quit": quit(); return;
    case "/image": {
      if (arg === "clear") {
        pendingImages = [];
        view.showToast("pictures removed");
        tui.requestRender();
        return;
      }
      const drop = /^drop\s+(\d+)$/.exec(arg);
      if (drop) {
        const n = Number(drop[1]);
        if (n < 1 || n > pendingImages.length) return view.addSystem(`no picture ${n} to remove`);
        const [gone] = pendingImages.splice(n - 1, 1);
        view.showToast(`removed ${gone.ref.name}`);
        tui.requestRender();
        return;
      }
      if (!arg) return view.addSystem("usage: /image <path to a picture>, /image drop <n>, or /image clear");
      const { paths } = findImagePaths(arg);
      if (!paths.length) return view.addSystem(`couldn't find a picture at ${arg}`);
      for (const p of paths) attachImage(p);
      return;
    }
    case "/shell": runLocalShell(arg); return;
    case "/stats": view.addShell("", renderStats().join("\n"), false, "stats"); return;
    case "/aside":
      if (!arg) return view.addSystem("usage: /aside <question>");
      void askAside(arg);
      return;
    case "/again": {
      if (busy) return view.showToast("wait for the reply to finish before retrying");
      if (!lastPrompt) return view.showToast("nothing to retry yet");
      view.showToast(lastDone?.isError ? "retrying the failed prompt" : "running the last prompt again");
      // a retry repeats the prompt, it does not add a second copy of it to the history
      retrying = true;
      void editor.onSubmit?.(lastPrompt);
      return;
    }
    case "/new":
      if (busy) return view.showToast("wait for the reply to finish before starting a new chat");
      startNewChat(DEFAULT_AGENT);
      liveLabel = "";
      attachLive(sid);
      view.status.ctxTokens = 0;
      view.status.ctxWindow = 0;
      void refreshCtx(sid);
      return;
    case "/stop": stopActiveRun(); return;
    case "/queue": void queueCommand(arg); return;
    case "/behave": void openMode(arg); return;
    case "/tpt": void touchpoint(arg); return;
    case "/progress": {
      const sub = arg.toLowerCase();
      if (!sub) {
        if (!planBar.get()) return view.showToast("no plan in this chat yet");
        planBar.toggle(); tui.requestRender(); return;
      }
      if (sub === "next" || sub === "skip" || sub === "finish" || sub === "clear") { void planAction(sub as "next" | "skip" | "finish" | "clear"); return; }
      if (sub === "edit") {
        const p = planBar.get();
        if (!p) return view.showToast("no plan in this chat yet");
        if (busy) return view.showToast("wait for the reply to finish first");
        planEditing = true;
        editor.setText(p.steps.join("\n"));
        view.showToast("edit the steps, one per line · enter saves · esc cancels");
        return;
      }
      view.showToast("usage: /progress [next|skip|finish|edit|clear]");
      return;
    }
    case "/incognito":
      if (busy) return view.showToast("wait for the reply to finish before starting a new chat");
      incognito = true;
      sid = newSid(); incognitoIds.add(sid); view.setSessionId(sid);
      clearSessionState();
      view.reset(); view.setSessModel(modelLabel); view.setEffort(effortName(effort));
      if (CFG.startScreen !== false) view.addBlock(ocGreeterBlock());
      view.showToast("incognito chat: not listed or kept in prompt history · agents can't see images here");
      liveLabel = "";
      attachLive(sid);
      view.status.ctxTokens = 0;
      view.status.ctxWindow = 0;
      void refreshCtx(sid);
      return;
    case "/sessions": void openSessions().catch((e) => view.addSystem(fail("couldn't open sessions", e))); return;
    case "/model": void openModels().catch((e) => view.addSystem(fail("couldn't open models", e))); return;
    case "/agent": {
      const [sub, ...restArgs] = arg.split(/\s+/).filter(Boolean);
      const rest = restArgs.join(" ").trim();
      if (!sub) { openAgent(); return; }
      if (sub === "default") {
        if (!rest) { view.addSystem(`default agent: ${DEFAULT_AGENT}. Change it with /agent default <name>`); return; }
        const name = rest.toLowerCase();
        if (name !== "default" && !listAgents().includes(name)) {
          view.addSystem(fail("no such agent", `"${rest}". Make it first with /agent add ${rest}`));
          return;
        }
        try {
          mkdirSync(DATA_DIR, { recursive: true });
          const tmp = DEFAULT_FILE + ".tmp";
          writeFileSync(tmp, name + "\n", "utf8");
          renameSync(tmp, DEFAULT_FILE);
        } catch (e) {
          view.addSystem(fail("couldn't save the default agent", e));
          return;
        }
        DEFAULT_AGENT = name;
        view.addSystem(`default agent is now ${name}. New conversations start with it.`);
        return;
      }
      if (sub === "add") {
        if (!rest) { view.addSystem("usage: /agent add <name>"); return; }
        const err = createAgent(rest);
        if (err) { view.addSystem(fail("couldn't create agent", err)); return; }
        startNewChat(rest.toLowerCase());
        return;
      }
      const name = sub.toLowerCase();
      if (name !== DEFAULT_AGENT && !listAgents().includes(name)) {
        view.addSystem(fail("no such agent", `"${sub}". Use /agent to pick one, or /agent add ${sub} to make it`));
        return;
      }
      startNewChat(name);
      return;
    }
    case "/tuning": {
      if (!arg) { openEffort(); return; }
      const parsed = parseEffort(arg);
      if (parsed == null) {
        view.addSystem(`unknown effort "${arg}" — use /tuning, or /tuning <off|low|medium|high|extra|0-4>`);
        return;
      }
      applyEffort(parsed, { persist: true, announce: true });
      return;
    }
    case "/thinking": view.toggleThinking(); return;
    case "/output": view.toggleTools(); return;
    case "/depth": setDepthCommand(arg); return;
    case "/copy": copyLastCodeBlock(); return;
    case "/copy-reply": copyLastReply(); return;
    case "/context": showCtxOverlay(); return;
    case "/insights": showUsageOverlay(); return;
    case "/level": if (arg) setTierByName(arg); else openTier(); return;
    case "/reset-insights": {
      // no argument shows the choices rather than wiping anything
      const scope = arg.toLowerCase();
      const names: Record<string, "5h" | "week" | "session" | "all"> = {
        "5h": "5h", "5-hour": "5h", "week": "week", "session": "session", "chat": "session", "all": "all",
      };
      if (!scope) {
        view.addSystem("usage: /reset-insights <5h|week|session|all>  ·  5h clears the last five hours, week clears the week, session clears this chat's counts");
        return;
      }
      const picked = names[scope];
      if (!picked) return view.addSystem(`unknown scope "${arg}" — use 5h, week, session or all`);
      usage.reset(picked, sid);
      const what = { "5h": "the last five hours", week: "the week", session: "this chat's counts", all: "all insights" }[picked];
      view.showToast(`cleared ${what}`);
      showUsageOverlay();
      return;
    }
    case "/find": {
      if (!arg) return view.addSystem("usage: /find <text>");
      const hits = view.searchTranscript(arg);
      if (!hits.length) return view.addSystem(`no matches for "${arg}"`);
      view.addSystem(`**${hits.length} match${hits.length === 1 ? "" : "es"} for "${arg}":**\n` + hits.map((h) => `- ${h}`).join("\n"));
      return;
    }
    case "/history": openPromptHistory(); return;
    case "/scroll": toggleNativeScroll(); return;
    case "/rewind": void openRewind(); return;
    case "/settings": openSettings(); return;
    case "/help": view.addSystem(HELP); return;
    default: view.addSystem(`unknown command: ${cmd} (try /help)`);
  }
}


let stopRequested = false;
let stopHook: (() => void) | null = null;
const STOPPED = Symbol("stopped");
async function* stoppable<T>(src: AsyncIterable<T>): AsyncGenerator<T> {
  const it = src[Symbol.asyncIterator]();
  const stopped = new Promise<typeof STOPPED>((res) => { stopHook = () => res(STOPPED); });
  try {
    while (true) {
      const r = await Promise.race([it.next(), stopped]);
      if (r === STOPPED) return;
      if (r.done) return;
      yield r.value;
    }
  } finally {
    stopHook = null;
    void it.return?.(undefined as any)?.catch?.(() => {});
  }
}
// /tpt: let the agent use the desktop for a short, chosen time, in this chat only.
// "/tpt <what you want>" turns the grant on (default scopes, 15 min) and sends that
// text as the first message. while the grant is live the chat is locked to the vision model.
// the server decides and keeps the grant; this just shows its answer and sends the task.
const TP_COMMANDS = new Set(["on", "off", "stop", "status", "grant", "start"]);
async function touchpoint(arg: string): Promise<void> {
  const text = arg.trim();
  const first = text.split(/\s+/)[0]?.toLowerCase() ?? "";
  const task = text && !TP_COMMANDS.has(first) ? text : "";
  try {
    const r = await postTouchpoint(sid, task ? "on" : text);
    view.addSystem(r.text);
    if (task && r.text.startsWith("touchpoint on")) await editor.onSubmit(task);
  } catch (e) {
    view.addSystem(fail("couldn't reach the server for /tpt", e));
  }
  tui.requestRender();
}

function stopActiveRun(): void {
  if (!busy) { view.showToast("nothing running"); tui.requestRender(); return; }
  if (stopRequested) return;
  stopRequested = true;
  pendingAsk = null;
  editor.setOverlay(null);
  runAbort?.abort();
  view.showToast("stopping…");
  stopHook?.();
  void postStop(sid).catch(() => view.showToast("could not reach the server to stop"));
  tui.requestRender();
}

// "/cmd <command>" runs in the local shell and shows the output in the transcript. it isn't sent to the agent.
// programs that take over the terminal. they need the real tty, so the TUI steps aside while they run
const FULLSCREEN = /^(sudo\s+)?(n?vim?|vi|nano|emacs|less|more|top|htop|man|tmux|screen|ssh)(\s|$)/;

function runFullscreen(cmd: string): void {
  tui.stop();
  try {
    spawnSync("bash", ["-lc", cmd], { cwd: process.cwd(), stdio: "inherit" });
  } finally {
    // the TUI owns the terminal again once the program exits
    (tui as unknown as { start?: () => void }).start?.();
    redraw();
  }
}

function runLocalShell(cmd: string): void {
  if (!cmd) return view.addSystem("usage: /shell <command>");
  if (FULLSCREEN.test(cmd)) return runFullscreen(cmd);
  const r = spawnSync("bash", ["-lc", cmd], { cwd: process.cwd(), encoding: "utf8", timeout: 60000, maxBuffer: 4 * 1024 * 1024 });
  const out = r.error ? fail("couldn't run", r.error) : `${r.stdout ?? ""}${r.stderr ?? ""}`.replace(/\s+$/, "");
  const note = r.error ? "" : r.signal ? `stopped by ${r.signal}` : r.status ? `exit ${r.status}` : "";
  view.addShell(cmd, [out, note].filter(Boolean).join("\n"), Boolean(r.error || r.signal || r.status));
}

editor.onSubmit = async (text: string) => {
  if (planEditing) {
    planEditing = false;
    const steps = text.split("\n").map((x) => x.trim()).filter(Boolean);
    editor.setText("");
    if (!steps.length) return view.showToast("a plan needs at least one step");
    void planAction("edit", { steps });
    return;
  }
  const msg = text.trim();
  if (!msg && !pendingImages.length) return;
  // whatever was loaded from history has now been sent (or queued) as a new message
  editingPrompt = null;
  // only real prompts go into history; slash commands are commands, not prompts
  if (!incognito && msg && !msg.startsWith("/") && !retrying) pushPromptHistory(promptHistory, msg);
  retrying = false;
  historyPos = -1;
  const firstWord = msg.split(/\s+/)[0];
  const isCustomCmd = msg.startsWith("/") && customCmds.some((c) => "/" + c.name === firstWord) &&
    !SLASH.some((s) => "/" + s.label === firstWord);
  if (msg.startsWith("/") && !isCustomCmd) { editor.setText(""); runCommand(msg); tui.requestRender(); return; }
  if (busy) {
    // a reply is going: park the message on the server's queue. ctrl+enter pulls it in.
    // with send-immediately (settings) it goes straight into the reply instead.
    // pictures wait for the next send, since the queue carries text only
    editor.setText("");
    if (msg) {
      const now = CFG.queuedMessages === "send-immediately";
      void queuePrompt(msg).then(() => (now ? injectNext() : undefined));
    }
    return;
  }
  editor.setText("");
  if (msg) lastPrompt = msg;
  // a finished plan from the last task is stale once a new prompt goes out: drop it so it
  // does not sit at the top of the screen as if it still meant something
  if (planBar.get()?.status === "done") { planBar.set(null); void postPlan(sid, "clear").catch(() => {}); }

  busy = true;
  refreshTitle();
  chatBarBusy = true;
  syncHotTimer();
  pendingAsk = null;
  usage.recordMessage(sid);
  recordPrompt();
  view.beginRun();
  view.status.setMode("BUSY");
  view.setSessModel(modelLabel);
  tui.requestRender();

  try {
    liveLocal = true;   // the bus echoes our own run too: the POST stream is the copy in the view
    const sent = hasPath(msg) ? `[working directory: ${process.cwd()}]\n\n${msg}` : msg;
    // pictures waiting to go: upload them first, so the server gets them with this message
    const runImages = pendingImages;
    pendingImages = [];
    const atts = await Promise.all(runImages.map((p) => p.upload));
    const files = runImages.flatMap((p, i) => (atts[i] ? [{ name: p.ref.name, att: atts[i] }] : []));
    // the request is aborted when the run is stopped: without it the response keeps
    // streaming until the server closes it, and every stop leaks an open connection
    runAbort = new AbortController();
    const abort = runAbort;
    if (stopRequested) abort.abort();  // esc landed while attachments uploaded
    // only the pictures that actually made it to the server are drawn under the message
    shownImages = runImages.filter((_, i) => atts[i]).map((p) => p.ref);
    let turns = 0;
    let notifiedThisRun = false;
    for await (const ev of stoppable(streamChat({ sid, text: sent, settings: chatSettingsForSend(), temporary: incognito, files }, abort.signal))) {
      if (ev.t === "echo") {
        // our own message — and a queued one the server picked up as the next turn in this stream
        const said = echoTextOf(ev);
        if (turns > 0) lastDone = view.finish();
        const imgs = turns === 0 ? shownImages : [];
        shownImages = [];
        if (said || imgs.length) view.addUser(said, imgs);
        // the text of our own message, so the bus echo of it is recognised and ignored
        if (said) lastOwnEcho = said;
        if (turns > 0) view.beginRun();
        turns++;
        tui.requestRender();
        continue;
      }
      if (ev.t === "queue") { setQueue(ev.queue); tui.requestRender(); continue; }
      if (ev.t === "calls") stats.tools += (ev.calls ?? []).length;
      if (ev.t === "calls") {
        for (const c of ev.calls ?? []) {
          if (c.name !== "ask_user") continue;
          const qs = parseAsk(c.args);
          if (qs.length) pendingAsk = { key: String(c.id ?? Date.now()), qs };
        }
      }
      if (ev.t === "tool" && (ev.denied || /^\s*error/i.test(String(ev.out ?? "")))) stats.failed++;
      if (ev.t === "ctx") {
        const w = typeof ev.window === "number" ? ev.window : (typeof ev.ctxWindow === "number" ? ev.ctxWindow : 0);
        const t = typeof ev.tokens === "number" ? ev.tokens : (typeof ev.ctxTokens === "number" ? ev.ctxTokens : 0);
        if (w && t && Math.round(t / w * 100) >= 80) stats.ctxHits++;
        usage.recordCtx(sid, t, w);
      }
      if (ev.t === "usage") {
        const u = (ev as any).usage ?? ev;
        const inp = u.input ?? u.input_tokens ?? u.inputTokens ?? u.in ?? 0;
        const outp = u.output ?? u.output_tokens ?? u.outputTokens ?? u.out ?? 0;
        if (typeof inp === "number" && inp > 0) usage.recordInput(sid, inp, { thinking: effort, window: view.status.ctxWindow ?? 0, model: modelLabel });
        if (typeof inp === "number" || typeof outp === "number") recordTokens(Number(inp) || 0, Number(outp) || 0);
      }
      if (ev.t === "plan") { setPlan(ev); continue; }
      if (ev.t === "approve") { approvalQueue.push(approvalFromEvent(ev)); showNextApproval(); continue; }
      if (ev.t === "change") { view.showToast(`changed ${ev.name || "a file"}`); continue; }
      view.apply(ev);
      tui.requestRender();
    }
    if (stopRequested) {
      // wait for the server to end the run, but never forever: an endless wait here
      // would keep the finally block from running and leave the app stuck on "stopping…"
      for (let i = 0; i < 6 && !(await waitForStop(sid, 1000)); i++) view.showToast("still stopping on the server…");
    }
    const fin = view.finish();
    if (stopRequested) {
      lastDone = { ...fin, bits: "stopped · " + fin.bits, isError: false };
      view.showToast("run stopped");
    } else {
      lastDone = fin;
    }
    usage.recordDuration(sid, fin.ms);
    if (CFG.bellAfterMs > 0 && fin.ms >= CFG.bellAfterMs) { try { if (process.stdout.isTTY) process.stdout.write("\x07"); } catch {} }
    // one notification per run: the key was the duration, so a second run of the same
    // length in the same chat never notified
    if (!notifiedThisRun) { notifiedThisRun = true; notifyDone(fin.ms, view.run?.tools ?? 0); }
  } catch (e) {
    if (stopRequested) {
      const fin = view.finish();
      lastDone = { ...fin, bits: "stopped · " + fin.bits, isError: false };
      view.showToast("run stopped");
    } else {
      lastDone = { ms: 0, bits: "error", isError: true };
      view.apply({ t: "error", text: String(e) });
    }
  } finally {
    liveLocal = false;
    busy = false;
    refreshTitle();
    chatBarBusy = false;
    view.status.setMode(liveRemote ? "BUSY" : "IDLE");
    if (!liveRemote) view.clearRun();
    syncHotTimer();
    stopRequested = false;
    usage.flush();
    tui.requestRender();
    openPendingAsk();
  }
};

// no clear here: the scrollback above the prompt belongs to the user's terminal
if (process.stdout.isTTY) {
  process.stdout.write(nativeScroll ? "\x1b[?2004h" : "\x1b[?1049h\x1b[?1000h\x1b[?1006h\x1b[?2004h");
  process.once("exit", () => { try { process.stdout.write("\x1b[?2004l\x1b[?1006l\x1b[?1000l\x1b[?1049l"); } catch {} });
}
paintTerminal();
tui.start();
void startup();

