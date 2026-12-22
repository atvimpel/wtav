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
- A hunk's context and removed lines must match the file in order, at or
  after the previous hunk. Matching is exact first, then ignores trailing
  whitespace, then ignores all surrounding whitespace, so small indentation
  slips still apply — but untouched context lines keep the file's own
  indentation, never the patch's.
- If a hunk matches in more than one place, the patch is rejected with the
  candidate line numbers instead of silently editing the first one. Add
  context, or an @@ header naming the line above the change, to say which.
- An @@ header (other than a unified-diff range like ``-10,5 +10,5``) must
  be found in the file; the hunk is then matched below that line.
- Operations run in order against a virtual copy of the files, so a later
  hunk sees the result of an earlier one, and "Delete" followed by "Add" of
  the same path replaces a file in one patch.
- The file's dominant line ending (LF or CRLF) and the presence of a final
  newline are kept. ``\\ No newline at end of file`` removes the final
  newline.
"""
import difflib
import re

BEGIN = "*** Begin Patch"
END = "*** End Patch"
_UPDATE = "*** Update File: "
_ADD = "*** Add File: "
_DELETE = "*** Delete File: "
_MOVE = "*** Move to: "
_DIFF_RANGE = re.compile(r"^-\d+(?:,\d+)? \+\d+(?:,\d+)?\b")


class PatchError(Exception):
    """The patch cannot be applied. The message says what to fix."""


def _strip_fences(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[0].startswith("\ufeff"):
        lines[0] = lines[0].lstrip("\ufeff")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[0].lstrip().startswith("```"):
        lines.pop(0)
    if lines and lines[-1].strip() == "```":
        lines.pop()
    return lines


def _is_header(raw):
    return raw.startswith((_UPDATE, _ADD, _DELETE, _MOVE)) or raw.strip() == END \
        or raw.startswith("***")


def parse(text):
    """Turn patch text into a list of operations. Raises PatchError."""
    lines = _strip_fences(str(text or ""))
    begin_at = next((i for i, l in enumerate(lines) if l.strip() == BEGIN), None)
    if begin_at is not None:
        lines = lines[begin_at + 1:]
    ops, cur, hunk = [], None, None
    ended = False
    for n, raw in enumerate(lines, 1):
        if raw.strip() == END:
            ended = True
            rest = [l for l in lines[n:] if l.strip()]
            if rest:
                raise PatchError(
                    f"text after '*** End Patch' would be ignored: {rest[0][:60]!r}. "
                    "Put every file section before the End marker.")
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
            hunk = None
            ops.append({"op": "delete", "path": raw[len(_DELETE):].strip()})
        elif raw.startswith(_MOVE):
            raise PatchError(f"line {n}: '*** Move to' is not supported; use Delete File plus Add File")
        elif raw.startswith("***"):
            raise PatchError(f"line {n}: unknown header {raw[:50]!r}")
        elif cur is None:
            if raw.strip():
                raise PatchError(f"line {n}: text outside a file section: {raw[:60]!r}")
        elif raw.startswith("\\"):           # "\ No newline at end of file"
            cur["no_newline"] = True
        elif cur["op"] == "add":
            if raw.startswith("+"):
                cur["lines"].append(raw[1:])
            elif raw == "":
                # A bare blank line inside an Add section is a blank content
                # line, unless it is just spacing before the next section.
                nxt = next((l for l in lines[n:] if l.strip()), None)
                if nxt is not None and not _is_header(nxt):
                    cur["lines"].append("")
            elif raw.strip():
                raise PatchError(f"line {n}: lines in an Add File section must start with '+': {raw[:60]!r}")
        else:
            if raw.startswith("@@"):
                hunk = {"header": raw[2:].strip(), "lines": []}
                cur["hunks"].append(hunk)
                continue
            if raw == "":
                # Blank separator before the next @@/section is spacing, not
                # a context line; a blank between hunk lines is context.
                nxt = next((l for l in lines[n:] if l.strip()), None)
                if nxt is None or _is_header(nxt) or nxt.startswith("@@"):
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
    if begin_at is not None and not ended:
        raise PatchError("the patch starts with '*** Begin Patch' but has no '*** End Patch'; "
                         "it looks truncated. Send the whole patch again.")
    if not ops:
        raise PatchError("the patch has no file sections; start with '*** Update File: <path>', "
                         "'*** Add File: <path>' or '*** Delete File: <path>'")
    for op in ops:
        if not op.get("path"):
            raise PatchError("a file section has no path")
        if op["op"] == "update":
            op["hunks"] = [h for h in op["hunks"]
                           if any(t in "-+" for t, _ in h["lines"])]
            if not op["hunks"]:
                raise PatchError(f"'*** Update File: {op['path']}' has no changes "
                                 "(every hunk needs at least one '-' or '+' line)")
    return ops


def _split(text):
    if not text:
        return {"lines": [], "nl": False, "crlf": False}
    crlf = text.count("\r\n") > text.count("\n") - text.count("\r\n")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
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


def _find_all(lines, seq, start):
    """[(index, matcher_level)] for seq in lines at/after start, in order.

    Only positions whose first line could match (ignoring surrounding
    whitespace) are checked in full, so this stays fast on big files.
    """
    n = len(seq)
    if n == 0 or start > len(lines) - n:
        return []
    first = seq[0].strip()
    out = []
    for begin in range(max(0, start), len(lines) - n + 1):
        if lines[begin].strip() != first:
            continue
        for level, same in enumerate(_MATCHERS):
            if all(same(lines[begin + j], seq[j]) for j in range(n)):
                out.append((begin, level))
                break
    return out


def _mismatch_message(lines, old, rel, k):
    """Say where the hunk almost matched, so the next attempt can fix the exact spot.

    A plain "does not match" made the model guess again and fail again; showing the
    nearest real lines (with numbers) usually gets the retry right on the first try.
    """
    if not old:
        return f"{rel}: hunk {k} has no context or removed lines to match."
    target = old[0].strip()
    scored = []
    if target:
        word = target.split()[0] if target.split() else ""
        checked = 0
        for i, line in enumerate(lines):
            if word and word not in line:
                continue
            checked += 1
            if checked > 5000:
                break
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


def _header_index(lines, header, cursor):
    """Index of the @@ header line, or None if the header is not a file line.

    Raises PatchError when a real header cannot be found: guessing (the old
    behaviour appended at EOF) edits the wrong place silently.
    """
    header = (header or "").strip()
    if not header or _DIFF_RANGE.match(header):
        return None
    for pred in (lambda l: l.strip() == header,
                 lambda l: l.strip().startswith(header),
                 lambda l: header in l):
        for begin in (cursor, 0):
            for i in range(begin, len(lines)):
                if pred(lines[i]):
                    return i
    raise PatchError(f"the @@ header {header[:80]!r} was not found in the file. "
                     "Copy the line above the change exactly, or drop the header "
                     "and give enough context lines to locate the hunk.")


def _apply_hunks(state, op, rel):
    lines = state["lines"]
    cursor = 0
    for k, hunk in enumerate(op["hunks"], 1):
        old = [b for t, b in hunk["lines"] if t in " -"]
        new = [b for t, b in hunk["lines"] if t in " +"]
        # Blank context lines the model added around the hunk are spacing.
        while hunk["lines"] and hunk["lines"][0] == (" ", "") and len(old) > 1:
            hunk = {"header": hunk["header"], "lines": hunk["lines"][1:]}
            old = [b for t, b in hunk["lines"] if t in " -"]
            new = [b for t, b in hunk["lines"] if t in " +"]
        while hunk["lines"] and hunk["lines"][-1] == (" ", "") and len(old) > 1:
            hunk = {"header": hunk["header"], "lines": hunk["lines"][:-1]}
            old = [b for t, b in hunk["lines"] if t in " -"]
            new = [b for t, b in hunk["lines"] if t in " +"]
        try:
            head_at = _header_index(lines, hunk["header"], cursor)
        except PatchError as e:
            raise PatchError(f"{rel}: hunk {k}: {e}")
        if not old:
            if head_at is not None:
                at = head_at + 1
            elif cursor:
                at = cursor
            else:
                at = len(lines)
            lines[at:at] = new
            cursor = at + len(new)
            continue
        start = cursor
        if head_at is not None:
            # The header is the line above the change, unless the hunk also
            # repeats it as its first context line.
            start = head_at if old[0].strip() == hunk["header"].strip() else head_at + 1
            start = max(start, cursor)
        matches = _find_all(lines, old, start)
        if not matches:
            # A match before the previous hunk means the hunks are out of
            # order; say so instead of applying it backwards.
            earlier = _find_all(lines, old, 0)
            earlier = [m for m in earlier if m[0] < cursor]
            if earlier:
                raise PatchError(
                    f"{rel}: hunk {k} matches at line {earlier[0][0] + 1}, before the "
                    "previous hunk. Put the hunks in file order.")
            raise PatchError(_mismatch_message(lines, old, rel, k))
        pos, level = matches[0]
        same = [m for m in matches if m[1] == level]
        if len(same) > 1:
            where = ", ".join(str(m[0] + 1) for m in same[:5])
            raise PatchError(
                f"{rel}: hunk {k} matches in {len(same)} places (lines {where}). "
                "Add more context lines, or an @@ header naming the line above "
                "the change, so it is clear which one to edit.")
        # Splice, keeping the file's own text for untouched context lines:
        # a fuzzy (indentation-slip) match must not re-indent context.
        spliced, oi = [], 0
        for t, b in hunk["lines"]:
            if t == " ":
                spliced.append(lines[pos + oi])
                oi += 1
            elif t == "-":
                oi += 1
            else:
                spliced.append(b)
        lines[pos:pos + len(old)] = spliced
        cursor = pos + len(spliced)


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
    virtual = {}   # abs path -> state dict, or None for deleted
    existed = {}   # abs path -> True if it was on disk before the patch
    order = []

    def current(p):
        if p in virtual:
            return virtual[p]
        text = read(p)
        existed[p] = text is not None
        return None if text is None else _split(text)

    summary = {}

    def note(rel, kind, plus, minus):
        row = summary.setdefault(rel, {"path": rel, "kind": kind, "plus": 0, "minus": 0})
        row["kind"] = kind
        row["plus"] += plus
        row["minus"] += minus

    for op in ops:
        rel = op["path"]
        p = resolve(rel)
        if p not in virtual and p not in order:
            order.append(p)
        if op["op"] == "add":
            if current(p) is not None:
                raise PatchError(f"{rel}: the file already exists. Use '*** Update File' to change it, "
                                 f"or Delete File first to replace it.")
            state = {"lines": list(op["lines"]), "nl": not op.get("no_newline"), "crlf": False}
            virtual[p] = state
            note(rel, "added", len(op["lines"]), 0)
        elif op["op"] == "delete":
            state = current(p)
            if state is None:
                raise PatchError(f"{rel}: cannot delete, the file does not exist.")
            virtual[p] = None
            note(rel, "deleted", 0, len(state["lines"]))
        else:
            state = current(p)
            if state is None:
                raise PatchError(f"{rel}: cannot update, the file does not exist. Use Add File to create it.")
            before = list(state["lines"])
            state = {"lines": list(before), "nl": state["nl"], "crlf": state["crlf"]}
            _apply_hunks(state, op, rel)
            if state["lines"] == before and not op.get("no_newline"):
                raise PatchError(f"{rel}: the patch makes no change to this file "
                                 "(the new lines are identical to the old ones).")
            if not before and state["lines"]:
                state["nl"] = True
            if op.get("no_newline"):
                state["nl"] = False
            plus, minus = _hunk_counts(op)
            virtual[p] = state
            note(rel, "updated", plus, minus)

    changes = []
    for p in order:
        if p not in virtual:
            continue
        state = virtual[p]
        if state is None and not existed.get(p):
            continue    # added and deleted in one patch: nothing to do on disk
        changes.append((p, None if state is None else _join(state)))
    # A file added and then deleted in one patch nets out of the summary too.
    rows = []
    for rel, row in summary.items():
        p = resolve(rel)
        if virtual.get(p) is None and not existed.get(p):
            continue
        rows.append(row)
    return changes, rows


def preview(text):
    """Short description of a patch for the approval prompt. Never raises."""
    try:
        ops = parse(text)
    except Exception as e:
        return f"invalid patch: {e}"
    names = []
    for op in ops:
        if op["op"] == "update":
            plus, minus = _hunk_counts(op)
            names.append(f"change {op['path']} (+{plus} -{minus})")
        elif op["op"] == "add":
            names.append(f"create {op['path']} (+{len(op['lines'])})")
        else:
            names.append(f"delete {op['path']}")
    return "the patch will " + ", ".join(names)
