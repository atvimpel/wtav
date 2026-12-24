import { statSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { extname, resolve } from "node:path";
import { homedir } from "node:os";

const IMAGE_MIME: Record<string, string> = {
  ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
  ".gif": "image/gif", ".webp": "image/webp",
};
export const MAX_IMAGE_BYTES = 8 * 1024 * 1024;

export function imageMime(path: string): string | null {
  return IMAGE_MIME[extname(path).toLowerCase()] ?? null;
}

// one typed or pasted token -> an absolute path: strips quotes, file://, shell backslashes and ~
export function tokenToPath(tok: string): string {
  let s = tok;
  if (/^(['"]).*\1$/.test(s)) s = s.slice(1, -1);
  if (s.startsWith("file://")) {
    try { s = decodeURIComponent(s.slice(7)); } catch { s = s.slice(7); }
  }
  s = s.replace(/\\(.)/g, "$1");
  if (s.startsWith("~/")) s = homedir() + s.slice(1);
  return resolve(s);
}

// finds picture paths in text, takes them out, and returns the text that is left
export function findImagePaths(text: string): { text: string; paths: string[] } {
  // a dropped path with spaces in it arrives unquoted as one blob
  const whole = tokenToPath(text.trim());
  if (text.trim() && imageMime(whole)) {
    try { if (statSync(whole).isFile()) return { text: "", paths: [whole] }; } catch {}
  }
  const paths: string[] = [];
  const cut = text.replace(/'[^']+'|"[^"]+"|file:\/\/\S+|(?:\\ |\S)+/g, (tok) => {
    const p = tokenToPath(tok);
    if (!imageMime(p)) return tok;
    try { if (!statSync(p).isFile()) return tok; } catch { return tok; }
    paths.push(p);
    return "";
  });
  if (!paths.length) return { text, paths };
  return { text: cut.replace(/[ \t]{2,}/g, " ").trim(), paths };
}

// ---- the clipboard: pasted pictures come with no path at all, so read them from the system ----
const CLIP_IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];

function clipRun(cmd: string, args: string[]): Buffer | null {
  try {
    const out = execFileSync(cmd, args, {
      timeout: 1500, maxBuffer: 32 * 1024 * 1024, stdio: ["ignore", "pipe", "ignore"],
    });
    return Buffer.isBuffer(out) ? out : Buffer.from(out);
  } catch {
    return null;
  }
}

function clipName(mime: string): string {
  return "pasted." + mime.split("/")[1].replace("jpeg", "jpg");
}

// the picture on the clipboard, wayland first then X11. null when there is none
export function clipboardImage(): { name: string; mime: string; bytes: Buffer } | null {
  const listed = clipRun("wl-paste", ["--list-types"]);
  if (listed) {
    for (const t of listed.toString("utf8").split(/\s+/)) {
      if (!CLIP_IMAGE_TYPES.includes(t)) continue;
      const bytes = clipRun("wl-paste", ["--type", t]);
      if (bytes && bytes.length > 32) return { name: clipName(t), mime: t, bytes };
    }
  }
  for (const t of CLIP_IMAGE_TYPES) {
    const bytes = clipRun("xclip", ["-selection", "clipboard", "-t", t, "-o"]);
    if (bytes && bytes.length > 32) return { name: clipName(t), mime: t, bytes };
  }
  return null;
}

// plain text on the clipboard, for ctrl+v when it holds no picture
export function clipboardText(): string {
  const tries: [string, string[]][] = [["wl-paste", ["--no-newline"]], ["xclip", ["-selection", "clipboard", "-o"]]];
  for (const [cmd, args] of tries) {
    const b = clipRun(cmd, args);
    if (b && b.length) return b.toString("utf8");
  }
  return "";
}
