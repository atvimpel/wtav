"""Live status for one reply: what the assistant is doing right now.

One Status lives for the length of a reply. Each change, plus a heartbeat
every TICK seconds, goes to the client as {"t": "status", ...}. The client
shows the model's own one-line plan (set with set_status), the tool that is
running, elapsed time and how long it has been since anything happened, so a
long silent think reads as "still going, 2m 14s" instead of a hang.

Status does not write to the socket itself. It calls the ``emit`` it was
given, which must serialise writes (server.agent wraps the socket in a lock,
because the heartbeat thread writes too).
"""
import json, re, threading, time
from urllib.parse import urlparse

TICK = 2

# --- secret redaction -------------------------------------------------------
# Status text is shown in the UI (and tool summaries are persisted as call
# titles), so anything derived from model-supplied arguments passes through
# _clip(), which redacts credential-shaped text before clipping. This is a
# safety net, not a guarantee: a bare password with no label or known prefix
# cannot be recognised, which is why labels below avoid echoing free-form
# content (patch/code/prompt/text args) at all.
_SECRET_KEY = (r"(?:[A-Za-z0-9]+[_-])*(?:api[_-]?key|access[_-]?token|auth[_-]?token|"
               r"refresh[_-]?token|id[_-]?token|client[_-]?secret|private[_-]?key|"
               r"secret[_-]?key|access[_-]?key|session[_-]?id|password|passwd|pwd|"
               r"secret|token|credential|credentials|signature|cookie|auth|session|"
               r"otp|sig|sas|key)(?:[_-][A-Za-z0-9]+)*")
_REDACTIONS = [
    # PEM blocks: header plus the base64 body that follows it.
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.I),
     "[redacted]"),
    # Authorization / X-Api-Key style headers and Bearer/Basic credentials.
    (re.compile(r"(?i)\b(authorization|x-api-key|api-key)\s*[:=]\s*(?:bearer|basic|token)?\s*[^\s'\"]+"),
     r"\1: [redacted]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [redacted]"),
    # URL userinfo: scheme://user:pass@host (also protocol-relative //).
    (re.compile(r"((?:[A-Za-z][A-Za-z0-9+.-]*:)?//)[^/@\s'\"]+@"), r"\1[redacted]@"),
    # CLI flags that take a secret as the next word: --token value, --password=value.
    (re.compile(r"(?i)(--?(?:api[-_]?key|access[-_]?token|auth[-_]?token|token|password|passwd|"
                r"secret|client[-_]?secret|user|credential)s?)(?:=|\s+)(?:\"[^\"]*\"|'[^']*'|[^\s]+)"),
     r"\1 [redacted]"),
    # curl -u user:pass, sshpass -p value.
    (re.compile(r"(?<![\w-])(-u\s+)[^\s:]+:[^\s]+"), r"\1[redacted]"),
    (re.compile(r"(?i)\b(sshpass\s+-p\s*)[^\s]+"), r"\1[redacted]"),
    # Labelled assignments, incl. JSON ("api_key": "v"), env vars
    # (OPENAI_API_KEY=v) and URL query/fragment params (?token=v&x=1).
    (re.compile(r"(?i)(?<![A-Za-z0-9_-])((?:\"|')?" + _SECRET_KEY + r"(?:\"|')?\s*[:=]\s*)"
                r"(?:\"[^\"]*\"|'[^']*'|[^\s,;&\]}]+)"),
     r"\1[redacted]"),
    # Well-known token shapes, wherever they appear.
    (re.compile(r"\b(?:sk-ant-|sk-proj-|sk-|rk_live_|pk_live_|whsec_|gh[pousr]_|github_pat_|"
                r"glpat-|xox[baprs]-|AIza|ya29\.|GOCSPX-|npm_|pypi-|hf_|xai-|gsk_|tvly-)"
                r"[A-Za-z0-9._~+/=-]{6,}"),
     "[redacted]"),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "[redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b"), "[redacted]"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
     "[redacted]"),
    # Slack-style webhook URLs carry the secret in the path.
    (re.compile(r"(?i)(hooks\.slack\.com/services/)[^\s'\"]+"), r"\1[redacted]"),
    # Any remaining long opaque token (letters+digits, 32+ chars).
    (re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])"
                r"[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])"),
     "[redacted]"),
]
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _safe_text(v, limit=8192):
    """Bounded plain text for a scalar argument; '' for anything else.

    Non-scalars (dict/list/bytes/objects) render as '' rather than via repr(),
    which would dump their contents -- secrets included -- into the status
    line. Work is capped: only the first `limit` chars from the first
    non-space are ever examined, however large the argument is."""
    try:
        if isinstance(v, str):
            m = re.search(r"\S", v)
            if not m:
                return ""
            return v[m.start():m.start() + limit]
        if isinstance(v, bool) or isinstance(v, (int, float)):
            return str(v)
    except Exception:
        return ""
    return ""


def _redact(s):
    for pat, repl in _REDACTIONS:
        s = pat.sub(repl, s)
    return s


def _clip(v, n=60):
    """One-line, length-capped, secret-redacted text. Never raises."""
    try:
        n = max(1, min(int(n), 500))
    except Exception:
        n = 60
    s = _CTRL.sub("", " ".join(_safe_text(v).split()))
    if not s:
        return ""
    s = _redact(s)
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _host(url):
    """Display host for a URL: hostname (+port) only, never userinfo, path,
    query or fragment, where credentials and signed-URL tokens live."""
    s = _safe_text(url, 2048).strip()
    if not s:
        return "a web page"
    if s.startswith(("/", "./", "../", "~/")) or re.match(r"^[A-Za-z]:[\\/]", s):
        return "a local file"
    try:
        if "://" in s or s.startswith("//"):
            p = urlparse(s)
        elif re.match(r"^[A-Za-z0-9.-]+(?::\d+)?(?:[/?#]|$)", s) and \
                ("." in s.split("/")[0].split(":")[0] or s.lower().startswith("localhost")):
            p = urlparse("//" + s)
        else:
            return "a web page"
        host = p.hostname
        if not host:
            return "a web page"
        try:
            port = p.port
        except ValueError:
            port = None
    except Exception:
        return "a web page"
    host = host.rstrip(".").lower()
    if ":" in host:  # IPv6 literal
        if not re.fullmatch(r"[0-9a-f:.]+", host):
            return "a web page"
        host = "[" + host + "]"
    elif not host or not all(c.isalnum() or c in "-._" for c in host):
        return "a web page"
    if port:
        host = "%s:%d" % (host, port)
    return _clip(host) or "a web page"


def _command_count(v):
    """How many shell commands a run_python 'commands' arg holds (string of
    lines, JSON array string, or list). Counts only; never echoes them."""
    try:
        if isinstance(v, (list, tuple)):
            return sum(1 for x in list(v)[:1000] if _safe_text(x, 200).strip())
        s = _safe_text(v, 65536).strip()
        if not s:
            return 0
        if s.startswith("["):
            try:
                parsed = json.loads(s)
            except Exception:
                parsed = None
            if isinstance(parsed, list):
                return sum(1 for x in parsed[:1000] if _safe_text(x, 200).strip())
        return sum(1 for line in s.splitlines() if line.strip())
    except Exception:
        return 0


def _shell_summary(a):
    # bash/run_shell carry a model-written description/label for the UI;
    # prefer it over echoing the raw command (the main secret-leak surface).
    desc = _clip(a.get("description") or a.get("label"))
    if desc:
        return desc
    cmd = _clip(a.get("command") or a.get("cmd"))
    return "running `%s`" % cmd if cmd else "running a command"


def _run_python_summary(a):
    n = _command_count(a.get("commands"))
    if not n:
        return "running a python script"
    return "running a python script and %d command%s" % (n, "" if n == 1 else "s")


# One table for everything the UI says about a tool call: the short verb that
# names the card, and the summary sentence used for the live status line.
# Entries are (verb, summary-fn). A tool missing here still gets a label from
# its name and first argument, so no call ever falls back to raw text.
TOOL_LABELS = {
    "web_search":       ("Search the web", lambda a: f'searching the web for "{_clip(a.get("query"))}"'),
    "fetch_page":       ("Open", lambda a: f"reading {_host(a.get('url'))}"),
    "render_page":      ("Open", lambda a: f"reading {_host(a.get('url'))}" if _clip(a.get('url')) else "rendering a page"),
    "read_file":        ("Read", lambda a: f"reading {_clip(a.get('path'))}"),
    "list_dir":         ("List", lambda a: f"listing {_clip(a.get('path') or '.')}"),
    "glob":             ("Find files", lambda a: f"finding files matching {_clip(a.get('pattern'))}"),
    "grep":             ("Search code", lambda a: f'searching code for "{_clip(a.get("pattern"))}"'),
    "search_files":     ("Search files", lambda a: f'searching files for "{_clip(a.get("pattern"))}"'),
    "edit":             ("Edit", lambda a: f"editing {_clip(a.get('path') or a.get('file_path'))}"),
    "multi_edit":       ("Edit", lambda a: f"editing {_clip(a.get('path') or a.get('file_path'))}"),
    "apply_patch":      ("Patch", lambda a: "applying a patch"),
    "write_file":       ("Write", lambda a: f"writing {_clip(a.get('path'))}"),
    "run_shell":        ("Run", _shell_summary),
    "bash":             ("Run", _shell_summary),
    "bash_output":      ("Check job", lambda a: "checking a background job"),
    "run_python":       ("Run script", _run_python_summary),
    "knowledge_search": ("Search knowledge", lambda a: f'checking the knowledge base for "{_clip(a.get("query"))}"'),
    "search_memory":    ("Search memory", lambda a: "checking saved memories"),
    "remember":         ("Remember", lambda a: "saving a memory"),
    "update_memory":    ("Update memory", lambda a: "updating a memory"),
    "forget":           ("Forget", lambda a: "forgetting a memory"),
    "save_to_library":  ("Save", lambda a: f"saving {_clip(a.get('name') or a.get('path'))} to the library"),
    "list_library":     ("List library", lambda a: "checking the library"),
    "read_library":     ("Read library", lambda a: f"reading {_clip(a.get('name') or a.get('id'))} from the library"),
    "update_plan":      ("Update plan", lambda a: "updating the plan"),
    "todo_write":       ("Update todos", lambda a: "updating the todo list"),
    # description only: the prompt is free-form context and may quote file
    # contents or secrets, so it is never echoed.
    "task":             ("Explore", lambda a: f"exploring {_clip(a.get('description'))}" if _clip(a.get('description')) else "exploring"),
    "load_skill":       ("Load skill", lambda a: f"loading the {_clip(a.get('skill') or a.get('name'))} skill"),
    "current_time":     ("Time", lambda a: "checking the time"),
    "nb_run":           ("Run cell", lambda a: "running a notebook cell"),
    "nb_write":         ("Write cell", lambda a: "writing a notebook cell"),
    "nb_list":          ("Read notebook", lambda a: "reading the notebook"),
    "nb_delete":        ("Delete cell", lambda a: "deleting a notebook cell"),
    "rename_chat":      ("Rename chat", lambda a: f'renaming the chat to "{_clip(a.get("title"))}"'),
    # Generic labels for tools whose args are content (typed text, questions,
    # memory facts, window titles): summarising them would echo that content.
    "ask_user":         ("Ask", lambda a: "asking you a question"),
    "set_status":       ("Status", lambda a: "updating the status"),
    "memory_list":      ("List memory", lambda a: "checking saved memories"),
    "memory_read":      ("Read memory", lambda a: f"reading the {_clip(a.get('area'))} memory" if _clip(a.get('area')) else "reading a memory"),
    "memory_write":     ("Write memory", lambda a: "saving to memory"),
    "desktop_state":    ("Check desktop", lambda a: "checking the desktop"),
    "desktop_focus":    ("Focus", lambda a: "focusing a window"),
    "desktop_open":     ("Open app", lambda a: "opening an app"),
    "desktop_place_chat": ("Move chat", lambda a: "placing the chat window"),
    "desktop_screenshot": ("Screenshot", lambda a: "taking a screenshot"),
    "desktop_click":    ("Click", lambda a: "clicking"),
    "desktop_type":     ("Type", lambda a: "typing text"),
    "desktop_key":      ("Key", lambda a: "pressing a key"),
    "desktop_move_cursor": ("Move cursor", lambda a: "moving the cursor"),
    "desktop_scroll":   ("Scroll", lambda a: "scrolling"),
}

# Fallback argument keys for unknown tools: identifiers and short labels
# only, never content-bearing keys (patch/code/prompt/text/old_string).
_ARG_KEYS = ("description", "label", "path", "file_path", "filename", "file",
             "query", "pattern", "name", "skill", "title")


def _plain_args(args):
    """A plain dict of scalar values, safe against dict subclasses whose
    .get raises and against non-scalar values being repr-dumped."""
    out = {}
    if isinstance(args, dict):
        try:
            items = list(args.items())[:64]
        except Exception:
            return out
        for k, v in items:
            if isinstance(k, str) and (isinstance(v, (str, int, float, bool)) or v is None
                                       or isinstance(v, (list, tuple))):
                out[k] = v
    return out


def tool_label(name, args):
    """{"verb": short card name, "summary": sentence for the status line} for one call.
    The only place tool-call wording is decided; the UI renders what this returns.
    Never raises, whatever the model sent."""
    a = _plain_args(args)
    key = name if isinstance(name, str) and len(name) <= 128 else ""
    entry = TOOL_LABELS.get(key)
    if entry:
        verb, fn = entry
        try:
            summary = fn(a)
        except Exception:
            summary = None
        if summary:
            return {"verb": verb, "summary": _clip(summary, 160) or verb.lower()}
    verb = _clip(str(name or "tool").replace("_", " "), 40).capitalize() or "Tool"
    val = ""
    for k in _ARG_KEYS:
        if a.get(k):
            val = _clip(a[k], 60)
            if val:
                break
    if not val and a.get("url"):
        val = _host(a.get("url"))
    return {"verb": verb, "summary": f"{verb.lower()}: {val}" if val else verb.lower()}


def describe_tool(name, args):
    return tool_label(name, args)["summary"]


SET_STATUS_TOOL = {
    "name": "set_status",
    "description": ("Optional. The harness already labels every tool call, so use this only when a call's purpose "
                    "is not obvious from its name and arguments: one short plain sentence (under 15 words) saying what "
                    "that call checks or changes. Never needed before each call, and never repeated after the result."),
    "parameters": {
        "type": "object",
        "properties": {"text": {"type": "string",
                                "description": "one plain line, under 12 words"}},
        "required": ["text"],
    },
}


class Status:
    """Cosmetic live status. Nothing here may ever raise into the turn:
    a broken emit, a double start, or malformed text must not lose a reply."""

    def __init__(self, emit):
        self._emit = emit if callable(emit) else (lambda ev: None)
        self._lock = threading.RLock()
        self._t0 = self._last = time.monotonic()
        self._done = False
        self._started = False
        self._stop = threading.Event()
        self.phase, self.detail = "starting", "getting started"
        self.plan = ""
        self._think = "thinking"
        self._current = ""
        self.steps = []
        self._ticker = threading.Thread(target=self._tick, daemon=True)

    def start(self):
        with self._lock:
            if self._started or self._done:
                return self
            self._started = True
            try:
                self._ticker.start()
            except RuntimeError:
                pass
            self._send_locked()
        return self

    def set(self, phase, detail=""):
        phase = _clip(phase, 40) or "working"
        detail = _clip(detail, 160)
        with self._lock:
            if self._done:
                return
            self._last = time.monotonic()
            if (phase, detail) == (self.phase, self.detail):
                return
            self.phase, self.detail = phase, detail
            self._send_locked()

    def think(self):
        self.set("thinking", self._think)

    def set_plan(self, text):
        plan = _clip(text, 100)
        with self._lock:
            if self._done or plan == self.plan:
                return
            self.plan = plan
            self._last = time.monotonic()
            self._send_locked()

    def tool_start(self, name, args):
        current = describe_tool(name, args)
        with self._lock:
            if self._done:
                return
            self._current = current
            self._last = time.monotonic()
            self.phase, self.detail = "working", current
            self._send_locked()

    def tool_end(self, ok=True):
        with self._lock:
            if self._done:
                return
            if self._current:
                self.steps = (self.steps + [{"text": self._current, "ok": bool(ok)}])[-6:]
                self._current = ""
            self._think = "thinking about the next step"
            self._last = time.monotonic()
            self.phase, self.detail = "thinking", self._think
            self._send_locked()

    def finish(self):
        self._stop.set()
        self._send(final=True)

    def _snapshot(self, final=False):
        now = time.monotonic()
        return {
            "t": "status",
            "phase": "done" if final else self.phase,
            "detail": self.detail,
            "plan": self.plan,
            "elapsed": max(0, int(now - self._t0)),
            "quiet_for": max(0, int(now - self._last)),
            "steps": [dict(x) for x in self.steps],
        }

    def _send_locked(self, final=False):
        if self._done:
            return
        if final:
            self._done = True
        try:
            self._emit(self._snapshot(final))
        except Exception:
            # Any emit failure (disconnect, serialisation, a bug in the
            # caller's emit) ends status updates; it must never propagate,
            # because finish() runs in a finally before the turn is saved.
            self._done = True
            self._stop.set()

    def _send(self, final=False):
        with self._lock:
            self._send_locked(final)

    def _tick(self):
        while not self._stop.wait(TICK):
            self._send()
