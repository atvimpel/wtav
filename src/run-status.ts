// live run status line, shown above composer during runs

import type { Component } from "@earendil-works/pi-tui";
import { truncateToWidth } from "@earendil-works/pi-tui";
import { toolVerb } from "./verbs.ts";
import { ocTokFmt, animMs, animOn, darkPalette, terminalInk } from "./theme.ts";
import { greyShimmer } from "./shimmer.ts";
import { RAIL, railGap, railRow } from "./layout.ts";

const ASCII = process.env.TERM === "dumb" || process.env.VIMPEL_ASCII === "1";
// the rail growing and settling, same shapes as the rest of the timeline; ascii falls back to a plain spinner
const SPINNER_FRAMES: readonly string[] = ASCII ? ["-", "\\", "|", "/"] : RAIL.frames;
const FRAME_MS = 120;   // scaled by the animation speed in settings
const sgr = (open: number, close: number) => (s: string) => process.env.NO_COLOR ? s : `\x1b[${open}m${s}\x1b[${close}m`;
const dim = sgr(2, 22);
// the accent of the current colour scheme, read on each call
const cyan = (s: string) => process.env.NO_COLOR ? s : terminalInk(darkPalette().accent)(s);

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

  start(verb = "Thinking") {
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
    // idle: nothing drawn, so no stray rule sits above the composer
    if (!this.running) return [];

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

    // no rule: the status is a branch on the continuous rail, with the rail line carried above it
    return [
      railGap(),
      truncateToWidth(railRow(RAIL.branch, line), width),
    ];
  }
}
