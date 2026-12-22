import { statSync } from "node:fs";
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
