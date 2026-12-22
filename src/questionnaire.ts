import { truncateToWidth, visibleWidth } from "@earendil-works/pi-tui";
import type { Overlay } from "./composer.ts";
import { titleLine, hintLine, cyan, bold, dim, markOn, markOff } from "./style.ts";

export interface AskQuestion { question: string; options: string[] }

export function parseAsk(args: any): AskQuestion[] {
  const list: any[] = args && Array.isArray(args.questions) ? args.questions : [];
  return list
    .map((q: any) => ({
      question: String(q && q.question || "").trim(),
      options: Array.isArray(q && q.options)
        ? q.options.map((o: any) => String(o).trim()).filter(Boolean).slice(0, 6)
        : [],
    }))
    .filter((q: AskQuestion) => q.question && q.options.length >= 2)
    .slice(0, 4);
}

type Ans = number | "other" | null | undefined;

const MAX_LIST = 6;
const PAGE_LINES = 1 + 1 + MAX_LIST + 1;


export class Questionnaire implements Overlay {
  private qs: AskQuestion[];
  private page = 0;
  private ans: Ans[];
  private other: string[];
  private focus = 0;

  onSubmit?: (text: string) => void;
  onDismiss?: () => void;

  constructor(opts: {
    qs: AskQuestion[];
    onSubmit: (text: string) => void;
    onDismiss: () => void;
  }) {
    this.qs = opts.qs;
    this.ans = opts.qs.map(() => undefined);
    this.other = opts.qs.map(() => "");
    this.onSubmit = opts.onSubmit;
    this.onDismiss = opts.onDismiss;
  }

  private reviewing(): boolean {
    return this.page >= this.qs.length;
  }

  private rowCount(): number {
    return this.reviewing() ? this.qs.length + 1 : this.qs[this.page].options.length + 1;
  }

  private answerText(i: number): string {
    const a = this.ans[i];
    if (a === undefined) return "No answer";
    if (a === null) return "Skipped";
    if (a === "other") return this.other[i].trim() || "No answer";
    return this.qs[i].options[a];
  }

  private go(page: number) {
    this.page = Math.max(0, Math.min(this.qs.length, page));
    this.focus = 0;
  }

  private choose(option: number) {
    this.ans[this.page] = option;
    this.go(this.page + 1);
  }

  private submit() {
    const lines = this.qs.map((q, i) => `${i + 1}. ${q.question} — ${this.answerText(i)}`);
    this.onSubmit?.("Answers to my questions:\n" + lines.join("\n"));
  }

  handleInput(data: string) {
    if (data === "\x1b") { this.onDismiss?.(); return; }
    if (data === "\x1b[D") { this.go(this.page - 1); return; }
    if (data === "\x1b[C") { this.go(this.page + 1); return; }
    if (data === "\x1b[A" || data === "\x1b[B") {
      const n = this.rowCount();
      this.focus = (this.focus + (data === "\x1b[A" ? -1 : 1) + n) % n;
      return;
    }

    if (this.reviewing()) {
      if (data === "\r" || data === "\n") {
        if (this.focus < this.qs.length) this.go(this.focus);
        else this.submit();
      }
      return;
    }

    const q = this.qs[this.page];
    if (this.focus === q.options.length) {
      if (data === "\x7f" || data === "\b") {
        this.other[this.page] = this.other[this.page].slice(0, -1);
        return;
      }
      if (data === "\r" || data === "\n") {
        if (this.other[this.page].trim()) { this.ans[this.page] = "other"; this.go(this.page + 1); }
        return;
      }
      if (data.length === 1 && data >= " " && data <= "~") this.other[this.page] += data;
      return;
    }

    if (data === "\r" || data === "\n") { this.choose(this.focus); return; }
    if (/^[1-9]$/.test(data)) {
      const o = Number(data) - 1;
      if (o < q.options.length) this.choose(o);
    }
  }

  render(width: number): string[] {
    const inner = Math.max(10, width - 4);
    const row = (s: string) => truncateToWidth(s, width);
    const out: string[] = [];
    out.push(titleLine("questions", `${this.page + 1}/${this.qs.length + 1}`, width));

    if (this.reviewing()) {
      this.qs.forEach((q, i) => {
        const sel = i === this.focus;
        const text = `${i + 1}. ${q.question}`;
        const label = sel ? bold(text) : text;
        out.push(row((sel ? markOn() : markOff()) + label + "  " + dim("— " + this.answerText(i))));
      });
      const sel = this.focus === this.qs.length;
      out.push(row((sel ? markOn() : markOff()) + (sel ? bold("Submit answers") : "Submit answers")));
      out.push(hintLine(["↑↓ move", "enter open/submit", "esc close"], width));
    } else {
      const q = this.qs[this.page];
      out.push(row(bold(q.question)));
      const items = [...q.options.map((o, k) => ({ key: String(k + 1), label: o, chosen: this.ans[this.page] === k })),
        { key: "✎", label: this.other[this.page] || "Something else", chosen: this.ans[this.page] === "other" }];
      const sel = Math.min(this.focus, items.length - 1);
      const start = Math.max(0, Math.min(sel - Math.floor(MAX_LIST / 2), items.length - MAX_LIST));
      for (let i = start; i < Math.min(items.length, start + MAX_LIST); i++) {
        const it = items[i];
        const focused = i === sel;
        const isOther = i === q.options.length;
        const cursor = focused && isOther ? "▏" : "";
        const label = isOther && !this.other[this.page] ? dim(it.label) : it.label;
        const mark = it.chosen ? cyan(" ✓") : "";
        const text = `${it.key}  ${label}${cursor}${mark}`;
        out.push(row((focused ? markOn() : markOff()) + (focused ? bold(text) : text)));
      }
      const hint = this.focus === q.options.length
        ? hintLine(["type your answer", "enter keep", "esc close"], width)
        : hintLine(["1-9 pick", "↑↓ move", "←→ page", "esc close"], width);
      out.push(hint);
    }

    while (out.length < PAGE_LINES) out.push("");
    return out.slice(0, PAGE_LINES);
  }
}

