// tool argument and result summarizers for compact tool cards

// collapse any newlines or tabs so a value can never break the card's row in the terminal
const oneLine = (s: unknown): string =>
  String(s ?? "").replace(/[\r\n\t]+/g, " ").replace(/\s+/g, " ").trim();

// every summary goes through toolArgSummary, so no raw newline reaches the terminal
export function toolArgSummary(name: string, args: Record<string, unknown>): string {
  return oneLine(toolArgSummaryRaw(name, args));
}

function toolArgSummaryRaw(name: string, args: Record<string, unknown>): string {
  const n = name.toLowerCase().replace(/^.*[.:/]/, "");
  
  // list_dir had no branch of its own and fell through to the first-string fallback
  // read_file, read_library, list_dir
  if (n === "read_file" || n === "read_library" || n === "list_dir") {
    return String(args.path || args.id || "");
  }
  
  // grep, search_files
  if (n === "grep" || n === "search_files") {
    return JSON.stringify(String(args.pattern || ""));
  }
  
  // bash, run_shell
  if (n === "bash" || n === "run_shell") {
    const cmd = String(args.command || "");
    return cmd.length > 40 ? cmd.slice(0, 37) + "…" : cmd;
  }
  
  // edit, multi_edit, apply_patch
  if (n === "edit" || n === "multi_edit") {
    return String(args.file_path || "");
  }
  if (n === "apply_patch") {
    return "patch";
  }
  
  // write_file
  if (n === "write_file") {
    return String(args.path || "");
  }
  
  // web_search, fetch_page
  if (n === "web_search") {
    return JSON.stringify(String(args.query || ""));
  }
  if (n === "fetch_page") {
    return String(args.url || "");
  }
  
  // run_python
  if (n === "run_python") {
    return String(args.filename || "script");
  }
  
  // task
  if (n === "task") {
    return String(args.description || "");
  }
  
  // fallback: first string arg, or empty
  for (const v of Object.values(args)) {
    if (typeof v === "string" && v) return v.length > 40 ? v.slice(0, 37) + "…" : v;
  }
  return "";
}

export function toolResultSummary(name: string, args: Record<string, unknown>, out: string, state: "ok" | "failed" | "denied" | "running"): string {
  if (state === "running") return "";
  if (state === "denied") return "denied";
  if (!out.trim()) return "no output";
  
  const n = name.toLowerCase().replace(/^.*[.:/]/, "");
  
  // read_file
  if (n === "read_file") {
    // a final newline does not add a line of its own
    const lines = out.replace(/\n$/, "").split("\n").length;
    return `${lines} line${lines === 1 ? "" : "s"}`;
  }
  
  // grep
  if (n === "grep" || n === "search_files") {
    // the matches are the lines that carry one: counting the line breaks misses the last one
    const matches = out.split("\n").filter((l) => l.trim()).length;
    if (matches === 0) return "no matches";
    // try to count unique files
    const files = new Set<string>();
    for (const line of out.split("\n").slice(0, 100)) {
      const m = /^([^:]+):/.exec(line);
      if (m) files.add(m[1]);
    }
    return files.size > 0 ? `${matches} match${matches === 1 ? "" : "es"} in ${files.size} file${files.size === 1 ? "" : "s"}` : `${matches} match${matches === 1 ? "" : "es"}`;
  }
  
  // edit, apply_patch
  if (n === "edit" || n === "multi_edit" || n === "apply_patch") {
    const add = (out.match(/^\+/gm) || []).length;
    const del = (out.match(/^-/gm) || []).length;
    if (add === 0 && del === 0) return "applied";
    return `+${add} −${del}`;
  }
  
  // bash
  if (n === "bash" || n === "run_shell") {
    const exit = /Exit code: (\d+)/.exec(out);
    // no exit code in the output means the command did not report a clean run
    if (!exit) {
      const lines = out.split("\n").filter(l => l.trim() && !/^(Duration|Stdout|Stderr):/.test(l)).slice(0, 2);
      return lines.length ? `✗ ${lines[0].slice(0, 40)}` : "✗ failed";
    }
    const code = Number(exit[1]);
    if (code !== 0) {
      // the first error line says what went wrong
      const lines = out.split("\n").filter(l => l.trim() && !/^(Exit code|Duration|Stdout|Stderr):/.test(l)).slice(0, 2);
      return lines.length ? `✗ exit ${code} · ${lines[0].slice(0, 32)}` : `✗ exit ${code}`;
    }
    // try to find test result
    const test = /(\d+) passed/.exec(out);
    if (test) {
      const dur = /Duration: ([\d.]+)s/.exec(out);
      return `✓ ${test[1]} passed${dur ? ` · ${dur[1]}s` : ""}`;
    }
    return `✓ exit 0`;
  }
  
  // run_python
  if (n === "run_python") {
    const exit = /Exit code: (\d+)/.exec(out);
    const code = exit ? Number(exit[1]) : 0;
    if (code !== 0) return `✗ exit ${code}`;
    return "✓ completed";
  }
  
  // fallback: first line or length
  const first = out.split("\n")[0].trim();
  if (first.length < 60) return first;
  const lines = out.split("\n").length;
  return lines === 1 ? `${out.length} bytes` : `${lines} lines`;
}
