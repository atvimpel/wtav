// grey shimmer: a soft wave of light running along a line of text. the same motion as the
// hypercode label (see slider.ts), without colour. used for the running verb and active tool calls.
import { animClock, animMs, animOn, greyPair } from "./theme.ts";

// eases between the scheme's dim colour and its text colour and back, so the wave pulses rather than cycles
export function greyAt(t: number): [number, number, number] {
  const x = ((t % 1) + 1) % 1;
  const k = x < 0.5 ? x * 2 : (1 - x) * 2;
  const [lo, hi] = greyPair();
  return [0, 1, 2].map((i) => Math.round(lo[i] + (hi[i] - lo[i]) * k)) as [number, number, number];
}

// bold text with the wave running through it. with animation off it stays a plain bold line
export function greyShimmer(text: string, phase = animClock() / animMs(900)): string {
  if (!animOn()) return `\x1b[1m${text}\x1b[22m`;
  const chars = Array.from(text);
  const body = chars.map((ch, k) => {
    const [r, g, b] = greyAt(phase - k * 0.06);
    return `\x1b[38;2;${r};${g};${b}m${ch}`;
  }).join("");
  return `\x1b[1m${body}\x1b[39m\x1b[22m`;
}
