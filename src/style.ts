import { truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";
import { darkPalette, terminalInk } from "./theme.ts";

// kept the name "cyan" for every existing call site, but it now follows the
// theme's accent color instead of a hardcoded ANSI 36 — one accent, everywhere
export const cyan = (s: string) => terminalInk(darkPalette().accent)(s);
export const bold = (s: string) => `\x1b[1m${s}\x1b[22m`;
export const dim = (s: string) => `\x1b[2m${s}\x1b[22m`;
// the grey of the composer frame: rules, corners and the thin edges all use this one ink,
// so the top rule, the foot rule and the sides read as one connected line
const FRAME_GREY = "38;5;240"; // the terminal scheme's dim grey; other schemes bring their own
export const frameGrey = (s: string) => terminalInk(darkPalette().dim === "dim" ? FRAME_GREY : darkPalette().dim)(s);

// the marker reads the palette when it is drawn, so a theme change reaches it too
export const markOn = (): string => cyan(">") + " ";
export const markOff = (): string => "  ";
// kept for the call sites that read them as values
export const MARK_ON = markOn();
export const MARK_OFF = markOff();

export function titleLine(title: string, right: string, width: number): string {
  const gap = Math.max(1, width - visibleWidth(title) - visibleWidth(right));
  return truncateToWidth(bold(title) + " ".repeat(gap) + dim(right), width);
}

export function hintLine(pairs: string[], width: number): string {
  return truncateToWidth(dim(pairs.join(" · ")), width);
}

