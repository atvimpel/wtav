
import { CFG, ocTokFmt, ocUsd, darkPalette, terminalInk } from "./theme.ts";

const sgr = (open: number, close: number) => (s: string) => `\x1b[${open}m${s}\x1b[${close}m`;
export const dim = sgr(2, 22);
export const bold = sgr(1, 22);
export const red = terminalInk(darkPalette().error);
export const green = terminalInk(darkPalette().success);
export const yellow = sgr(33, 39);
export const cyan = terminalInk(darkPalette().accent);

// ---- diff ----
export type DiffOp = [string, string];

export function ocDiffPick(a: any, names: string[]): string | null {
  for (const n of names) if (a && typeof a[n] === "string") return a[n];
  return null;
}

// the lines of a text: CRLF is normalised and a final newline does not add an empty line,
// so a file that only gained its trailing newline does not look like a deletion
function linesOf(text: string): string[] {
  const norm = String(text ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const out = norm.split("\n");
  if (out.length > 1 && out[out.length - 1] === "") out.pop();
  return out;
}

export function ocDiffOps(oldText: string, newText: string): DiffOp[] {
  const A = linesOf(oldText), B = linesOf(newText);
  let p = 0;
  while (p < A.length && p < B.length && A[p] === B[p]) p++;
  let q = 0;
  while (q < A.length - p && q < B.length - p && A[A.length - 1 - q] === B[B.length - 1 - q]) q++;
  const a = A.slice(p, A.length - q), b = B.slice(p, B.length - q);
  const ops: DiffOp[] = [];
  for (let i = Math.max(0, p - 2); i < p; i++) ops.push([" ", A[i]]);
  if (a.length * b.length <= 40000) {
    const dp: Uint16Array[] = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
    for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--) dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    let i = 0, j = 0;
    while (i < a.length && j < b.length) {
      if (a[i] === b[j]) { ops.push([" ", a[i]]); i++; j++; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) ops.push(["-", a[i++]]);
      else ops.push(["+", b[j++]]);
    }
    while (i < a.length) ops.push(["-", a[i++]]);
    while (j < b.length) ops.push(["+", b[j++]]);
  } else {
    for (const l of a) ops.push(["-", l]);
    for (const l of b) ops.push(["+", l]);
  }
  for (let i = A.length - q; i < Math.min(A.length, A.length - q + 2); i++) ops.push([" ", A[i]]);
  return ops;
}

export function ocDiffBuild(toolName: string, args: any): DiffOp[] {
  try {
    let a = args;
    if (typeof a === "string") { try { a = JSON.parse(a); } catch { return []; } }
    if (!a || typeof a !== "object") return [];
    const name = String(toolName || "").toLowerCase().replace(/^.*[.:\/]/, "");
    let ops: DiffOp[] = [];
    const OLD = ["oldText", "old_string", "oldString", "old_str", "oldStr", "old"];
    const NEW = ["newText", "new_string", "newString", "new_str", "newStr", "new"];
    if (/^(edit|str_replace|replace|multiedit|multi_edit)$/.test(name)) {
      const pairs = Array.isArray(a.edits) ? a.edits : [a];
      pairs.forEach((e: any, idx: number) => {
        const o = ocDiffPick(e, OLD), n = ocDiffPick(e, NEW);
        if (o === null || n === null) return;
        if (idx > 0) ops.push(["~", ""]);
        ops = ops.concat(ocDiffOps(o, n));
      });
    } else if (/^(write|create|create_file|write_file)$/.test(name)) {
      const c = ocDiffPick(a, ["content", "text", "contents", "data"]);
      if (c === null) return [];
      const ls = c.split("\n");
      for (const l of ls.slice(0, 8)) ops.push(["+", l]);
      if (ls.length > 8) ops.push(["…", "… +" + (ls.length - 8) + " more lines"]);
    } else if (/^(apply_patch|patch)$/.test(name)) {
      const t = ocDiffPick(a, ["input", "patch", "diff", "content"]);
      if (t === null) return [];
      for (const l of t.split("\n")) {
        if (/^\*\*\* (Begin|End) Patch/.test(l)) continue;
        if (/^\*\*\* /.test(l)) ops.push(["#", l.slice(4)]);
        else if (/^(\+\+\+|---) /.test(l)) ops.push(["#", l]);
        else if (l.startsWith("@@")) ops.push(["@", l]);
        else if (l.startsWith("+")) ops.push(["+", l.slice(1)]);
        else if (l.startsWith("-")) ops.push(["-", l.slice(1)]);
        else if (l.startsWith(" ")) ops.push([" ", l.slice(1)]);
      }
    }
    if (!ops.length) return [];
    const squashed: DiffOp[] = [];
    for (let i = 0; i < ops.length;) {
      if (ops[i][0] !== " ") { squashed.push(ops[i++]); continue; }
      let j = i;
      while (j < ops.length && ops[j][0] === " ") j++;
      if (j - i > 5) squashed.push(ops[i], ops[i + 1], ["~", ""], ops[j - 2], ops[j - 1]);
      else for (let k = i; k < j; k++) squashed.push(ops[k]);
      i = j;
    }
    return squashed;
  } catch { return []; }
}

const diffCache = new WeakMap<object, DiffOp[]>();
export function ocDiffCached(toolName: string, args: any): DiffOp[] {
  if (args && typeof args === "object") {
    const hit = diffCache.get(args);
    if (hit) return hit;
    const ops = ocDiffBuild(toolName, args);
    diffCache.set(args, ops);
    return ops;
  }
  return ocDiffBuild(toolName, args);
}

export function ocDiffHasBothSides(hunk: DiffOp[]): boolean {
  return hunk.some(([k]) => k === "-") && hunk.some(([k]) => k === "+");
}

export function ocDiffMode(width: number): "inline" | "split" {
  const m = (CFG as any).inlineDiff;
  if (m === true || m === "inline") return "inline";
  return width >= (CFG.diffSplitMin || 140) ? "split" : "inline";
}

// ---- hunks (NEW) ----
export function ocDiffHunks(ops: DiffOp[]): DiffOp[][] {
  const hunks: DiffOp[][] = [[]];
  for (const op of ops) {
    if (op[0] === "~") { if (hunks[hunks.length - 1].length) hunks.push([]); continue; }
    hunks[hunks.length - 1].push(op);
  }
  return hunks.filter((h) => h.length);
}
export function ocDiffHunksFor(toolName: string, args: any): DiffOp[][] {
  return ocDiffHunks(ocDiffCached(toolName, args));
}
export function ocDiffHunkCounts(hunk: DiffOp[]): { add: number; del: number; lines: number } {
  let add = 0, del = 0;
  for (const [k] of hunk) { if (k === "+") add++; else if (k === "-") del++; }
  return { add, del, lines: add + del };
}

// ---- word-level highlight (NEW) ----
export function ocWordDiffPair(oldLine: string, newLine: string, markOld: string, markNew: string): [string, string] | null {
  const a = String(oldLine), b = String(newLine);
  if (!a || !b || a === b) return null;
  let pre = 0;
  while (pre < a.length && pre < b.length && a[pre] === b[pre]) pre++;
  let suf = 0;
  while (suf < a.length - pre && suf < b.length - pre && a[a.length - 1 - suf] === b[b.length - 1 - suf]) suf++;
  if (pre === 0 && suf === 0) return null;
  const oldMid = a.slice(pre, a.length - suf), newMid = b.slice(pre, b.length - suf);
  if (!oldMid && !newMid) return null;
  return [
    a.slice(0, pre) + (oldMid ? markOld + oldMid + "\x1b[49m" : "") + a.slice(a.length - suf),
    b.slice(0, pre) + (newMid ? markNew + newMid + "\x1b[49m" : "") + b.slice(b.length - suf),
  ];
}
const stripAnsiLen = (s: string) => Array.from(s.replace(/\x1b\[[0-9;]*m/g, "")).length;

// ---- EDITED: unified render, screenshot frame ----
export function ocDiffRenderUnified(ops: DiffOp[], width: number, startLine = 1): string[] {
  const MAX = 30;
  const clip = (t: string, maxW: number) => Array.from(String(t).replace(/\t/g, "  ").replace(/\r/g, "")).slice(0, Math.max(0, maxW)).join("");
  let oldN = startLine, newN = startLine, maxN = startLine;
  for (const [k] of ops) {
    if (k === " ") { maxN = Math.max(maxN, oldN, newN); oldN++; newN++; }
    else if (k === "-") { maxN = Math.max(maxN, oldN); oldN++; }
    else if (k === "+") { maxN = Math.max(maxN, newN); newN++; }
  }
  const gw = String(Math.max(maxN, 1)).length;
  const bodyW = Math.max(0, width - 8 - gw);
  const styled = new Map<number, string>();
  for (let i = 0; i < ops.length;) {
    if (ops[i][0] !== "-") { i++; continue; }
    let j = i; while (j < ops.length && ops[j][0] === "-") j++;
    let k = j; while (k < ops.length && ops[k][0] === "+") k++;
    const dels = ops.slice(i, j), adds = ops.slice(j, k);
    for (let n = 0; n < Math.min(dels.length, adds.length); n++) {
      const pair = ocWordDiffPair(clip(dels[n][1], bodyW), clip(adds[n][1], bodyW), "\x1b[1m\x1b[48;5;88m", "\x1b[1m\x1b[48;5;28m");
      if (pair) { styled.set(i + n, pair[0]); styled.set(j + n, pair[1]); }
    }
    i = k;
  }
  const rows: string[] = [];
  let hidden = 0;
  oldN = startLine; newN = startLine;
  ops.forEach((op, idx) => {
    const k = op[0], t = op[1];
    if (rows.length >= MAX) { hidden++; return; }
    if (k === "~") return;
    const gutter = (num: number, mark: string) => String(num).padStart(gw) + mark;
    if (k === "+" || k === "-") {
      const isAdd = k === "+";
      const num = isAdd ? newN++ : oldN++;
      const tint = isAdd ? "\x1b[48;5;22m" : "\x1b[48;5;52m";
      const body = styled.get(idx) ?? clip(t, bodyW);
      const left = dim("  │ ") + dim(gutter(num, k)) + dim(" │ ");
      const pad = " ".repeat(Math.max(0, width - stripAnsiLen(left) - stripAnsiLen(body) - 1));
      rows.push(left + tint + " " + body + pad + "\x1b[49m");
    } else if (k === " ") {
      const num = oldN; oldN++; newN++;
      rows.push(dim("  │ ") + dim(gutter(num, " ")) + dim(" │ ") + dim(clip(t, bodyW)));
    } else if (k === "@") rows.push(dim("  │ ") + dim(" ".repeat(gw + 1) + " │ ") + cyan(clip(t, bodyW)));
    else if (k === "#") rows.push(dim("  │ ") + dim(" ".repeat(gw + 1) + " │ ") + bold(dim(clip(t, bodyW))));
    else rows.push(dim("  │ ") + dim(" ".repeat(gw + 1) + " │ ") + dim(t ? clip(t, bodyW) : "⋯"));
  });
  if (hidden) rows.push(dim("  │ ") + dim(" ".repeat(gw + 1) + " │ ") + dim("… +" + hidden + " more lines"));
  return rows;
}

export function ocDiffRenderSplit(ops: DiffOp[], width: number): string[] {
  const colW = Math.floor((width - 5) / 2);
  const clip = (t: string, w: number) => Array.from(String(t).replace(/\t/g, "  ").replace(/\r/g, "")).slice(0, Math.max(0, w)).join("");
  const padTo = (t: string, w: number) => t + " ".repeat(Math.max(0, w - Array.from(t).length));
  const bar = dim(" │ ");
  const rows: string[] = [];
  let dels: string[] = [], adds: string[] = [];
  const flush = () => {
    const n = Math.max(dels.length, adds.length);
    for (let i = 0; i < n; i++) {
      const l = i < dels.length ? red(padTo("- " + clip(dels[i], colW - 2), colW)) : " ".repeat(colW);
      const r = i < adds.length ? green(padTo("+ " + clip(adds[i], colW - 2), colW)) : " ".repeat(colW);
      rows.push("  " + l + bar + r);
    }
    dels = []; adds = [];
  };
  for (const op of ops) {
    const k = op[0], t = op[1];
    if (k === "~") { flush(); continue; }
    if (k === "-") { dels.push(t); continue; }
    if (k === "+") { adds.push(t); continue; }
    flush();
    if (k === " ") { const c = dim(padTo("  " + clip(t, colW - 2), colW)); rows.push("  " + c + bar + c); }
    else if (k === "@") rows.push(cyan("  " + clip(t, width - 4)));
    else if (k === "#") rows.push(bold(dim("  " + clip(t, width - 4))));
    else rows.push(dim("    " + (t ? clip(t, width - 6) : "⋯")));
  }
  flush();
  const MAX = 28;
  const out = rows.slice(0, MAX);
  if (rows.length > MAX) out.push(dim("    … +" + (rows.length - MAX) + " more rows"));
  return out;
}

// ---- EDITED: added startLine ----
export function ocDiffRenderFor(toolName: string, args: any, width: number, startLine = 1): string[] {
  const ops = ocDiffCached(toolName, args);
  if (!ops.length) return [];
  return ocDiffMode(width) === "split" ? ocDiffRenderSplit(ops, width) : ocDiffRenderUnified(ops, width, startLine);
}

// ---- diff stat ----
export function ocDiffStat(toolName: string, args: any): { files: Set<string>; add: number; del: number } | null {
  try {
    let a = args;
    if (typeof a === "string") { try { a = JSON.parse(a); } catch { return null; } }
    if (!a || typeof a !== "object") return null;
    const name = String(toolName || "").toLowerCase().replace(/^.*[.:\/]/, "");
    const files = new Set<string>();
    let add = 0, del = 0;
    const pathOf = (x: any) => ocDiffPick(x, ["path", "file_path", "filePath", "file", "filename"]) || "?";
    if (/^(edit|str_replace|replace|multiedit|multi_edit)$/.test(name)) {
      const OLD = ["oldText", "old_string", "oldString", "old_str", "oldStr", "old"];
      const NEW = ["newText", "new_string", "newString", "new_str", "newStr", "new"];
      for (const e of Array.isArray(a.edits) ? a.edits : [a]) {
        const o = ocDiffPick(e, OLD), n = ocDiffPick(e, NEW);
        if (o === null || n === null) continue;
        for (const op of ocDiffOps(o, n)) { if (op[0] === "+") add++; else if (op[0] === "-") del++; }
        files.add(pathOf(e) !== "?" ? pathOf(e) : pathOf(a));
      }
    } else if (/^(write|create|create_file|write_file)$/.test(name)) {
      const c = ocDiffPick(a, ["content", "text", "contents", "data"]);
      if (c === null) return null;
      add = c ? c.replace(/\n$/, "").split("\n").length : 0;
      files.add(pathOf(a));
    } else if (/^(apply_patch|patch)$/.test(name)) {
      const t = ocDiffPick(a, ["input", "patch", "diff", "content"]);
      if (t === null) return null;
      for (const l of t.split("\n")) {
        let m: RegExpExecArray | null;
        if ((m = /^\*\*\* (?:Add|Update|Delete) File: (.+)$/.exec(l))) files.add(m[1].trim());
        else if ((m = /^\+\+\+ (?:b\/)?(.+)$/.exec(l))) files.add(m[1].trim());
        else if (/^\*\*\* /.test(l) || /^--- /.test(l)) continue;
        else if (l.startsWith("+")) add++;
        else if (l.startsWith("-")) del++;
      }
    } else return null;
    return files.size || add || del ? { files, add, del } : null;
  } catch { return null; }
}

// ---- tool family + verbs ----
export function ocToolFamily(name: string): "read" | "write" | "exec" | "web" | "other" {
  const k = String(name || "").toLowerCase().replace(/^.*[.:\/]/, "");
  if (/^(bash|exec|process|shell|run)/.test(k)) return "exec";
  if (/^(write|edit|str_replace|apply_patch|multiedit|multi_edit|replace|create)/.test(k)) return "write";
  if (/^(web_|browser|fetch|http|api)/.test(k)) return "web";
  if (/^(read|ls|list|glob|grep|find|search|cat|memory_)/.test(k)) return "read";
  return "other";
}

const verbMap: Record<string, string[]> = {};
for (const k of Object.keys(CFG.toolVerbs)) for (const n of k.split("|")) verbMap[n] = CFG.toolVerbs[k];

export function ocToolVerb(toolName: string, seed: number, t0: number): string | null {
  if (!toolName) return null;
  const key = String(toolName).toLowerCase().replace(/^.*[.:\/]/, "");
  const list = verbMap[key] || verbMap._default;
  if (!list || !list.length) return null;
  return list[(seed + Math.floor((Date.now() - t0) / 4000)) % list.length];
}

// ---- cost ----
export function ocPriceFor(names: (string | null | undefined)[]): any | null {
  const list = ([] as (string | null | undefined)[]).concat(names).filter(Boolean).map(String);
  const prices: any = (CFG as any).prices || {};
  for (const k of Object.keys(prices)) {
    let re: RegExp | null = null;
    try { re = new RegExp(k, "i"); } catch {}
    if (list.some((n) => (re ? re.test(n) : false) || n.toLowerCase().includes(k.toLowerCase()))) return prices[k];
  }
  return null;
}
const ocPriceIn = (pr: any) => Number(pr.in ?? pr.input ?? pr.prompt ?? 0) || 0;
const ocPriceOut = (pr: any) => Number(pr.out ?? pr.output ?? pr.completion ?? 0) || 0;

export function ocCost(info: any, label?: string): { text: string; usd: number | null; source: string } {
  if (!info) return { text: "", usd: null, source: "" };
  const num = (k: string) => (typeof info[k] === "number" && isFinite(info[k]) ? info[k] : null);
  const keys = Object.keys(info);
  const names = [label, info.model, info.modelProvider && info.model ? info.modelProvider + "/" + info.model : null];
  let usd: number | null = null, costKey: string | null = null, why = "";
  for (const k of ["estimatedCostUsd", "costUsd", "totalCostUsd", "cost"].concat(keys.filter((k) => /cost|usd/i.test(k)))) {
    if (num(k) != null) { usd = num(k); costKey = k; break; }
  }
  let inKey: string | null = null, outKey: string | null = null;
  if (usd == null) {
    const price = ocPriceFor(names);
    inKey = (["inputTokens", "promptTokens"].concat(keys.filter((k) => /^(input|prompt).*tokens$/i.test(k))).find((k) => num(k) != null) || null);
    outKey = (["outputTokens", "completionTokens"].concat(keys.filter((k) => /^(output|completion).*tokens$/i.test(k))).find((k) => num(k) != null) || null);
    if (!price) why = "price";
    else if (!inKey || !outKey) why = "tokens";
    else usd = (num(inKey)! * ocPriceIn(price) + num(outKey)! * ocPriceOut(price)) / 1e6;
  }
  const source = costKey ? ("provider field: " + costKey) : (usd != null ? "estimated from configured per-million-token rates" : (why === "price" ? "unavailable: no configured model rate" : why === "tokens" ? "unavailable: input/output split missing" : "unavailable: provider did not report cost"));
  if (usd == null || !(usd > 0)) return { text: "", usd, source };
  const text = usd < 0.01 ? "<$0.01" : (costKey ? "$" : "~$") + (usd < 10 ? usd.toFixed(2) : usd.toFixed(1));
  return { text, usd, source };
}

export function ocUsageSnapshot(message: any): { input: number | null; output: number | null; cacheRead: number | null; cacheWrite: number | null; total: number | null; source: string } | null {
  const u = message && message.usage && typeof message.usage === "object" ? message.usage : null;
  if (!u) return null;
  const pick = (obj: any, keys: string[]) => {
    for (const k of keys) if (obj && typeof obj[k] === "number" && Number.isFinite(obj[k])) return obj[k];
    return null;
  };
  const details = u.prompt_tokens_details || u.input_tokens_details || u.inputTokenDetails || {};
  const input = pick(u, ["input_tokens", "inputTokens", "prompt_tokens", "promptTokens"]);
  const output = pick(u, ["output_tokens", "outputTokens", "completion_tokens", "completionTokens"]);
  const cacheRead = pick(u, ["cache_read_input_tokens", "cached_input_tokens", "cacheReadInputTokens"]) ?? pick(details, ["cached_tokens", "cachedTokens", "cache_read_tokens"]);
  const cacheWrite = pick(u, ["cache_creation_input_tokens", "cache_write_input_tokens", "cacheCreationInputTokens"]);
  const total = pick(u, ["total_tokens", "totalTokens"]) ?? (input != null && output != null ? input + output : null);
  if (input == null && output == null && cacheRead == null && cacheWrite == null && total == null) return null;
  return { input, output, cacheRead, cacheWrite, total, source: "provider message.usage" };
}

export { ocTokFmt, ocUsd };

