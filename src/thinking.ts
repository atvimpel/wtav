import { truncateToWidth, visibleWidth, type Component } from "@earendil-works/pi-tui";
import { RAIL, railGap } from "./layout.ts";

const dim = (s: string) => `\x1b[2m${s}\x1b[22m`;
// the thinking block hangs off the reply: its text sits one step in from the rail
// body text sits at the same column as the tool children's titles (col 6)
const INDENT = " " + RAIL.line + "    ";  // 6 cells: text lands on col 6
const HINT = "ctrl+t peek";

function wrap(par: string, w: number): string[] {
  const words = par.split(/\s+/).filter(Boolean);
  const out: string[] = [];
  const lim = Math.max(1, w);
  let line = "";
  for (const word of words) {
    let rest = word;
    while (visibleWidth(rest) > lim) {
      if (line) { out.push(line); line = ""; }
      const chunk = truncateToWidth(rest, lim, "");
      if (!chunk) break;
      out.push(chunk);
      rest = rest.slice(chunk.length);
    }
    if (!line) line = rest;
    else if (visibleWidth(line) + 1 + visibleWidth(rest) <= lim) line += " " + rest;
    else { out.push(line); line = rest; }
  }
  if (line) out.push(line);
  return out;
}

// collapsed by default: one node on the rail with a summary and the key to open it.
// opened (ctrl+t): the same node with the full reasoning hanging under it.
export class ThinkingBlock implements Component {
  private text = "";
  private visible = false;
  // when the first reasoning arrived and when it last grew, so the summary can say how long it took
  private t0 = 0;
  private t1 = 0;
  // paragraph-by-paragraph: earlier paragraphs are wrapped once and kept, only the
  // one being written gets re-wrapped. keeps a long reasoning stream linear.
  private width = -1;
  private prev: string[] = [];
  private wrapped: string[][] = [];
  private lines: string[] = [];
  private linesOf = "";

  set(visible: boolean, text: string) {
    if (this.visible === visible && this.text === text) return;
    if (text !== this.text && text.trim()) {
      const now = Date.now();
      if (!this.t0) this.t0 = now;
      this.t1 = now;
    }
    this.visible = visible;
    this.text = text;
  }

  private paragraphs(body: string): string[] {
    return body.split(/\n\s*\n|\n/).map((p) => p.trim()).filter(Boolean);
  }

  private summary(count: number): string {
    const secs = Math.max(0, Math.round((this.t1 - this.t0) / 1000));
    return `thinking · ${count} paragraph${count === 1 ? "" : "s"} · ${secs}s`;
  }

  render(width: number): string[] {
    const body = this.text.trim();
    if (!body) return [];
    const paras = this.paragraphs(body);

    if (!this.visible) {
      return [truncateToWidth(` ${RAIL.branch} ${dim(RAIL.nodeOpen)} ${dim(this.summary(paras.length))}   ${dim(HINT)}`, width)];
    }

    if (width !== this.width) { this.width = width; this.prev = []; this.wrapped = []; this.lines = []; this.linesOf = ""; }
    if (this.linesOf === body && this.lines.length) return this.lines;

    const w = Math.max(8, width - visibleWidth(INDENT));
    for (let i = 0; i < paras.length; i++) {
      if (this.prev[i] === paras[i] && this.wrapped[i]) continue;
      this.prev[i] = paras[i];
      this.wrapped[i] = wrap(paras[i], w);
    }
    this.prev.length = paras.length;
    this.wrapped.length = paras.length;

    const lines: string[] = [truncateToWidth(` ${RAIL.branch} ${RAIL.nodeNow} ${dim(this.summary(paras.length))}`, width)];
    paras.forEach((_, i) => {
      if (i > 0) lines.push(truncateToWidth(dim(railGap()), width));
      for (const l of this.wrapped[i]) lines.push(truncateToWidth(dim(INDENT + l), width));
    });
    this.lines = lines;
    this.linesOf = body;
    return lines;
  }

  invalidate() { this.linesOf = ""; }
}
