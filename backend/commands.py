"""Custom slash commands.

Every markdown file in <data>/commands/ becomes a slash command. The optional
front matter carries a description; $ARGUMENTS in the body is replaced by what
the user typed after the command name.

    ~/.vimpel/commands/review.md
    ---
    description: review the current diff
    ---
    look at the diff and list the problems, worst first. $ARGUMENTS
"""
import os
import re

from backend import config as C

CMD_DIR = os.path.join(C.DATA, "commands")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
EXT = (".md", ".txt", ".prompt")


def _parse(path, name):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    desc = ""
    body = text
    if body.startswith("---"):
        end = body.find("\n---", 3)
        if end > 0:
            head, body = body[3:end], body[end + 4:]
            for ln in head.splitlines():
                if ln.strip().lower().startswith("description:"):
                    desc = ln.split(":", 1)[1].strip()
    body = body.strip("\n")
    if not body.strip():
        return None
    if not desc:
        first = next((ln.strip(" #>") for ln in body.splitlines() if ln.strip()), "")
        desc = first[:80]
    return {"name": name, "description": desc, "body": body}


def list_commands():
    out = []
    try:
        names = sorted(os.listdir(CMD_DIR))
    except OSError:
        return out
    for n in names:
        stem, ext = os.path.splitext(n)
        if ext.lower() not in EXT:
            continue
        name = stem.lower()
        if not NAME_RE.match(name):
            continue
        c = _parse(os.path.join(CMD_DIR, n), name)
        if c:
            out.append(c)
    return out


def get(name):
    n = str(name or "").lower().lstrip("/")
    return next((c for c in list_commands() if c["name"] == n), None)


def expand(cmd, arg=""):
    body = cmd["body"]
    a = arg.strip()
    if "$ARGUMENTS" in body:
        body = body.replace("$ARGUMENTS", a)
    elif a:
        body = body + "\n\n" + a
    return body
