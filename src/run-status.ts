// live run status line, shown above composer during runs

import type { Component } from "@earendil-works/pi-tui";
import { truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";
import { toolVerb } from "./verbs.ts";
import { ocTokFmt, animMs, animOn, darkPalette, terminalInk } from "./theme.ts";
import { greyShimmer } from "./shimmer.ts";
import { RAIL, railGap, railRow } from "./layout.ts";
import { frameGrey } from "./style.ts";

const ASCII = process.env.TERM === "dumb" || process.env.VIMPEL_ASCII === "1";
// the rail growing and settling, same shapes as the rest of the timeline; ascii falls back to a plain spinner
const SPINNER_FRAMES: readonly string[] = ASCII ? ["-", "\\", "|", "/"] : RAIL.frames;
const FRAME_MS = 120;   // scaled by the animation speed in settings
const sgr = (open: number, close: number) => (s: string) => process.env.NO_COLOR ? s : `\x1b[${open}m${s}\x1b[${close}m`;
const dim = sgr(2, 22);
// the accent of the current colour scheme, read on each call
const cyan = (s: string) => process.env.NO_COLOR ? s : terminalInk(darkPalette().accent)(s);

// the resting rule above the composer while nothing is running: one plain rule all the way
// across, so the composer always keeps its top edge (no fade, no short branch)
function restingRule(width: number): string {
  const span = Math.max(0, width - 4); // railRow adds " ├─ " (4 cells)
  if (span < 4) return "";
  // dashes to the corner: the top edge turns down into the composer's thin right edge
  return frameGrey((ASCII ? "-" : "─").repeat(span - 1) + (ASCII ? "+" : "┐"));
}

export class RunStatusLine implements Component {
  private startTime = 0;
  private verb = "Thinking";
  private tokIn = 0;
  private tokOut = 0;
  private running = false;
  private agent = "";

  setAgent(name: string) {
    this.agent = name;
  }

  isRunning(): boolean {
    return this.running;
  }

  // the server knows when the run started: line the clock up with it on a re-attach
  setStart(ms: number) {
    if (this.running && ms > 0) this.startTime = ms;
  }

  // keep: the run is already going (a queued message taking its turn, or a re-attach) - the
  // clock and the token counts carry on instead of dropping back to zero
  start(verb = "Thinking", keep = false) {
    if (keep && this.running) {
      this.verb = verb;
      return;
    }
    this.startTime = Date.now();
    this.verb = verb;
    this.tokIn = 0;
    this.tokOut = 0;
    this.running = true;
  }

  stop() {
    this.running = false;
  }

  setVerb(verb: string) {
    this.verb = verb;
  }

  setTokens(input: number, output: number) {
    this.tokIn = input;
    this.tokOut = output;
  }

  setToolName(name: string) {
    this.verb = toolVerb(name);
  }

  invalidate() {}

  render(width: number): string[] {
    // idle: the resting rule holds this slot; the run status takes it over the moment a run starts
    if (!this.running) {
      const rule = restingRule(width);
      return rule ? [railGap(), truncateToWidth(railRow(RAIL.branch, rule), width)] : [];
    }

    // animation off: the spinner holds its first frame
    const tick = animOn() ? Math.floor((Date.now() - this.startTime) / animMs(FRAME_MS)) : 0;
    const spinner = SPINNER_FRAMES[tick % SPINNER_FRAMES.length];

    const elapsed = Math.floor((Date.now() - this.startTime) / 1000);
    const mins = Math.floor(elapsed / 60);
    const secs = elapsed % 60;
    const elapsedText = mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;

    const up = ASCII ? "^" : "↑";
    const down = ASCII ? "v" : "↓";
    const tokensText = this.tokIn || this.tokOut
      ? ` · ${up}${ocTokFmt(this.tokIn)} ${down}${ocTokFmt(this.tokOut)}`
      : "";
    const label = this.agent ? `${this.agent} is ${this.verb.toLowerCase()}` : this.verb;
    const line = `${cyan(spinner)} ${greyShimmer(label + (ASCII ? "..." : "…"))} ${dim(`(${elapsedText}${tokensText} · esc to interrupt)`)}`;

    // the top edge stays whole during a run too: the status sits on the rule, and the rule
    // carries on past it to the corner, same grey as the resting rule, so the frame never breaks
    const inner = Math.max(0, width - 1);
    const head = truncateToWidth(railRow(RAIL.branch, line), inner);
    const room = Math.max(0, inner - visibleWidth(head));
    const fill = room > 1 ? ` ${frameGrey((ASCII ? "-" : "─").repeat(room - 1))}` : " ".repeat(room);
    return [railGap(), head + fill + frameGrey(ASCII ? "+" : "┐")];
  }
}
