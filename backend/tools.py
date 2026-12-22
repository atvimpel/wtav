"""The tools the model can call.

Every tool is described once in ``TOOLS`` and implemented by a handler
registered with ``@register_handler``.  Handlers receive ``(args, d)``
where ``d`` is the runtime context of the running chat:

    d["sid"]      session id — the chat's workspace
    d["sess"]     the chat record (mutable: notebook cells, sources …)
    d["emit"]     optional callable to push an event to the UI
    d["cfg"]      the resolved configuration
    d["timeout"]  shell timeout in seconds
"""
import base64, datetime, json, os, queue, re, shlex, shutil, signal, subprocess, sys, threading, time, urllib.request, urllib.error, uuid
from urllib.parse import urlparse

from backend import config as C
from backend import providers as P
from backend import pyexec
from backend import render as RN
from backend import patcher as PA
from backend import search as S
from backend import workspace as W

S_ = {"type": "string"}

TIER_CTX_SMALL_MAX = 131072
TIER_CTX_MEDIUM_MAX = 262144
CORE_SET = {
    "current_time", "read_file", "list_dir", "glob", "grep", "edit", "multi_edit",
    "bash", "todo_write", "task", "load_skill", "web_search", "fetch_page",
    "write_file", "apply_patch", "run_python", "update_plan",
    "ask_user", "remember", "search_memory",
}
SHORT_DESCS = {
    "read_file": "Read a file with line numbers. Args: path, offset, limit. Example: read_file path=app.py offset=1 limit=100",
    "list_dir": "List a directory. Args: path.",
    "glob": "Find files by pattern. Args: pattern e.g. **/*.py, path. Use to find files, never guess paths.",
    "grep": "Search file contents. Args: pattern, path, include e.g. *.py. Returns file:line:content.",
    "edit": "Edit ONE file by exact text. Args: file_path, old_string (exact, copy from read), new_string. Read first.",
    "multi_edit": "Several edits to ONE file, atomic. Args: file_path, edits = JSON array string of {old_string, new_string}. If any fails, nothing writes.",
    "bash": "Run shell. Args: command, description (3-10 words), timeout. Returns exit code + output. Use for tests/builds/git.",
    "todo_write": "Task list. Args: todos = JSON array string of {content, status: pending/in_progress/completed}. One in_progress at a time.",
    "task": "Subagent for exploration. Args: description, prompt, subagent_type Explore/Plan/General. Read-only, returns summary with file:line.",
    "load_skill": "Load a skill. Args: skill = name from SKILLS list.",
    "web_search": "Search the web. Args: query. Cite as [1], [2].",
    "fetch_page": "Read a web page. Args: url.",
    "write_file": "Create a NEW file. Args: path, content. Refuses if exists - use edit for existing files.",
    "apply_patch": "Edit several files at once, atomic. Args: patch in Codex format.",
    "run_python": "Run python in workspace. Args: code (full source), filename, commands. One call can check many files. Returns report.",
    "update_plan": "Publish plan steps. Args: steps (one per line), current, note, status. Use todo_write instead for code tasks.",
    "ask_user": "Multiple-choice questionnaire. Args: questions = JSON array of {question, options}. End turn after calling.",
    "remember": "Save durable fact. Args: fact, category.",
    "search_memory": "Search saved memories. Args: query.",
    "current_time": "Get current date/time. Args: none.",
}

def tier_for_ctx(ctx, explicit=None):
    if explicit:
        e = str(explicit).strip().lower()
        if e in ("small", "110b", "110", "s"):
            return "small"
        if e in ("large", "1t", "l"):
            return "large"
        if e in ("medium", "mid", "m"):
            return "medium"
    try:
        n = int(ctx or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return "small"
    if n <= TIER_CTX_SMALL_MAX:
        return "small"
    if n <= TIER_CTX_MEDIUM_MAX:
        return "medium"
    return "large"

def tier_for_model(model, explicit=None, ctx=None, cfg=None):
    if explicit:
        e = str(explicit).strip().lower()
        if e in ("small", "110b", "110", "s", "medium", "mid", "m", "large", "1t", "l"):
            return tier_for_ctx(0, explicit=explicit)
    if ctx is not None:
        try:
            if int(ctx or 0) > 0:
                return tier_for_ctx(ctx, explicit=None)
        except (TypeError, ValueError):
            pass
    try:
        cfgd = cfg if isinstance(cfg, dict) else P.cfg()
        models = cfgd.get("models") or []
        key = str(model or "").strip()
        if key:
            short = key[6:] if key.startswith("alias:") else key
            for m in models:
                if not isinstance(m, dict):
                    continue
                if short in (str(m.get("id") or ""), str(m.get("alias") or ""), str(m.get("model") or "")):
                    c2 = m.get("ctx") or 0
                    try:
                        if int(c2 or 0) > 0:
                            return tier_for_ctx(c2)
                    except (TypeError, ValueError):
                        pass
            if "::" in short:
                short = short.split("::", 1)[1]
            if "/" in short:
                short = short.split("/", 1)[1]
            for m in models:
                if isinstance(m, dict) and str(m.get("model") or "") == short:
                    c2 = m.get("ctx") or 0
                    try:
                        if int(c2 or 0) > 0:
                            return tier_for_ctx(c2)
                    except (TypeError, ValueError):
                        pass
    except Exception:
        pass
    return "small"

def _coerce_scalar(value, want):
    """Turn '3' into 3 when the schema says integer, 'true' into True for boolean, etc.
    Returns (value, ok). Values that can't be converted are left alone so the
    validator can name the exact problem."""
    if want == "integer" and isinstance(value, str):
        try:
            return int(value.strip()), True
        except ValueError:
            try:
                f = float(value.strip())
                return (int(f), True) if f.is_integer() else (value, False)
            except ValueError:
                return value, False
    if want == "number" and isinstance(value, str):
        try:
            return float(value.strip()), True
        except ValueError:
            return value, False
    if want == "boolean" and isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes"): return True, True
        if low in ("false", "0", "no"): return False, True
        return value, False
    if want == "array" and isinstance(value, str) and value.strip().startswith("["):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list): return parsed, True
        except ValueError:
            pass
    return value, True


def coerce_args(name, args, tool=None):
    """Repair the argument types models get wrong most often, before the call runs.

    With the tool's schema, every string that should be an integer, number, boolean
    or array is converted. Without it, the older named-key fixes still apply.
    """
    if not isinstance(args, dict):
        return {}, "error: args must be a JSON object."
    out = dict(args)
    props = ((tool or {}).get("parameters") or {}).get("properties") or {}
    for key, spec in props.items():
        if key in out and out[key] is not None:
            out[key], _ = _coerce_scalar(out[key], (spec or {}).get("type"))
    for key in ("edits", "todos", "questions"):
        if key in out and isinstance(out[key], str) and out[key].strip():
            try:
                parsed = json.loads(out[key])
                if isinstance(parsed, list):
                    out[key] = parsed
                else:
                    return out, "error: %s.%s must be a JSON array, got %s." % (name, key, type(parsed).__name__)
            except ValueError:
                return out, "error: %s.%s must be a JSON array (as a string). Got text that is not valid JSON." % (name, key)
    for key in ("replace_all", "run_in_background", "append"):
        if key in out and isinstance(out[key], bool):
            out[key] = "true" if out[key] else "false"
    return out, None



def T(n, d, p, w=False, opt=()):
    return {"name": n, "description": d, "write": w,
            "parameters": {"type": "object",
                           "properties": {k: {"type": "string"} for k in p},
                           "required": [k for k in p if k not in opt]}}


def TS(n, d, props, required=(), w=False):
    """Typed tool: props are full JSON schemas (type, enum, bounds, descriptions), not just strings."""
    return {"name": n, "description": d, "write": w,
            "parameters": {"type": "object", "properties": props, "required": list(required)}}


_INT = lambda desc, lo=None, hi=None: {k: v for k, v in {"type": "integer", "description": desc,
                                                       "minimum": lo, "maximum": hi}.items() if v is not None}
_STR = lambda desc: {"type": "string", "description": desc}
_BOOL = lambda desc: {"type": "boolean", "description": desc}

TOOLS = [
    T("current_time", "Get the current date, time, weekday, timezone and year from the user's PC clock. Always live. Call it if you need the exact date again in a long session, or to confirm how much time has passed.", {}),
    TS("read_file", "Read a file with line numbers. Use offset and limit to page through large files. Returns line-numbered content, so edits can match it exactly.", {"path": _STR("File path, absolute or relative to the workspace."), "offset": _INT("1-based line to start from.", 1), "limit": _INT("Maximum number of lines to return.", 1, 2000)}, ["path"]),
    TS("list_dir", "List the entries of one directory (names, marked as dir or file). Use it to see what is in a folder; use glob to find files by pattern.", {"path": _STR("Directory to list: an absolute path, or one starting with ~/ or relative to the workspace. Use the real path, never a placeholder.")}, ["path"]),
    TS("grep", "Search file CONTENTS for a regex. Returns file:line:content. Use it to find where a function, string or TODO appears.", {"pattern": _STR("Regular expression to search for."), "path": _STR("Directory or file to search in. Defaults to the workspace."), "include": _STR("Only search files matching this glob, for example *.py."), "context": _INT("Lines of context to show before and after each match.", 0, 10), "head_limit": _INT("Maximum number of matching lines to return.", 1, 500)}, ["pattern"]),
    T("search_files", "Deprecated alias for grep. Use grep instead.", {"pattern": S_, "dir": S_}),
    TS("glob", "Find FILES by glob pattern, for example **/*.py or src/**/*.ts. Returns matching paths, sorted. Use it to discover files instead of guessing paths.", {"pattern": _STR("Glob pattern to match file paths against."), "path": _STR("Directory to search in. Defaults to the workspace.")}, ["pattern"]),
    T("remember", "Save one durable fact about the user to memory. Use for stable preferences, profile details, ongoing projects and corrections. Do not save passing details or secrets. Duplicates are ignored.", {"fact": S_, "category": S_}),
    T("update_memory", "Correct or replace an existing memory by id when a fact has changed", {"id": S_, "fact": S_}),
    T("search_memory", "Search all saved memories by keyword. Use it when the memory you need is not in the list you were given.", {"query": S_}),
    T("forget", "Delete a memory by id", {"id": S_}),
    T("memory_list", "List the named markdown memory areas available to the assistant", {}),
    T("memory_read", "Read one markdown memory area", {"area": S_}),
    T("memory_write", "Replace or append to a markdown memory area. Use append=true to preserve existing notes.", {"area": S_, "content": S_}, True, opt=("append",)),
    T("ui_get", "Read the current UI colour tokens (dark and light) and the custom CSS overrides", {}),
    T("ui_set_color", "Change one UI colour token for the dark and/or light theme. Tokens: base, raised, overlay, subtle, elevated, text, text-muted, text-subtle, border, border-light, accent, accent-hover, accent-alt, error, warning, on-accent. Applies live.", {"token": S_, "dark": S_, "light": S_}),
    T("ui_set_css", "Replace the custom CSS overrides that are layered on top of the page. Plain CSS only; no imports, remote URLs or markup. Applies live.", {"css": S_}),
    T("ui_append_css", "Add CSS to the custom overrides without removing existing rules. Applies live.", {"css": S_}),
    T("web_search", "Search the web. Returns a numbered list of results (title, url, snippet). Cite useful results as [1], [2] and use fetch_page to read the pages you want to cite.", {"query": S_}, opt=("count",)),
    T("fetch_page", "Read a web page as text. Args: url. Use this for reading content. Only pass 'screenshot' if the user explicitly asks to see the page or a layout bug cannot be diagnosed from text. Screenshots are slow.",
      {"url": S_, "screenshot": S_}, opt=("screenshot",)),
    T("render_page", "Render a page in a headless browser to check layout or debug a runtime error. Only call this when the user asks for a visual check or console/page errors need debugging. Use fetch_page to read a page.", {"url": S_, "html": S_, "width": S_, "height": S_, "full_page": S_, "wait_ms": S_, "filename": S_}, opt=("url", "html", "width", "height", "full_page", "wait_ms", "filename")),
    TS("write_file", "Create a NEW file with the given content. Refuses to overwrite an existing file; change existing files with apply_patch.", {"path": _STR("Path of the new file."), "content": _STR("Full text of the file.")}, ["path", "content"], True),
    T("apply_patch", "Edit files by applying a patch. This is the ONLY way to change a file that already exists. "
       "Format:\n*** Begin Patch\n*** Update File: <path>\n@@ optional line copied from above the change\n context line (starts with a space)\n-removed line\n+added line\n*** Add File: <path>\n+every line of the new file\n*** Delete File: <path>\n*** End Patch\n"
       "Copy context lines exactly from the file, so read it first; give 2 or 3 lines of context around each change. One patch may touch several files and several hunks. "
       "The whole patch is checked before anything is written: if one hunk does not match, nothing changes and the reason comes back, so fix that hunk and send the patch again.",
       {"patch": S_}, True),
    T("run_shell", "Run a shell command. Also pass 'label': a plain 3-6 word line saying what the command is for (e.g. 'find the loop that skips a value'). The UI shows the label instead of the raw command.", {"command": S_, "label": S_}, True, opt=("label",)),
    T("run_python", "Run python in this chat's workspace folder — the workspace is the working directory, so relative paths land there and every file the script writes opens in the side panel. "
       "Give the complete source in 'code' and, optionally, a 'filename' to save the script under a name (it is kept as a notebook cell and can be re-run later). "
       "You can also pass 'commands' — shell commands to run right after the script, separated by newlines or as a JSON array — so ONE call can check many files and run many commands. "
       "Put everything the task needs in a single script instead of one call per file or per command. "
       "The result comes back as a readable report: one section per step with its exit code, how long it took and its output, then the files that changed. That report is your result — read it instead of guessing. "
       "Scripts that only touch paths inside the workspace run straight away, and in auto mode they run without asking at all.", {"code": S_, "filename": S_, "commands": S_}, True, opt=("code", "filename", "commands")),
    T("list_library", "List files in the user's Library (saved reference files)", {}),
    T("read_library", "Read a Library file by id", {"id": S_}),
    T("save_to_library", "Save a text file into the user's Library. Use when the user asks you to save or keep something, or when you finish a document or file they will want to reuse. Returns the new library id.", {"name": S_, "content": S_}),
    T("nb_list", "List the cells in this chat's notebook: id, type, language and a preview.", {}),
    T("nb_write", "Create or update a notebook cell. Leave id empty to add a new cell. type is code or note; lang is python, node or bash for code. Put the full source in src. Use the notebook for code the user will run or iterate on, and for notes they should keep alongside it.", {"id": S_, "type": S_, "lang": S_, "src": S_, "name": S_}),
    T("nb_run", "Run a code cell in the notebook and return its output. Python cells run inside the chat's workspace, exactly like run_python. Only run code the user has asked to run or is clearly expecting to run.", {"id": S_}, True),
    T("nb_delete", "Delete a notebook cell by id.", {"id": S_}),
    T("update_plan", "Publish or update the plan for what you are about to do. The user sees this as a progress slider above the conversation, so keep it to 3-7 short steps in the order you will do them. "
       "'steps' is the list of steps, one per line (a JSON array works too). 'current' is the number of the step you are on now, counted from 1. "
       "Call it once before you start real work, then again after each step to move the slider along, and set status to 'done' when everything is finished. "
       "Only publish a plan when there is actual work to track - do not plan out a simple answer or a greeting.", {"steps": S_, "current": S_, "note": S_, "status": S_}, opt=("current", "note", "status")),
    T("rename_chat", "Rename the current chat. Call this once, early in a new chat, as soon as the topic is clear, before or alongside your first reply.", {"title": S_}),
    T("knowledge_search", "Search the local Vimpel knowledge base. Returns matching passages with source names and chunk references.", {"query": S_}, opt=("collection",)),
    TS("edit", "Edit ONE file by exact string replacement. old_string must match the file exactly and occur once, unless replace_all is true. Read the file first.", {"file_path": _STR("File to edit."), "old_string": _STR("Exact text to replace, including whitespace."), "new_string": _STR("Text that replaces old_string."), "replace_all": _BOOL("Replace every occurrence instead of requiring exactly one. Default false.")}, ["file_path", "old_string", "new_string"], True),
    TS("multi_edit", "Several exact-string edits to ONE file, applied atomically: if any edit fails, nothing is written.", {"file_path": _STR("File to edit."), "edits": {"type": "array", "description": "Edits to apply in order.", "items": {"type": "object", "properties": {"old_string": _STR("Exact text to replace."), "new_string": _STR("Replacement text."), "replace_all": _BOOL("Replace every occurrence. Default false.")}, "required": ["old_string", "new_string"]}}}, ["file_path", "edits"], True),
    T("bash", "Run a shell command. description is REQUIRED (3-10 words, shown in UI). Returns exit code, duration, stdout/stderr. Use for tests, builds, git. Args: command, description, timeout, run_in_background=true/false.", {"command": S_, "description": S_, "timeout": S_, "run_in_background": S_}, True, opt=("timeout", "run_in_background", "description")),
    T("bash_output", "Poll a background bash job from bash run_in_background=true. Args: job_id.", {"job_id": S_}),
    T("todo_write", "Manage task list. Call FIRST for multi-step tasks, then after each step. Exactly ONE in_progress. Args: todos = JSON array string of {content, status: pending/in_progress/completed, priority}.", {"todos": S_}),
    T("task", "Spawn SUBAGENT for exploration/research/planning. Read-only, max 6 steps, returns concise summary with file:line refs. Do NOT use for edits/writes. Args: description, prompt, subagent_type Explore/Plan/General.", {"description": S_, "prompt": S_, "subagent_type": S_}, opt=("subagent_type", "description")),
    T("load_skill", "Load a SKILL on demand. Skills are NOT in system prompt - only names are. Call with skill name when trigger matches. Args: skill.", {"skill": S_}),
]

ASK_TOOL = {
    "name": "ask_user",
    "description": ("Open a multiple-choice questionnaire above the message box: one question per page, 1-4 pages, "
                    "2-6 short options each. The UI adds 'Something else' and 'Skip' itself, so do not list them. "
                    "The user finishes on a review page and submits; their answers arrive as their next message. "
                    "After calling it, end your turn without writing anything else. Use it only when the answers "
                    "would change your next steps; ask open-ended questions in prose."),
    "write": False,
    "parameters": {
        "type": "object",
        "properties": {
            "questions": {
                "type": "array", "minItems": 1, "maxItems": 4,
                "items": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "options": {"type": "array", "items": {"type": "string"},
                                    "minItems": 2, "maxItems": 6},
                    },
                    "required": ["question", "options"],
                },
            },
        },
        "required": ["questions"],
    },
}
TOOLS.append(ASK_TOOL)
TOOL_NAMES = {t["name"] for t in TOOLS}

GUARDED_TOOLS = {"run_python"}

PLUGIN_GROUPS = {
    "web": {"label": "Web tools", "tools": {"web_search", "fetch_page", "render_page"}},
    "memory": {"label": "Memory tools", "tools": {"remember", "update_memory", "search_memory", "forget", "memory_list", "memory_read", "memory_write"}},
    "filesystem": {"label": "Computer files", "tools": {"read_file", "list_dir", "search_files", "grep", "glob", "edit", "multi_edit", "bash", "bash_output", "task", "todo_write", "load_skill", "write_file", "apply_patch", "run_shell", "run_python"}},
    "library": {"label": "Library", "tools": {"list_library", "read_library", "save_to_library"}},
    "knowledge": {"label": "Knowledge bases", "tools": {"knowledge_search"}},
    "notebook": {"label": "Notebook", "tools": {"nb_list", "nb_write", "nb_run", "nb_delete"}},
}


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
TOOL_HANDLERS = {}


def register_handler(name):
    def decorator(fn):
        TOOL_HANDLERS[name] = fn
        return fn
    return decorator


FILE_ARG_KEYS = ("path", "file_path", "dir")
FILE_TOOLS = {"read_file", "list_dir", "grep", "glob", "search_files", "edit", "multi_edit", "write_file", "apply_patch"}
_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)


def _outside_workspace(name, args, d):
    """The first path a file tool would reach outside this chat's workspace, or None.
    Only applies while Non-workspace access is off (Permissions & safety in /settings)."""
    try:
        cfg = P.cfg()
    except Exception:
        return None
    if cfg.get("non_workspace_access", True) is not False:
        return None
    ws = os.path.realpath(_workspace(d))
    raws = [str(args.get(k) or "") for k in FILE_ARG_KEYS]
    if name == "apply_patch":
        raws += _PATCH_FILE_RE.findall(str(args.get("patch") or ""))
    for raw in raws:
        raw = raw.strip()
        if not raw:
            continue
        p = _expand(raw)
        if not os.path.isabs(p):
            p = os.path.join(ws, p)
        real = os.path.realpath(p)
        if real != ws and not real.startswith(ws + os.sep):
            return raw
    return None


def _sandbox_cmd(cmd, shell, cwd, sid):
    """With Sandbox mode on (Linux, bubblewrap): read everywhere, write only the workspace.
    Returns the command to run and whether it runs through a shell. Raises if the sandbox cannot start."""
    try:
        on = bool(P.cfg().get("sandbox"))
    except Exception:
        on = False
    if not on:
        return cmd, shell
    if os.name == "nt" or sys.platform == "darwin":
        raise RuntimeError("sandbox mode works on Linux only; turn it off in /settings to run commands here")
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("sandbox mode is on but bubblewrap (bwrap) is not installed")
    ws = os.path.realpath(C.workspace_dir(sid))
    inner = cmd if isinstance(cmd, str) else " ".join(shlex.quote(x) for x in cmd)
    argv = [bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--bind", ws, ws, "--chdir", cwd or ws, "--die-with-parent", "--", "/bin/sh", "-c", inner]
    return argv, False


def execute_tool(name, args, d):
    handler = TOOL_HANDLERS.get(name)
    if not handler:
        return f"unknown tool: {name}"
    if name in FILE_TOOLS:
        outside = _outside_workspace(name, args or {}, d)
        if outside:
            return (f"error: {outside} is outside this chat's workspace folder, and non-workspace access is off. "
                    "Ask the user to turn it on under Permissions & safety in /settings, or work inside the workspace.")
    try:
        return handler(args or {}, d)
    except ToolStopped:
        raise
    except Exception as e:
        return f"error executing {name}: {e}"


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
_FEATURE_CACHE = {"ts": 0, "val": None}
_FEATURE_TTL = 5.0

def feature_data():
    import time as _time
    if _FEATURE_CACHE["val"] is not None and _time.monotonic() - _FEATURE_CACHE["ts"] < _FEATURE_TTL:
        return _FEATURE_CACHE["val"]
    d = C.load(C.FEATURE_P, {})
    plugins = d.get("plugins") if isinstance(d.get("plugins"), dict) else {}
    out = {
        "skills": [x for x in d.get("skills", []) if isinstance(x, dict)][:100],
        "connectors": [x for x in d.get("connectors", []) if isinstance(x, dict)][:30],
        "plugins": {k: bool(plugins.get(k, True)) for k in PLUGIN_GROUPS},
        "mcp_servers": [x for x in d.get("mcp_servers", []) if isinstance(x, dict)][:20],
    }
    _FEATURE_CACHE["val"] = out
    _FEATURE_CACHE["ts"] = _time.monotonic()
    return out


def connector_slug(name):
    slug = re.sub(r"[^a-z0-9_]+", "_", str(name).lower()).strip("_")[:32]
    return slug or "custom"


def valid_connector_url(url):
    try:
        u = urlparse(str(url))
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            return False
        host = u.hostname.lower()
        if host in ("localhost",) or host.endswith(".localhost") or host.endswith(".local"):
            return False
        import ipaddress
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global:
                return False
        except ValueError:
            pass
        return True
    except Exception:
        return False


_LIVE_TOOLS_CACHE = {"ts": 0, "val": None}
_LIVE_TOOLS_TTL = 5.0

def live_tools(tier=None):
    """Base tools filtered by plugins, plus connectors and MCP tools.

    Tier-aware: tier small -> only CORE_SET, with SHORT_DESCS (same tools,
    ~60% fewer tokens). Tier large/medium -> full list, full descriptions.
    Cache is keyed by tier. When tier is None, read thread-local model_tier
    set by the agent loop from the model's ctx; default small.
    """
    import time as _time
    if tier is None:
        tier = getattr(P._TL, "model_tier", None) or "small"
    tier = str(tier).lower() if str(tier).lower() in ("small", "medium", "large") else "small"
    cache = _LIVE_TOOLS_CACHE.setdefault("by_tier", {})
    ent = cache.get(tier)
    if ent is not None and _time.monotonic() - ent[0] < _LIVE_TOOLS_TTL:
        return [dict(t) for t in ent[1]]
    c = P.cfg()
    research = getattr(P._TL, "mode", None) == "research"
    fd = feature_data()
    enabled = fd["plugins"]
    off = set()
    if research:
        off |= {"ask_user"}
    if not c.get("web_search", True) and not research:
        off |= {"web_search", "fetch_page"}
    if not c.get("use_memory", True):
        off |= {"remember", "update_memory", "search_memory", "forget"}
    if not c.get("use_notebook", True):
        off |= {"nb_list", "nb_write", "nb_run", "nb_delete"}
    for pid, group in PLUGIN_GROUPS.items():
        if not enabled.get(pid, True):
            off |= group["tools"]
    out = [t for t in TOOLS if t["name"] not in off]
    used = set()
    for x in fd["connectors"]:
        name = str(x.get("name", "")).strip()
        slug = connector_slug(name)
        if not x.get("enabled") or not name or slug in used or not valid_connector_url(x.get("url", "")):
            continue
        used.add(slug)
        desc = (str(x.get("description") or ("Call the " + name + " connector"))[:500] +
                ". Send a JSON string in payload; the connector receives it as the request body.")
        out.append(T("connector_" + slug, desc, {"payload": S_}, True))
    for server in fd.get("mcp_servers", []):
        if not server.get("enabled"):
            continue
        for tool in server.get("tools", []):
            if tool.get("enabled", True) is False:
                continue
            nm = str(tool.get("name", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", nm):
                continue
            key = "mcp_" + str(server.get("id", ""))[:8] + "__" + nm[:48]
            out.append({"name": key,
                        "description": ("MCP server " + str(server.get("name", "")) + ": " +
                                        str(tool.get("description", "")))[:1000],
                        "write": True,
                        "parameters": tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict)
                        else {"type": "object", "properties": {}}})
    if tier == "small":
        out = [t for t in out if t["name"] in CORE_SET]
        shorted = []
        for t in out:
            nt = dict(t)
            if t["name"] in SHORT_DESCS:
                nt["description"] = SHORT_DESCS[t["name"]]
            shorted.append(nt)
        out = shorted
    _LIVE_TOOLS_CACHE["val"] = out
    _LIVE_TOOLS_CACHE["ts"] = _time.monotonic()
    cache[tier] = (_time.monotonic(), out)
    return [dict(t) for t in out]
def mcp_rpc(server, method, params=None, timeout=25):
    """Call an MCP server and return the JSON-RPC *result* (raises RuntimeError on a protocol error).
    stdio servers get the initialize handshake first; the whole exchange is bounded by timeout."""
    params = params or {}
    if server.get("transport") == "http":
        url = str(server.get("url") or "")
        if not valid_connector_url(url):
            raise ValueError("MCP HTTP endpoint must be a public HTTPS URL")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json",
                                                 "Accept": "application/json"})
        if server.get("token"):
            req.add_header("Authorization", "Bearer " + str(server["token"]))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read().decode())
    else:
        resp = _mcp_stdio(server, method, params, timeout)
    if isinstance(resp, dict) and resp.get("error"):
        err = resp["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise RuntimeError(str(msg or "MCP server returned an error")[:500])
    return (resp or {}).get("result") or {}


MCP_PROTOCOL = "2024-11-05"


def _mcp_stdio(server, method, params, timeout):
    cmd = [str(server.get("command") or "")] + [str(a) for a in (server.get("args") or [])]
    if not cmd[0]:
        raise ValueError("MCP server has no command")
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in (server.get("env") or {}).items()})
    kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, env=env, **kw)
    lines = queue.Queue()

    def reader():
        try:
            for line in proc.stdout:
                try:
                    lines.put(json.loads(line))
                except ValueError:
                    pass
        finally:
            lines.put(None)
    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + timeout

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def reply_to(rid):
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError(f"the MCP server did not answer within {timeout}s")
            try:
                msg = lines.get(timeout=left)
            except queue.Empty:
                raise RuntimeError(f"the MCP server did not answer within {timeout}s")
            if msg is None:
                raise RuntimeError("the MCP server closed its output")
            if isinstance(msg, dict) and msg.get("id") == rid:
                return msg

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": MCP_PROTOCOL, "capabilities": {},
                         "clientInfo": {"name": "vimpel", "version": "1"}}})
        init = reply_to(1)
        if init.get("error"):
            return init
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": method, "params": params})
        return reply_to(2)
    except (BrokenPipeError, OSError) as e:
        raise RuntimeError(f"could not talk to the MCP server: {e}")
    finally:
        if proc.poll() is None:
            _kill_tree(proc)


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _ctx(d):
    """Runtime context of the current tool call."""
    return d or {}


def _sid(d):
    return _ctx(d).get("sid") or ""


def _sess(d):
    return _ctx(d).get("sess")


def _workspace(d):
    return C.workspace_dir(_sid(d))


def _emit(d, event):
    fn = _ctx(d).get("emit")
    if callable(fn):
        try:
            fn(event)
        except Exception:
            pass


def _expand(p):
    return os.path.expanduser(str(p or ""))


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
_READ_CACHE = {}
_READ_CACHE_TTL = 2.0
def _read_cached(path):
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
        ent = _READ_CACHE.get(key)
        now = time.time()
        if ent and now - ent[0] < _READ_CACHE_TTL:
            return ent[1]
        with open(path, "r", errors="replace") as f:
            lines = f.read().splitlines()
        if len(_READ_CACHE) > 200:
            _READ_CACHE.clear()
        _READ_CACHE[key] = (now, lines)
        return lines
    except OSError:
        return None

@register_handler("read_file")
def handle_read_file(args, d):
    try:
        path = _expand(args.get("path") or "")
        if path and not os.path.isabs(path):
            ws = C.ensure_workspace(_sid(d))
            cand = os.path.join(ws, path)
            if os.path.exists(cand) or not os.path.exists(path):
                path = cand
        try:
            offset = int(args.get("offset") or 1)
        except (TypeError, ValueError):
            offset = 1
        try:
            limit = int(args.get("limit") or 2000)
        except (TypeError, ValueError):
            limit = 2000
        offset = max(1, offset)
        limit = max(1, min(limit, 2000))
        lines = _read_cached(path)
        if lines is None:
            return "error reading file: %s" % ("no such file: " + path)
        total = len(lines)
        if offset > total and total:
            return "error: %s has %d lines, offset %d is past the end." % (path, total, offset)
        sel = lines[offset - 1: offset - 1 + limit]
        width = len(str(min(total, offset - 1 + len(sel))))
        out = ["File: %s (%d lines, showing %d-%d)" % (path, total, offset, offset - 1 + len(sel))]
        for i, line in enumerate(sel, start=offset):
            out.append("%s-> %s" % (str(i).rjust(width), line))
        if offset - 1 + len(sel) < total:
            out.append("... (%d more lines - call read_file with offset=%d)" % (total - (offset - 1 + len(sel)), offset + len(sel)))
        return "\n".join(out)
    except Exception as e:
        return "error reading file: %s" % e


@register_handler("list_dir")
def handle_list_dir(args, d):
    try:
        p = _expand(args["path"])
        return "\n".join(e + ("/" if os.path.isdir(os.path.join(p, e)) else "")
                         for e in sorted(os.listdir(p)))
    except Exception as e:
        return f"error listing dir: {e}"


_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pcchat", "dist", "build", ".next", "target", ".idea", ".vscode"}
_SKIP_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".exe", ".dll", ".so", ".pyc", ".woff", ".woff2", ".ttf", ".ico", ".mp3", ".mp4"}

def _grep_search(pattern, root, include=None, context=0, head_limit=30):
    import fnmatch
    try:
        rx = re.compile(str(pattern or ""), re.MULTILINE)
    except re.error as e:
        return "error: invalid regex %r: %s" % (pattern, e)
    if not root:
        root = "."
    root = _expand(root)
    matches = []
    if os.path.isfile(root):
        files = [root]
    elif os.path.isdir(root):
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [x for x in dirnames if x not in _SKIP_DIRS and not x.startswith(".")]
            for fn in sorted(filenames):
                if include and not fnmatch.fnmatch(fn, include):
                    continue
                if os.path.splitext(fn)[1].lower() in _SKIP_EXTS:
                    continue
                files.append(os.path.join(dirpath, fn))
    else:
        return "error: no such file or directory: %s" % root
    lim = max(1, min(head_limit or 30, 100))
    for fp in files:
        try:
            with open(fp, "r", errors="ignore") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if rx.search(line):
                if context:
                    lo = max(1, i - context)
                    hi = min(len(lines), i + context)
                    ctx = "\n".join("  %d: %s" % (n, lines[n-1]) for n in range(lo, hi + 1) if n != i)
                    matches.append("%s:%d: %s\n%s" % (fp, i, line, ctx) if ctx else "%s:%d: %s" % (fp, i, line))
                else:
                    matches.append("%s:%d: %s" % (fp, i, line))
                if len(matches) >= lim:
                    break
        if len(matches) >= lim:
            break
    if not matches:
        return "no matches"
    return "Grep: %d match(es) for %r in %s\n%s" % (len(matches), pattern, root, "\n".join(matches)[:8000])

@register_handler("grep")
def handle_grep(args, d):
    root = str(args.get("path") or args.get("dir") or "")
    if root and not os.path.isabs(_expand(root)):
        root = os.path.join(C.ensure_workspace(_sid(d)), root)
    if not root:
        root = C.ensure_workspace(_sid(d))
    try:
        context = int(args.get("context") or 0)
    except (TypeError, ValueError):
        context = 0
    try:
        head_limit = int(args.get("head_limit") or 30)
    except (TypeError, ValueError):
        head_limit = 30
    return _grep_search(args.get("pattern"), root, include=args.get("include") or None, context=context, head_limit=head_limit)

@register_handler("search_files")
def handle_search_files(args, d):
    root = str(args.get("dir") or args.get("path") or "")
    if root and not os.path.isabs(_expand(root)):
        root = os.path.join(C.ensure_workspace(_sid(d)), root)
    if not root:
        root = C.ensure_workspace(_sid(d))
    return _grep_search(args.get("pattern"), root, head_limit=25)

@register_handler("glob")
def handle_glob(args, d):
    import fnmatch
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        return "error: glob needs pattern, e.g. **/*.py"
    base = str(args.get("path") or "")
    if base and not os.path.isabs(_expand(base)):
        base = os.path.join(C.ensure_workspace(_sid(d)), base)
    if not base:
        base = C.ensure_workspace(_sid(d))
    base = _expand(base)
    if not os.path.isdir(base):
        return "error: no such directory: %s" % base
    pats = [pattern]
    if pattern.startswith("**/"):
        pats.append(pattern[3:])
    found = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [x for x in dirnames if x not in _SKIP_DIRS and not x.startswith(".")]
        for fn in filenames:
            rel = os.path.relpath(os.path.join(dirpath, fn), base)
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(fn, pat) for pat in pats):
                found.append(rel)
        if len(found) >= 200:
            break
    found = sorted(set(found))[:100]
    if not found:
        return "no files matching %r in %s" % (pattern, base)
    return "Glob: %d file(s) matching %r\n%s" % (len(found), pattern, "\n".join(found))


@register_handler("write_file")
def handle_write_file(args, d):
    """Write the content as plain text — it is never JSON-encoded.

    A relative path is resolved inside the chat's workspace, so the file
    lands with the rest of the chat's files.  The file opens in the side
    panel right away, so the user sees what you made.
    """
    try:
        p = _expand(args["path"])
        if not os.path.isabs(p):
            p = os.path.join(C.ensure_workspace(_sid(d)), p)
        if os.path.exists(p):
            return (f"error: {p} already exists. write_file only creates new files. Change it with apply_patch "
                    "('*** Update File: <path>' with context lines), or Delete File and Add File the same path in one patch.")
        content = args.get("content", "")
        C.write_text(p, content)
        sid = _sid(d)
        out = {"ok": True, "path": p}
        return json.dumps(out, ensure_ascii=False)
    except Exception as e:
        return f"error writing file: {e}"


def _patch_read(p):
    """Current text of a file, with line endings kept. None when it does not exist."""
    if os.path.isdir(p):
        raise PA.PatchError(f"{p} is a folder, not a file")
    if not os.path.isfile(p):
        return None
    with open(p, "rb") as f:
        raw = f.read()
    if b"\0" in raw[:8192]:
        raise PA.PatchError(f"{p} is a binary file, so it cannot be patched")
    return raw.decode("utf-8", errors="strict")


@register_handler("apply_patch")
def handle_apply_patch(args, d):
    """Apply a patch atomically: every file is checked before the first write."""
    ws = C.ensure_workspace(_sid(d))

    def resolve(rel):
        p = _expand(rel)
        if not os.path.isabs(p):
            p = os.path.join(ws, p)
        return os.path.normpath(p)

    try:
        ops = PA.parse(args.get("patch", ""))
        changes, summary = PA.plan(ops, resolve, _patch_read)
    except PA.PatchError as e:
        return f"error applying patch: {e}"
    except UnicodeDecodeError as e:
        return f"error applying patch: a file is not valid UTF-8 ({e})"
    try:
        for p, text in changes:
            if text is None:
                if os.path.exists(p):
                    os.remove(p)
                continue
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(text)
    except OSError as e:
        return f"error writing patched files: {e}. Some files may already be written; check them before retrying."
    lines = []
    for s in summary:
        if s["kind"] == "deleted":
            lines.append(f"- deleted {s['path']}")
        else:
            verb = "added" if s["kind"] == "added" else "updated"
            lines.append(f"- {verb} {s['path']} (+{s['plus']} -{s['minus']})")
    n = len(summary)
    return f"patched {n} file{'s' if n != 1 else ''}:\n" + "\n".join(lines)


def _edit_resolve(path, d):
    pth = _expand(str(path or ""))
    if not os.path.isabs(pth):
        pth = os.path.join(C.ensure_workspace(_sid(d)), pth)
    return os.path.normpath(pth)

def _apply_one_edit(text, old, new, replace_all, path_for_err):
    if old == "":
        raise ValueError("old_string is empty - give the exact text to replace, with surrounding context.")
    if old == new:
        raise ValueError("old_string and new_string are identical - nothing to change.")
    count = text.count(old)
    if count == 0:
        first = (old.splitlines() or [""])[0].strip()[:60]
        hint = ""
        if first:
            for i, line in enumerate(text.splitlines(), 1):
                if first and first[:20] in line:
                    hint = " Line %d looks close: %s" % (i, line.strip()[:120])
                    break
        raise ValueError("old_string not found in %s (0 matches).%s Re-read the file with read_file and copy old_string exactly, including whitespace." % (path_for_err, hint))
    if count > 1 and not replace_all:
        raise ValueError("old_string matches %d times in %s. Add more surrounding context so it matches once, or set replace_all=true." % (count, path_for_err))
    return text.replace(old, new), count

def _diff_text(old, new, path):
    import difflib
    short = path.lstrip("/")
    diff = "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile="a/" + short, tofile="b/" + short, lineterm=""))
    return diff[:8000] + ("\n... (diff truncated)" if len(diff) > 8000 else "")

@register_handler("edit")
def handle_edit(args, d):
    path = _edit_resolve(args.get("file_path") or args.get("path"), d)
    old = str(args.get("old_string") if args.get("old_string") is not None else "")
    new = str(args.get("new_string") if args.get("new_string") is not None else "")
    ra = args.get("replace_all")
    replace_all = bool(ra) if isinstance(ra, bool) else str(ra or "").lower() in ("1", "true", "yes", "on")
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        return "error: cannot read %s: %s. Use read_file first, or write_file to create it." % (path, e)
    try:
        new_text, count = _apply_one_edit(text, old, new, replace_all, path)
    except ValueError as e:
        return "error: %s" % e
    try:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(new_text)
    except OSError as e:
        return "error writing %s: %s" % (path, e)
    at = text.find(old) if old else -1
    line_no = text[:at].count("\n") + 1 if at >= 0 else 0
    where = " at line %d" % line_no if line_no else ""
    return "Edited %s%s (%d replacement%s):\n```diff\n%s\n```" % (path, where, count, "s" if count != 1 else "", _diff_text(text, new_text, path))

@register_handler("multi_edit")
def handle_multi_edit(args, d):
    path = _edit_resolve(args.get("file_path") or args.get("path"), d)
    edits = args.get("edits")
    if isinstance(edits, str):
        try:
            edits = json.loads(edits)
        except ValueError:
            return "error: edits must be a JSON array of {old_string, new_string} objects."
    if not isinstance(edits, list) or not edits:
        return "error: multi_edit needs a non-empty edits list of {old_string, new_string}."
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        return "error: cannot read %s: %s. Use read_file first." % (path, e)
    cur = text
    total = 0
    try:
        for i, e in enumerate(edits, 1):
            if not isinstance(e, dict):
                raise ValueError("edit %d is not an object with old_string/new_string." % i)
            ra = e.get("replace_all")
            ra = bool(ra) if isinstance(ra, bool) else str(ra or "").lower() in ("1", "true", "yes", "on")
            cur, n = _apply_one_edit(cur, str(e.get("old_string") or ""), str(e.get("new_string") or ""), ra, path)
            total += n
    except ValueError as e:
        return "error in edit: %s Nothing was written." % e
    try:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(cur)
    except OSError as e:
        return "error writing %s: %s" % (path, e)
    return "Multi-edited %s (%d edits, %d replacements):\n```diff\n%s\n```" % (path, len(edits), total, _diff_text(text, cur, path))

_BASH_JOBS = {}

def _bash_run_sync(command, timeout, cwd, stop_event=None, sid=None):
    started = time.time()
    try:
        code, out, err, timed_out = _run_group(command, timeout, cwd=cwd, shell=True, stop_event=stop_event, sid=sid)
    except Exception as e:
        return "error: could not start the command: %s" % e, None
    dur = round(time.time() - started, 2)
    if timed_out:
        return "Exit code: (timed out after %ss)\nDuration: %ss\nStdout:\n%s\nStderr:\n%s" % (timeout, dur, (out or "")[-4000:], (err or "")[-4000:]), None
    return "Exit code: %s\nDuration: %ss\nStdout:\n%s\nStderr:\n%s" % (code, dur, (out or "")[-4000:] or "(empty)", (err or "")[-4000:] or "(empty)"), code

@register_handler("bash")
def handle_bash(args, d):
    command = str(args.get("command") or "").strip()
    desc = str(args.get("description") or "").strip()
    if not command:
        return "error: bash needs command."
    if not desc:
        return "error: bash needs description (3-10 words saying what the command does) - it is shown in the UI."
    try:
        timeout = int(args.get("timeout") or 120)
    except (TypeError, ValueError):
        timeout = 120
    timeout = max(1, min(timeout, 600))
    bg = args.get("run_in_background")
    bg = bool(bg) if isinstance(bg, bool) else str(bg or "").lower() in ("1", "true", "yes", "on")
    cwd = C.ensure_workspace(_sid(d)) if _sid(d) else os.path.expanduser("~")
    if not bg:
        body, _ = _bash_run_sync(command, timeout, cwd, stop_event=d.get("stop_event"), sid=_sid(d))
        return body
    job_id = uuid.uuid4().hex[:8]
    rec = {"command": command, "description": desc, "out": "", "err": "", "code": None, "done": False, "started": time.time(), "timeout": timeout}
    def _bg():
        try:
            code, out, err, timed_out = _run_group(command, timeout, cwd=cwd, shell=True, stop_event=d.get("stop_event"), sid=_sid(d))
            rec.update(out=out or "", err=err or "", code=None if timed_out else code, done=True)
        except ToolStopped:
            rec.update(err="stopped by user", done=True)
        except Exception as e:
            rec.update(err=str(e), done=True)
    t = threading.Thread(target=_bg, daemon=True)
    rec["thread"] = t
    _BASH_JOBS[job_id] = rec
    t.start()
    return "Started background bash job %s (%s): %s\nPoll with bash_output job_id=%s." % (job_id, desc, command, job_id)

@register_handler("bash_output")
def handle_bash_output(args, d):
    job_id = str(args.get("job_id") or "").strip()
    rec = _BASH_JOBS.get(job_id)
    if not rec:
        return "error: no background bash job %r. Start one with bash run_in_background=true." % job_id
    if not rec["done"]:
        elapsed = round(time.time() - rec["started"], 1)
        return "Job %s still running (%ss so far): %s\nOutput so far:\n%s\nCall bash_output again." % (job_id, elapsed, rec["command"], (rec.get("out") or "")[-2000:] or "(no output yet)")
    return "Job %s finished: %s\nExit code: %s\nStdout:\n%s\nStderr:\n%s" % (job_id, rec["command"], rec["code"], (rec.get("out") or "")[-4000:] or "(empty)", (rec.get("err") or "")[-4000:] or "(empty)")

@register_handler("run_shell")
def handle_run_shell(args, d):
    limit = int(_ctx(d).get("timeout") or 600)
    try:
        code, out, err, timed_out = _run_group(str(args.get("command") or ""), limit,
                                               cwd=os.path.expanduser("~"), shell=True,
                                               stop_event=d.get("stop_event"), sid=_sid(d))
    except Exception as e:
        return f"error: could not start the command: {e}"
    text = (out + err)[-20000:]
    if timed_out:
        return (f"error: timed out after {limit}s and was stopped (including anything it started). "
                f"Output before it stopped:\n{text}" if text else
                f"error: timed out after {limit}s and was stopped (including anything it started).")
    return text + f"\n[exit {code}]"


class ToolStopped(Exception):
    """A tool was stopped by the user pressing stop. Not an error: the turn ends as Stopped."""

_RUNNING_PROCS = {}
_PROCS_LOCK = threading.Lock()
def register_proc(sid, proc):
    if not sid or proc is None:
        return
    with _PROCS_LOCK:
        _RUNNING_PROCS.setdefault(str(sid), set()).add(proc)
def unregister_proc(sid, proc):
    if not sid or proc is None:
        return
    with _PROCS_LOCK:
        s = _RUNNING_PROCS.get(str(sid))
        if s is not None:
            s.discard(proc)
            if not s:
                _RUNNING_PROCS.pop(str(sid), None)
def kill_procs_for_sid(sid):
    """Kill every child process still running for this chat (stop button)."""
    if not sid:
        return
    with _PROCS_LOCK:
        procs = list(_RUNNING_PROCS.get(str(sid), ()))
    for proc in procs:
        try:
            _kill_tree(proc)
        except Exception:
            pass

def _kill_tree(proc):
    """Stop a process and everything it started (POSIX: its process group; Windows: its tree)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


def _run_group(cmd, timeout, cwd=None, shell=False, stop_event=None, sid=None):
    """Run a command with no stdin (so prompts fail instead of hanging) in its own process group.
    Returns (exit_code or None, stdout, stderr, timed_out).
    Raises ToolStopped when the user pressed stop: the child process (and
    its tree) is killed first, so stop does not wait for the command to
    finish on its own. Was: proc.communicate(timeout) blocked up to 600s
    with no stop check, so stop during bash/run_shell did nothing until
    the command finished or timed out.
    """
    cmd, shell = _sandbox_cmd(cmd, shell, cwd, sid)
    kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    proc = subprocess.Popen(cmd, shell=shell, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, cwd=cwd, **kw)
    register_proc(sid, proc)
    try:
        box = {}
        def _comm():
            try:
                box["out"], box["err"] = proc.communicate()
            except Exception as e:
                box["exc"] = e
        t = threading.Thread(target=_comm, daemon=True)
        t.start()
        deadline = time.monotonic() + max(1, timeout)
        while t.is_alive():
            # 50ms poll: a stop is noticed within a tick, not a quarter second later
            t.join(timeout=0.05)
            if not t.is_alive():
                break
            if stop_event is not None and stop_event.is_set():
                _kill_tree(proc)
                # the tree is dead within a moment; don't sit on the pipe reader for 5s
                t.join(timeout=1)
                raise ToolStopped("stopped by user")
            if time.monotonic() >= deadline:
                _kill_tree(proc)
                t.join(timeout=1)
                return None, (box.get("out") or "") if isinstance(box.get("out"), str) else "", (box.get("err") or "") if isinstance(box.get("err"), str) else "", True
        if "exc" in box:
            raise box["exc"]
        return proc.returncode, box.get("out") or "", box.get("err") or "", False
    finally:
        unregister_proc(sid, proc)
        if proc.poll() is None:
            _kill_tree(proc)


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def scan_script(code, commands, d):
    """Static scan of everything one call would run against the workspace."""
    return pyexec.scan_batch(code or "", commands or "", _workspace(d))


def guard_check(name, args, d):
    """Decide whether a tool call needs the user's approval.

    Returns a dict with ``verdict`` ("auto" or "approve"), the code that
    would run and a human readable reason.  Tools that are not guarded get
    the default treatment: write tools ask, unless the user turned on
    auto mode.
    """
    out = {"verdict": "auto", "reason": "", "code": "", "scan": None, "guarded": False}
    if name in ("edit", "multi_edit"):
        if name == "edit":
            out["code"] = "Edit %s:\n- %s\n+ %s" % (args.get("file_path") or args.get("path"), str(args.get("old_string") or "")[:500], str(args.get("new_string") or "")[:500])
        else:
            out["code"] = "Multi-edit %s (%d edits)" % (args.get("file_path") or args.get("path"), len(args.get("edits") or []))
        out["reason"] = out["code"]
        return out
    if name == "bash":
        scan = pyexec.scan_batch("", str(args.get("command") or ""), _workspace(d))
        out["guarded"] = True
        out["code"] = str(args.get("command") or "")
        out["scan"] = scan
        if scan.get("error") or scan.get("verdict") == "approve":
            out["verdict"] = "approve"
            out["reason"] = pyexec.guard_summary(scan)
        else:
            out["verdict"] = "auto"
            out["reason"] = "the command only touches paths inside the workspace"
        return out
    if name == "apply_patch":
        patch_text = str(args.get("patch") or "")
        out["code"] = patch_text
        out["reason"] = PA.preview(patch_text)
        return out
    if name not in GUARDED_TOOLS and name != "nb_run":
        return out
    commands = ""
    if name == "run_python":
        code = str(args.get("code") or "")
        commands = str(args.get("commands") or "")
    else:
        sess = _sess(d)
        cell = next((c for c in nb_cells(sess) if c.get("id") == str(args.get("id") or "")), None)
        if not cell or cell.get("type") != "code":
            return out
        if str(cell.get("lang") or "python").lower() != "python":
            return out
        code = str(cell.get("src") or "")
    if name == "run_python":
        scan = pyexec.scan_batch("", commands or "", _workspace(d))
    else:
        scan = {"verdict": "auto", "inside": [], "outside": [], "env": False,
                "dynamic": [], "error": None}
    out["guarded"] = True
    out["code"] = code
    out["commands"] = commands
    out["scan"] = scan
    if scan.get("error"):
        out["verdict"] = "approve"
        out["reason"] = pyexec.guard_summary(scan)
    elif scan.get("verdict") == "approve":
        out["verdict"] = "approve"
        out["reason"] = pyexec.guard_summary(scan)
    else:
        out["verdict"] = "auto"
        out["reason"] = "the script only touches paths inside the workspace"
    return out


@register_handler("run_python")
def handle_run_python(args, d):
    """Run python — and optionally shell commands — in the chat's workspace.

    The handler answers with JSON so the UI can draw the run step by step.
    ``model_output`` turns that into the readable report the model reads.
    """
    code = str(args.get("code") or "")
    commands = str(args.get("commands") or "")
    filename = args.get("filename") or ""
    sid = _sid(d)
    if not sid:
        return json.dumps({"error": "no chat open", "steps": [], "report": "error: no chat open"})
    if not code.strip() and not pyexec.parse_commands(commands):
        return json.dumps({"error": "give python source in 'code' or shell commands in 'commands'",
                           "steps": [], "report": "error: give python source in 'code' "
                                                  "or shell commands in 'commands'"})

    ws = C.ensure_workspace(sid)
    try:
        res = pyexec.run_batch(ws, code=code, filename=filename or None, commands=commands,
                               on_event=d.get("on_event"), stop_event=d.get("stop_event"))
    except pyexec.Stopped:
        raise ToolStopped("stopped by user")

    res["auto_approved"] = bool(_ctx(d).get("auto_ran"))

    if res.get("script"):
        sess = _sess(d)
        if sess is not None:
            cell = _store_script_cell(sess, res["script"], code)
            res["cell_id"] = cell["id"]

    res["report"] = pyexec.format_report(res)
    return json.dumps(res, ensure_ascii=False)


def model_output(name, raw):
    """What the model gets back for a tool result.

    Most tools answer with plain text already.  The script runner answers
    with JSON so the UI can draw it step by step — the model gets the
    readable report instead of the raw JSON.
    """
    if name == "run_python":
        try:
            res = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            return str(raw)
        if isinstance(res, dict):
            report = res.get("report")
            if report:
                return str(report)
    return raw if isinstance(raw, str) else str(raw)


def _store_script_cell(sess, script_name, code):
    """Remember a script as a notebook cell so it can be re-run with nb_run."""
    cells = nb_cells(sess)
    name = os.path.splitext(script_name)[0][:40]
    cell = next((c for c in cells if c.get("name") == name), None)
    if cell is None:
        cell = {"id": uuid.uuid4().hex[:6], "type": "code", "lang": "python",
                "name": name, "src": code, "out": ""}
        cells.append(cell)
    else:
        cell["src"] = code
        cell["type"] = "code"
        cell["lang"] = "python"
    return cell


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
NB_EXT = {"python": ".py", "node": ".js", "bash": ".sh"}
NB_CMD = {"python": ["python3"], "node": ["node"], "bash": ["bash"]}


def nb_cells(sess):
    if sess is None:
        return []
    return sess.setdefault("notebook", {"cells": []}).setdefault("cells", [])


def nb_resolve(src, cells):
    """Replace [[cell]] and [[cell:out]] references with the cell's source or output."""
    def sub(m):
        name, want_out = m.group(1), bool(m.group(2))
        c = next((x for x in (cells or []) if (x.get("name") or x.get("id")) == name or x.get("id") == name), None)
        if c is None:
            return m.group(0)
        return str(c.get("out", "") if want_out else c.get("src", ""))
    return re.sub(r"\[\[([\w-]+)(:out)?\]\]", sub, src)


@register_handler("nb_list")
def handle_nb_list(args, d):
    cells = nb_cells(_sess(d))
    if not cells:
        return "notebook is empty"
    return json.dumps([{"id": c["id"], "type": c["type"], "lang": c.get("lang", ""),
                        "name": c.get("name", ""), "preview": str(c.get("src", ""))[:80]}
                       for c in cells], ensure_ascii=False)


@register_handler("nb_write")
def handle_nb_write(args, d):
    sess = _sess(d)
    if sess is None:
        return "no chat open"
    cells = nb_cells(sess)
    cid = str(args.get("id") or "")
    c = next((x for x in cells if x["id"] == cid), None)
    if c is None:
        c = {"id": uuid.uuid4().hex[:6], "type": "note", "lang": "", "src": "", "out": ""}
        cells.append(c)
    if args.get("type") in ("code", "note"):
        c["type"] = args["type"]
    if args.get("lang"):
        c["lang"] = str(args["lang"]).lower()
    if args.get("name") is not None:
        c["name"] = re.sub(r"[^\w-]", "", str(args["name"]))[:40]
    if args.get("src") is not None and args["src"] != c.get("src"):
        c["src"] = str(args["src"])
        c["out"] = ""
    return f"cell {c['id']} saved"


@register_handler("nb_run")
def handle_nb_run(args, d):
    sess = _sess(d)
    if sess is None:
        return "no chat open"
    cells = nb_cells(sess)
    cid = str(args.get("id") or "")
    c = next((x for x in cells if x["id"] == cid), None)
    if not c:
        return "error: no such cell"
    if c.get("type") != "code":
        return "error: only code cells can run"
    c["out"] = nb_run_cell(c, cells, d=d)
    return c["out"]


@register_handler("nb_delete")
def handle_nb_delete(args, d):
    sess = _sess(d)
    if sess is None:
        return "no chat open"
    cells = nb_cells(sess)
    cid = str(args.get("id") or "")
    cells[:] = [x for x in cells if x["id"] != cid]
    return f"cell {cid} deleted"


def nb_run_cell(cell, cells=None, timeout=60, d=None):
    """Execute one notebook cell. Python cells run inside the chat's workspace."""
    lang = str(cell.get("lang") or "python").lower()
    if lang not in NB_CMD:
        return f"error: cannot run {lang} cells"
    src = nb_resolve(str(cell.get("src") or ""), cells)
    if lang == "python":
        ws = C.ensure_workspace(_sid(d or {}))
        r = pyexec.run_script(ws, src, None, timeout=timeout or C.PY_TIMEOUT)
        parts = []
        if r["stdout"]:
            parts.append(r["stdout"])
        if r["stderr"]:
            parts.append(r["stderr"])
        parts.append(f"[exit {r['exit_code']}]")
        if r["files"]:
            parts.append("[files] " + ", ".join(r["files"]))
        return "\n".join(parts)[-4000:]
    import tempfile
    fd, path = tempfile.mkstemp(suffix=NB_EXT[lang])
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        code, out, err, timed_out = _run_group(NB_CMD[lang] + [path], timeout,
                                               cwd=os.path.expanduser("~"))
        if timed_out:
            return f"timed out after {timeout}s and was stopped"
        return (out + err)[-4000:] + f"\n[exit {code}]"
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
@register_handler("list_library")
def handle_list_library(args, d):
    L = W.library_list(_sid(d))
    return "\n".join(f"{x['id']}  {x['name']}  ({x['size']} bytes)" for x in L) or "library is empty"


@register_handler("read_library")
def handle_read_library(args, d):
    x = W.library_load(_sid(d), str(args.get("id") or ""))
    return x["text"][:12000] if x else "error: no such file"


@register_handler("save_to_library")
def handle_save_to_library(args, d):
    try:
        return f"saved as library:{W.library_save(_sid(d), args.get('name', ''), args.get('content', ''))}"
    except ValueError as e:
        return f"error: {e}"


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
@register_handler("remember")
def handle_remember(args, d):
    return C.mem_add(args.get("fact"), args.get("category") or "general", "agent")


@register_handler("update_memory")
def handle_update_memory(args, d):
    return C.mem_update(str(args.get("id") or ""), args.get("fact"))


@register_handler("search_memory")
def handle_search_memory(args, d):
    return C.mem_search(args.get("query"))


@register_handler("forget")
def handle_forget(args, d):
    return C.mem_forget(str(args.get("id") or ""))

@register_handler("memory_list")
def handle_memory_list(args, d):
    return "\n".join(C.mem_areas())

@register_handler("memory_read")
def handle_memory_read(args, d):
    try: return C.mem_area_read(args.get("area"))[:12000] or "(empty memory area)"
    except ValueError as e: return "error: " + str(e)

@register_handler("memory_write")
def handle_memory_write(args, d):
    try: return C.mem_area_write(args.get("area"), args.get("content"), str(args.get("append") or "").lower() == "true")
    except ValueError as e: return "error: " + str(e)


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
@register_handler("ui_get")
def handle_ui_get(args, d):
    return json.dumps({"tokens": C.ui_theme(), "custom_css": C.ui_custom_css()})[:8000]


@register_handler("ui_set_color")
def handle_ui_set_color(args, d):
    return C.ui_set_color(args.get("token"), args.get("dark"), args.get("light"))


@register_handler("ui_set_css")
def handle_ui_set_css(args, d):
    return C.ui_set_css(args.get("css"), False)


@register_handler("ui_append_css")
def handle_ui_append_css(args, d):
    return C.ui_set_css(args.get("css"), True)


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _run_stoppable(fn, stop_event, poll=0.05):
    """Run fn() in a background thread; return its result, but notice a stop within `poll`
    seconds instead of waiting for fn's own timeout. web_search and render_page can otherwise
    run past a minute (chained provider fallbacks, a 25s Playwright goto) with no way to
    interrupt them — fetch_page already did this; this gives the other two the same escape
    hatch. The abandoned thread is left to finish on its own; its result is discarded.
    Raises ToolStopped. Any other exception from fn() is re-raised as-is."""
    if stop_event is None:
        return fn()
    box = {}
    def _worker():
        try:
            box["v"] = fn()
        except Exception as e:
            box["exc"] = e
    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    while t.is_alive():
        t.join(timeout=poll)
        if t.is_alive() and stop_event.is_set():
            raise ToolStopped("stopped by user")
    if "exc" in box:
        raise box["exc"]
    return box.get("v")


@register_handler("web_search")
def handle_web_search(args, d):
    stop_event = d.get("stop_event")
    hits = _run_stoppable(lambda: S.web_search(args.get("query", ""), int(args.get("count") or 6)), stop_event)
    if not hits:
        return "no results"
    sess = _sess(d)
    srcs = sess.setdefault("sources", []) if sess is not None else []
    seen = {x["url"] for x in srcs}
    for h in hits:
        if h["url"] in seen:
            continue
        seen.add(h["url"])
        srcs.append({"n": len(srcs) + 1, "title": h["title"], "url": h["url"], "snippet": h["snippet"]})
    out = []
    for i, h in enumerate(hits):
        num = next((x["n"] for x in srcs if x["url"] == h["url"]), i + 1)
        out.append(f"[{num}] {h['title']}\n{h['url']}\n{h['snippet']}".strip())
    return "\n\n".join(out)


@register_handler("fetch_page")
def handle_fetch_page(args, d):
    url = str(args.get("url") or args.get("path") or "").strip()
    if not url:
        return "error: fetch_page needs 'url' (or a local path)"
    if "://" not in url:
        p = os.path.expanduser(url)
        if not os.path.isabs(p):
            p = os.path.join(_workspace(d) or os.getcwd(), p)
        url = "file://" + os.path.abspath(p)
    shot = args.get("screenshot")
    screenshot_path = None
    if shot:
        sid = _sid(d)
        ws = C.ensure_workspace(sid) if sid else (_workspace(d) or os.getcwd())
        if isinstance(shot, str) and shot.lower() not in ("1", "true", "yes", "on"):
            name = os.path.basename(shot) or "page.png"
        else:
            name = "screenshot-" + uuid.uuid4().hex[:8] + ".png"
        if not name.lower().endswith(".png"):
            name += ".png"
        screenshot_path = os.path.join(ws, name)
    stop_event = d.get("stop_event")
    def _do_fetch():
        if screenshot_path:
            try:
                return S.fetch_page_playwright(url, screenshot_path=screenshot_path)
            except Exception:
                doc = S.fetch_page(url)
                doc["screenshot"] = ""
                doc["note"] = "screenshot requested but playwright render failed; returned fallback text"
                return doc
        return S.fetch_page(url)
    try:
        doc = _run_stoppable(_do_fetch, stop_event) or {}
    except ToolStopped:
        raise
    except Exception as e:
        return f"error: fetch_page failed: {e}"
    sess = _sess(d)
    if sess is not None:
        srcs = sess.setdefault("sources", [])
        if not any(x["url"] == doc["url"] for x in srcs):
            srcs.append({"n": len(srcs) + 1, "title": doc["title"] or doc["url"],
                         "url": doc["url"], "snippet": ""})
    head = f"# {doc.get('title') or doc.get('url','')}\n{doc.get('url','')}\nbackend: {doc.get('backend','')}"
    if doc.get("screenshot"):
        head += f"\nscreenshot: {doc['screenshot']}"
    if doc.get("note"):
        head += f"\nnote: {doc['note']}"
    return head + "\n\n" + str(doc.get("text", ""))


@register_handler("render_page")
def handle_render_page(args, d):
    sid = _sid(d)
    ws = C.ensure_workspace(sid) if sid else (_workspace(d) or os.getcwd())
    url = args.get("url")
    html = args.get("html")
    width = int(args.get("width") or 1280)
    height = int(args.get("height") or 800)
    full_page = str(args.get("full_page") or "").lower() in ("1", "true", "yes", "on")
    try:
        wait_ms = int(args.get("wait_ms") or 1000)
    except (TypeError, ValueError):
        wait_ms = 1000
    name = args.get("filename")
    if isinstance(name, str) and name.strip() and name.lower() not in ("1", "true", "yes", "on"):
        shot_name = os.path.basename(name)
    else:
        shot_name = "render-" + uuid.uuid4().hex[:8] + ".jpg"
    if not shot_name.lower().endswith((".jpg", ".jpeg", ".png")):
        shot_name += ".jpg"
    shot_path = os.path.join(ws, shot_name)
    stop_event = d.get("stop_event")
    try:
        doc = _run_stoppable(lambda: RN.render_page_playwright(
            url=url, html=html, width=width, height=height,
            full_page=full_page, wait_ms=wait_ms, screenshot_path=shot_path), stop_event)
    except ToolStopped:
        raise
    except Exception as e:
        return "error: render_page failed: " + str(e)
    lines = [f"# render: {doc.get('url') or url or '(inline html)'}"]
    if doc.get("errors"):
        lines.append("\nPAGE ERRORS:")
        for e in doc["errors"]:
            lines.append("  - " + str(e))
    console = doc.get("console") or []
    if console:
        lines.append("\nCONSOLE (" + str(len(console)) + "):")
        for c in console[:60]:
            lines.append("  [" + str(c.get("type", "log")) + "] " + str(c.get("text", "")))
    text = (doc.get("text") or "").strip()
    if text:
        lines.append("\nVISIBLE TEXT (truncated):")
        lines.append(text[:6000])
    return "\n".join(lines)


@register_handler("knowledge_search")
def handle_knowledge_search(args, d):
    hits = kb_search(args.get("query", ""), args.get("collection", ""))
    return "\n\n".join(f"[{i+1}] {x['source']} (collection: {x['collection']})\n{x['body']}"
                       for i, x in enumerate(hits)) or "No matching passages in the local knowledge base."


@register_handler("current_time")
def handle_current_time(args, d):
    return datetime.datetime.now().isoformat()


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------

def _create_jwt_for_calendar(service_account_key):
    """Create a signed JWT for Google service account authentication."""
    import base64, json, hashlib, hmac, time
    
    header = {"alg": "RS256", "typ": "JWT"}
    
    now = int(time.time())
    payload = {
        "iss": service_account_key["client_email"],
        "scope": "https://www.googleapis.com/auth/calendar.readonly",
        "aud": "https://oauth2.googleapis.com/token",
        "exp": now + 3600,
        "iat": now
    }
    
    header_b64 = base64.urlsafe_b64encode(json.dumps(header).encode()).rstrip(b'=')
    payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b'=')
    
    import subprocess
    message = header_b64 + b'.' + payload_b64
    
    try:
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", "/dev/stdin"],
            input=service_account_key["private_key"].encode(),
            capture_output=True,
            text=False,
            timeout=5
        )
        if result.returncode != 0:
            return None
        
        from base64 import urlsafe_b64encode
        
        key_file = "/tmp/jwt_key_temp"
        with open(key_file, 'w') as f:
            f.write(service_account_key["private_key"])
        
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_file],
            input=message,
            capture_output=True,
            timeout=5
        )
        os.remove(key_file)
        
        if result.returncode != 0:
            return None
            
        signature_b64 = base64.urlsafe_b64encode(result.stdout).rstrip(b'=')
        jwt = (header_b64 + b'.' + payload_b64 + b'.' + signature_b64).decode()
        return jwt
    except Exception as e:
        return None


def _get_calendar_access_token(service_account_key):
    """Exchange JWT for access token."""
    jwt = _create_jwt_for_calendar(service_account_key)
    if not jwt:
        return None
    
    data = urllib.parse.urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": jwt
    }).encode()
    
    try:
        req = urllib.request.Request(
            "https://oauth2.googleapis.com/token",
            data=data,
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read())
            return result.get("access_token")
    except Exception as e:
        return None


@register_handler("get_calendar_events")
def handle_get_calendar_events(args, d):
    """Fetch upcoming calendar events using the firebase service account."""
    days = int(args.get("days", "7"))
    days = min(max(1, days), 90)
    
    try:
        sa_path = None
        for path in ["firebase-sa.json", "../firebase-sa.json", os.path.expanduser("~/web ui/firebase-sa.json")]:
            if os.path.exists(path):
                sa_path = path
                break
        
        if not sa_path:
            return "error: firebase-sa.json not found"
        
        with open(sa_path) as f:
            sa_key = json.load(f)
    except Exception as e:
        return f"error: could not load firebase service account credentials: {str(e)}"
    
    access_token = _get_calendar_access_token(sa_key)
    if not access_token:
        return "error: could not obtain access token for calendar api"
    
    calendar_id = "ekqk1nbdusr1baon1ic42oeeik@group.calendar.google.com"
    
    now = datetime.datetime.utcnow()
    start_time = now.isoformat() + "Z"
    end_time = (now + datetime.timedelta(days=days)).isoformat() + "Z"
    
    try:
        url = f"https://www.googleapis.com/calendar/v3/calendars/{urllib.parse.quote(calendar_id)}/events?timeMin={urllib.parse.quote(start_time)}&timeMax={urllib.parse.quote(end_time)}&singleEvents=true&orderBy=startTime&maxResults=50"
        
        req = urllib.request.Request(url)
        req.add_header("Authorization", f"Bearer {access_token}")
        
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read())
    except Exception as e:
        return f"error: failed to fetch calendar events: {str(e)}"
    
    events = result.get("items", [])
    if not events:
        return f"no formula 1 events scheduled for the next {days} days"
    
    output = f"upcoming formula 1 events (next {days} days):\n\n"
    for event in events:
        title = event.get("summary", "(no title)")
        start = event.get("start", {})
        end = event.get("end", {})
        
        start_time = start.get("dateTime") or start.get("date", "")
        end_time = end.get("dateTime") or end.get("date", "")
        
        try:
            if "T" in start_time:
                start_dt = datetime.datetime.fromisoformat(start_time.replace("Z", "+00:00"))
                start_str = start_dt.strftime("%a %b %d, %I:%M %p")
            else:
                start_str = f"{start_time} (all day)"
        except (ValueError, TypeError):
            start_str = start_time
        
        description = event.get("description", "")
        desc_preview = (description[:100] + "...") if len(description) > 100 else description
        
        output += f"• {title}\n  {start_str}\n"
        if desc_preview:
            output += f"  {desc_preview}\n"
        output += "\n"
    
    return output
def _plan_steps(raw):
    """Accept a JSON array or a newline separated list of steps."""
    raw = str(raw or "").strip()
    if not raw:
        return []
    if raw.startswith("["):
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                return [str(x).strip()[:120] for x in arr if str(x).strip()][:12]
        except ValueError:
            pass
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        line = re.sub(r"^\[[ xX~]\]\s*", "", line)
        line = re.sub(r"^[-*\u2022]\s*", "", line)
        line = re.sub(r"^\d+[.)]\s*", "", line)
        line = line.strip()
        if line:
            out.append(line[:120])
    return out[:12]


def _plan_current(raw, steps):
    """Which step we are on: a number, or the text of a step."""
    raw = str(raw or "").strip()
    if not raw:
        return 0
    m = re.search(r"\d+", raw)
    if m:
        n = int(m.group(0))
        return n if 1 <= n <= len(steps) else 0
    low = raw.lower()
    for i, s in enumerate(steps):
        if low in s.lower() or (len(s) > 3 and s.lower() in low):
            return i + 1
    return 0


@register_handler("update_plan")
def handle_update_plan(args, d):
    """Publish the plan the user sees as a progress slider."""
    sess = _sess(d)
    steps = _plan_steps(args.get("steps"))
    if not steps:
        return "error: give the plan steps, one per line"
    current = _plan_current(args.get("current"), steps)
    status = str(args.get("status") or "").strip().lower() or "in_progress"
    if status not in ("in_progress", "done", "blocked"):
        status = "in_progress"
    if status == "done":
        current = len(steps)
    note = str(args.get("note") or "")[:200]
    plan = {"steps": steps, "current": current, "status": status, "note": note, "updated": C.ms()}
    if sess is not None:
        sess["plan"] = plan
        try:
            sess["todos"] = _todos_from_plan(plan)
        except Exception:
            pass
    _emit(d, {"t": "plan", **plan})
    where = f"step {current} of {len(steps)}" if current else "not started yet"
    out = f"plan updated — {where}" + (f": {note}" if note else "")
    if status == "done":
        return out + " — all steps finished"
    if current < len(steps):
        out += f"; next: step {current + 1}, {steps[current]}"
    return out


@register_handler("rename_chat")
def handle_rename_chat(args, d):
    sess = _sess(d)
    if sess is None:
        return "no chat to rename"
    if sess.get("auto_titled"):
        return "this chat was already named"
    t = re.sub(r"\s+", " ", str(args.get("title") or "")).strip().strip("\"'").rstrip(".!?")[:60].strip()
    if not t:
        return "empty title, chat not renamed"
    sess["title"] = t
    sess["auto_titled"] = True
    return "chat renamed to: " + t


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def kb_init():
    import sqlite3
    db = sqlite3.connect(C.KB_DB)
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(collection UNINDEXED, source UNINDEXED, body, tokenize='unicode61')")
    db.commit()
    db.close()


def kb_add(name, text, collection="default"):
    import sqlite3
    text = str(text or "")[:2_000_000]
    name = str(name or "document")[:200]
    parts = [text[i:i + 1800] for i in range(0, len(text), 1400)] or [""]
    db = sqlite3.connect(C.KB_DB)
    db.executemany("INSERT INTO chunks(collection,source,body) VALUES(?,?,?)",
                   [(collection[:80], name, x) for x in parts])
    db.commit()
    db.close()
    return len(parts)


def kb_search(q, collection=""):
    import sqlite3
    q = str(q or "").strip()[:300]
    if not q:
        return []
    terms = re.findall(r"[\w-]+", q)
    if not terms:
        return []
    expr = " OR ".join('"' + t.replace('"', '') + '"' for t in terms[:12])
    db = sqlite3.connect(C.KB_DB)
    db.row_factory = sqlite3.Row
    try:
        if collection:
            rows = db.execute("SELECT collection,source,body,bm25(chunks) score FROM chunks WHERE chunks MATCH ? AND collection=? ORDER BY score LIMIT 8", (expr, collection)).fetchall()
        else:
            rows = db.execute("SELECT collection,source,body,bm25(chunks) score FROM chunks WHERE chunks MATCH ? ORDER BY score LIMIT 8", (expr,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    db.close()
    return [dict(x) for x in rows]


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def call_connector(slug, payload):
    fd = feature_data()
    x = next((z for z in fd["connectors"]
              if connector_slug(z.get("name", "")) == slug and z.get("enabled")), None)
    if not x or not valid_connector_url(x.get("url", "")):
        return "error: connector is unavailable or has an invalid HTTPS URL"
    raw = str(payload or "{}")
    try:
        data = json.loads(raw)
    except Exception:
        return "error: payload must be valid JSON"
    body = json.dumps(data).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = str(x.get("token") or "")
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(x["url"], data=body, headers=headers,
                                 method=str(x.get("method") or "POST").upper())
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            return "HTTP " + str(response.status) + "\n" + response.read(8000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return "HTTP " + str(e.code) + "\n" + e.read(8000).decode("utf-8", "replace")
    except Exception as e:
        return f"error: {e}"


def call_mcp(name, args):
    mcpid, toolname = name[4:].split("__", 1)
    sidpart = mcpid
    server = next((x for x in feature_data().get("mcp_servers", [])
                   if str(x.get("id", ""))[:8] == sidpart and x.get("enabled")), None)
    if not server:
        return "error: MCP server disabled or missing"
    try:
        result = mcp_rpc(server, "tools/call", {"name": toolname, "arguments": args}, timeout=60)
    except Exception as e:
        return f"error: MCP tool {toolname} failed: {str(e)[:500]}"
    if result.get("isError"):
        return "error: " + json.dumps(result.get("content", result), ensure_ascii=False)[:2000]
    return json.dumps(result.get("content", result), ensure_ascii=False)[:8000]


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
_TODO_STATUSES = ("pending", "in_progress", "completed")

def _todos_to_plan(todos):
    steps = [t["content"] for t in todos]
    cur = 0
    for i, t in enumerate(todos, 1):
        if t["status"] == "in_progress":
            cur = i
            break
    if cur == 0 and todos and all(t["status"] == "completed" for t in todos):
        cur = len(todos)
    status = "done" if todos and all(t["status"] == "completed" for t in todos) else "in_progress"
    return {"steps": steps, "current": cur, "status": status, "note": "", "updated": C.ms()}

def _todos_from_plan(plan):
    steps = plan.get("steps") or []
    cur = int(plan.get("current") or 0)
    out = []
    for i, s in enumerate(steps, 1):
        if i < cur or plan.get("status") == "done":
            st = "completed"
        elif i == cur:
            st = "in_progress"
        else:
            st = "pending"
        out.append({"content": str(s), "status": st, "priority": "medium"})
    return out

@register_handler("todo_write")
def handle_todo_write(args, d):
    sess = _sess(d)
    todos = args.get("todos")
    if isinstance(todos, str):
        try:
            todos = json.loads(todos)
        except ValueError:
            return "error: todos must be a JSON array of {content, status} objects."
    if not isinstance(todos, list) or not todos:
        return "error: todo_write needs a non-empty todos list - the FULL list, not a delta."
    norm = []
    for i, t in enumerate(todos, 1):
        if not isinstance(t, dict) or not str(t.get("content") or "").strip():
            return "error: todo %d needs content." % i
        st = str(t.get("status") or "pending").lower()
        if st not in _TODO_STATUSES:
            return "error: todo %d status must be one of pending/in_progress/completed, got %r." % (i, st)
        pri = str(t.get("priority") or "medium").lower()
        if pri not in ("high", "medium", "low"):
            pri = "medium"
        norm.append({"content": str(t["content"]).strip()[:200], "status": st, "priority": pri})
    if len([t for t in norm if t["status"] == "in_progress"]) > 1:
        return "error: exactly ONE todo may be in_progress at a time."
    if sess is not None:
        sess["todos"] = norm
        sess["plan"] = _todos_to_plan(norm)
    try:
        _emit(d, {"t": "plan", **_todos_to_plan(norm)})
    except Exception:
        pass
    lines = []
    for i, t in enumerate(norm, 1):
        mark = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}[t["status"]]
        lines.append("%s %d. %s (%s)" % (mark, i, t["content"], t["priority"]))
    return "Todo list updated:\n" + "\n".join(lines)

@register_handler("load_skill")
def handle_load_skill(args, d):
    name = str(args.get("skill") or "").strip().lower()
    if not name:
        return "error: load_skill needs skill - the skill name from the SKILLS list."
    skills = [x for x in feature_data().get("skills", []) if isinstance(x, dict)]
    for x in skills:
        if str(x.get("name", "")).strip().lower() == name:
            if not x.get("enabled", True):
                return "error: skill %s is disabled." % x.get("name")
            instr = str(x.get("instructions") or "").strip()
            if not instr:
                return "error: skill %s has no instructions." % x.get("name")
            return "Skill: %s\n\n%s" % (x.get("name"), instr[:12000])
    avail = ", ".join(str(x.get("name")) for x in skills if x.get("name")) or "(none)"
    return "error: no skill named %r. Available skills: %s" % (name, avail)

_TASK_TOOLS = {"glob", "grep", "read_file", "list_dir", "web_search", "fetch_page", "search_files"}

@register_handler("task")
def handle_task(args, d):
    desc = str(args.get("description") or "").strip()
    prompt = str(args.get("prompt") or "").strip()
    stype = str(args.get("subagent_type") or "General").strip().capitalize()
    if stype not in ("Explore", "Plan", "General"):
        stype = "General"
    if not prompt:
        return "error: task needs prompt - the full task for the subagent."
    be = getattr(P._TL, "task_be", None)
    bcfg = getattr(P._TL, "task_bcfg", None)
    if be and bcfg and bcfg.get("model"):
        be, bcfg = str(be), dict(bcfg)
    else:
        cfg = _ctx(d).get("cfg") or P.cfg()
        be = str(cfg.get("backend") or "openai")
        bcfg = dict(cfg.get(be) or {})
    if not bcfg.get("model"):
        return "error: no model configured for the subagent."
    system = ("You are a %s subagent. You have ONLY read-only tools: glob, grep, read_file, list_dir, web_search, fetch_page. Never write, edit, or run code. Work efficiently: batch independent searches in one turn, read only the files you need, stop when you have the answer. Return a CONCISE summary (under 3000 chars) with file:line references for every claim. Do NOT paste full file contents." % stype)
    msgs = [{"role": "user", "content": prompt}]
    for _ in range(6):
        try:
            txt_out, calls = P.call(be, bcfg, system, msgs, lambda o: None, use_tools=True)
        except Exception as e:
            return "error: subagent model call failed: %s" % e
        msgs.append({"role": "assistant", "content": txt_out or "", "calls": calls or []})
        if not calls:
            break
        for k in calls or []:
            nm = k.get("name")
            if nm not in _TASK_TOOLS:
                msgs.append({"role": "tool", "id": k.get("id"), "name": nm, "content": "error: subagents may only use read-only tools. %s is not allowed." % nm, "denied": True})
                continue
            try:
                out = run_tool(nm, k.get("args") or {}, d)
            except Exception as e:
                out = "error: %s failed: %s" % (nm, e)
            msgs.append({"role": "tool", "id": k.get("id"), "name": nm, "content": str(out)[:3000], "denied": False})
    else:
        msgs.append({"role": "user", "internal": True, "content": "Subagent step limit reached. Write your final summary now from what you have."})
        try:
            txt_out, _ = P.call(be, bcfg, system, msgs, lambda o: None, use_tools=False)
            msgs.append({"role": "assistant", "content": txt_out or ""})
        except Exception:
            pass
    final = ""
    for m in reversed(msgs):
        if m.get("role") == "assistant" and (m.get("content") or "").strip():
            final = str(m.get("content") or "").strip()
            break
    if not final:
        return "error: subagent returned no summary."
    return "Subagent result (%s - %s):\n%s" % (stype, desc or "task", final[:4000])

@register_handler("ask_user")
def _ask_user(args, d):
    return "error: the questionnaire is shown by the chat loop; it cannot run as a tool"


def run_tool(name, args, d):
    """Run any tool by name, including connector_/mcp_ tools."""
    if name.startswith("connector_"):
        return call_connector(name[len("connector_"):], args.get("payload", "{}"))
    if name.startswith("mcp_"):
        return call_mcp(name, args)
    if name == "bash" and not str(args.get("description") or "").strip():
        cmd = str(args.get("command") or "").strip()
        args = {**args, "description": ("Run: " + cmd)[:60] if cmd else "Run shell command"}
    if name == "task" and not str(args.get("description") or "").strip():
        p = str(args.get("prompt") or "").strip()
        args = {**args, "description": ("Explore: " + p)[:60] if p else "Subagent task"}
    return execute_tool(name, args, d)


kb_init()
