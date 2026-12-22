"""Apply multi-file patches — the harness's only way to edit an existing file.

Format (the model sends this as the ``patch`` argument):

    *** Begin Patch
    *** Update File: src/app.py
    @@ optional text copied from the line above the change
     unchanged context line          (leading space)
    -line to remove                  (leading -)
    +line to add                     (leading +)
    *** Add File: notes/new.md
    +first line
    *** Delete File: old/stale.txt
    *** End Patch

Rules that matter for correctness:
- Every patch is validated in memory first. If any hunk fails to match, or
  any file operation is impossible, nothing is written at all.
- A hunk's context and removed lines must match the file in order. Matching
  is exact first, then ignores trailing whitespace, then ignores all
  surrounding whitespace, so small indentation slips still apply.
- Operations run in order against a virtual copy of the files, so a later
  hunk sees the result of an earlier one, and "Delete" followed by "Add" of
  the same path replaces a file in one patch.
- Line endings (LF or CRLF) and the presence of a final newline are kept.
"""
import difflib
import os

BEGIN = "*** Begin Patch"
END = "*** End Patch"
_UPDATE = "*** Update File: "
_ADD = "*** Add File: "
_DELETE = "*** Delete File: "
_MOVE = "*** Move to: "


class PatchError(Exception):
    """The patch cannot be applied. The message says what to fix."""


def _strip_fences(text):
    lines = text.replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[0].lstrip().startswith("```"):
        lines.pop(0)
    if lines and lines[-1].strip() == "```":
        lines.pop()
    return lines


def parse(text):
    """Turn patch text into a list of operations. Raises PatchError."""
    lines = _strip_fences(str(text or ""))
    if BEGIN in lines:
        lines = lines[lines.index(BEGIN) + 1:]
    ops, cur, hunk = [], None, None
    for n, raw in enumerate(lines, 1):
        if raw.strip() == END:
            break
        if raw.startswith(_UPDATE):
            cur = {"op": "update", "path": raw[len(_UPDATE):].strip(), "hunks": []}
            ops.append(cur)
            hunk = None
        elif raw.startswith(_ADD):
            cur = {"op": "add", "path": raw[len(_ADD):].strip(), "lines": []}
            ops.append(cur)
            hunk = None
        elif raw.startswith(_DELETE):
            cur = None
            ops.append({"op": "delete", "path": raw[len(_DELETE):].strip()})
        elif raw.startswith(_MOVE):
            raise PatchError(f"line {n}: '*** Move to' is not supported; use Delete File plus Add File")
        elif raw.startswith("***"):
            raise PatchError(f"line {n}: unknown header {raw[:50]!r}")
        elif cur is None:
            if raw.strip():
                raise PatchError(f"line {n}: text outside a file section: {raw[:60]!r}")
        elif cur["op"] == "add":
            if raw.startswith("+"):
                cur["lines"].append(raw[1:])
            elif raw.strip():
                raise PatchError(f"line {n}: lines in an Add File section must start with '+': {raw[:60]!r}")
        else:
            if raw.startswith("@@"):
                hunk = {"header": raw[2:].strip(), "lines": []}
                cur["hunks"].append(hunk)
                continue
            if raw.startswith("\\"):           # "\ No newline at end of file"
                continue
            if hunk is None:
                hunk = {"header": "", "lines": []}
                cur["hunks"].append(hunk)
            if raw == "":
                hunk["lines"].append((" ", ""))
            elif raw[0] in " -+":
                hunk["lines"].append((raw[0], raw[1:]))
            else:
                raise PatchError(f"line {n} in {cur['path']}: hunk lines must start with a space, '-' or '+': "
                                 f"{raw[:60]!r}")
    if not ops:
        raise PatchError("the patch has no file sections; start with '*** Update File: <path>', "
                         "'*** Add File: <path>' or '*** Delete File: <path>'")
    for op in ops:
        if not op.get("path"):
            raise PatchError("a file section has no path")
        if op["op"] == "update" and not op["hunks"]:
            raise PatchError(f"'*** Update File: {op['path']}' has no changes")
    return ops


def _split(text):
    if not text:
        return {"lines": [], "nl": False, "crlf": False}
    crlf = "\r\n" in text
    text = text.replace("\r\n", "\n")
    nl = text.endswith("\n")
    lines = text.split("\n")
    if nl:
        lines.pop()
    return {"lines": lines, "nl": nl, "crlf": crlf}


def _join(state):
    body = "\n".join(state["lines"])
    if state["lines"] and state["nl"]:
        body += "\n"
    return body.replace("\n", "\r\n") if state["crlf"] else body


_MATCHERS = (
    lambda a, b: a == b,
    lambda a, b: a.rstrip() == b.rstrip(),
    lambda a, b: a.strip() == b.strip(),
)


def _find(lines, seq, start):
    """Index where seq occurs in lines, at or after start (then anywhere), or None."""
    n = len(seq)
    for same in _MATCHERS:
        for begin in list(range(start, len(lines) - n + 1)) + list(range(0, min(start, len(lines) - n + 1))):
            if all(same(lines[begin + j], seq[j]) for j in range(n)):
                return begin
    return None



def _mismatch_message(lines, old, rel, k):
    """Say where the hunk almost matched, so the next attempt can fix the exact spot.

    A plain "does not match" made the model guess again and fail again; showing the
    nearest real lines (with numbers) usually gets the retry right on the first try.
    """
    target = old[0].strip()
    scored = []
    if target:
        for i, line in enumerate(lines):
            ratio = difflib.SequenceMatcher(None, line.strip(), target).ratio()
            if ratio >= 0.6:
                scored.append((ratio, i))
    scored.sort(reverse=True)
    near = [i for _, i in scored[:2]]
    msg = f"{rel}: hunk {k} does not match the file. Its first old line is {old[0]!r}."
    if near:
        shown = "; ".join(f"line {i + 1}: {lines[i]!r}" for i in sorted(near))
        msg += f" Closest lines in the file: {shown}."
    else:
        msg += " No similar line exists, so the file may have changed or the context is wrong."
    return msg + " Read the file again and copy the context exactly from it."

def _apply_hunks(state, op, rel):
    lines = state["lines"]
    cursor = 0
    for k, hunk in enumerate(op["hunks"], 1):
        old = [b for t, b in hunk["lines"] if t in " -"]
        new = [b for t, b in hunk["lines"] if t in " +"]
        if not old:
            at = len(lines)
            if hunk["header"]:
                for i, line in enumerate(lines):
                    if line.strip() == hunk["header"].strip():
                        at = i + 1
                        break
            lines[at:at] = new
            cursor = at + len(new)
            continue
        pos = _find(lines, old, cursor)
        if pos is None:
            trimmed = list(hunk["lines"])
            while trimmed and trimmed[-1] == (" ", ""):
                trimmed.pop()
                old = [b for t, b in trimmed if t in " -"]
                new = [b for t, b in trimmed if t in " +"]
                if old:
                    pos = _find(lines, old, cursor)
                    if pos is not None:
                        break
        if pos is None:
            raise PatchError(_mismatch_message(lines, old, rel, k))
        lines[pos:pos + len(old)] = new
        cursor = pos + len(new)


def _count(old, new):
    """Lines added and removed between two line lists."""
    plus = minus = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            minus += i2 - i1
        if tag in ("replace", "insert"):
            plus += j2 - j1
    return plus, minus


def _hunk_counts(op):
    """Lines added and removed, as the hunks say. Costs O(patch), not O(file)."""
    plus = sum(1 for h in op["hunks"] for t, _ in h["lines"] if t == "+")
    minus = sum(1 for h in op["hunks"] for t, _ in h["lines"] if t == "-")
    return plus, minus


def plan(ops, resolve, read):
    """Validate every operation and compute the result, without writing anything.

    resolve(raw_path) -> absolute path
    read(abs_path)    -> file text, or None if the file does not exist

    Returns (changes, summary):
        changes  list of (abs_path, text_or_None) — None means delete
        summary  list of dicts describing each file for the report
    """
    virtual = {}

    def current(p):
        if p in virtual:
            return virtual[p]
        text = read(p)
        return None if text is None else _split(text)

    summary = []
    for op in ops:
        rel = op["path"]
        p = resolve(rel)
        if op["op"] == "add":
            if current(p) is not None:
                raise PatchError(f"{rel}: the file already exists. Use '*** Update File' to change it, "
                                 f"or Delete File first to replace it.")
            state = {"lines": list(op["lines"]), "nl": True, "crlf": False}
            virtual[p] = state
            summary.append({"path": rel, "kind": "added", "plus": len(op["lines"]), "minus": 0})
        elif op["op"] == "delete":
            if current(p) is None:
                raise PatchError(f"{rel}: cannot delete, the file does not exist.")
            virtual[p] = None
            summary.append({"path": rel, "kind": "deleted", "plus": 0, "minus": 0})
        else:
            state = current(p)
            if state is None:
                raise PatchError(f"{rel}: cannot update, the file does not exist. Use Add File to create it.")
            before = list(state["lines"])
            state = {"lines": list(before), "nl": state["nl"], "crlf": state["crlf"]}
            _apply_hunks(state, op, rel)
            plus, minus = _hunk_counts(op)
            virtual[p] = state
            summary.append({"path": rel, "kind": "updated", "plus": plus, "minus": minus})

    changes = []
    for p, state in virtual.items():
        changes.append((p, None if state is None else _join(state)))
    return changes, summary


def preview(text):
    """Short description of a patch for the approval prompt. Never raises."""
    try:
        ops = parse(text)
    except PatchError as e:
        return f"invalid patch: {e}"
    names = []
    for op in ops:
        verb = {"update": "change", "add": "create", "delete": "delete"}[op["op"]]
        names.append(f"{verb} {op['path']}")
    return "the patch will " + ", ".join(names)

