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
import copy, datetime, json, math, os, queue, re, shlex, shutil, signal, subprocess, sys, threading, time, urllib.request, urllib.error, uuid
from urllib.parse import urlparse

from backend import config as C
from backend import desktop as DT
from backend import providers as P
from backend import pyexec
from backend import render as RN
from backend import patcher as PA
from backend import search as S
from backend import touchpoint as TP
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
        n = int(float(ctx or 0))
    except (TypeError, ValueError, OverflowError):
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
    if want == "integer":
        if isinstance(value, bool):
            return value, False
        if isinstance(value, float) and value.is_integer():
            return int(value), True
        if isinstance(value, str):
            try:
                return int(value.strip()), True
            except ValueError:
                try:
                    f = float(value.strip())
                    return (int(f), True) if f.is_integer() else (value, False)
                except ValueError:
                    return value, False
    if want == "number":
        if isinstance(value, bool):
            return value, False
        if isinstance(value, str):
            try:
                f = float(value.strip())
                return (f, True) if math.isfinite(f) else (value, False)
            except ValueError:
                return value, False
    if want == "boolean" and isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True, True
        if low in ("false", "0", "no", "off"):
            return False, True
        return value, False
    if want in ("array", "object") and isinstance(value, str) and value.strip()[:1] in "[{":
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list if want == "array" else dict):
                return parsed, True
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
    params = (tool or {}).get("parameters") if isinstance(tool, dict) else None
    props = params.get("properties") if isinstance(params, dict) else None
    if isinstance(props, dict):
        for key, spec in props.items():
            if key in out and out[key] is not None and isinstance(spec, dict):
                out[key], _ = _coerce_scalar(out[key], spec.get("type"))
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
    return out, None


def T(n, d, p, w=False, opt=()):
    """String-typed tool. Optional args are declared too: a property the
    schema never mentions is one strict providers reject the call for."""
    props = {k: dict(v) if isinstance(v, dict) else {"type": "string"}
             for k, v in (p or {}).items()}
    for k in opt:
        props.setdefault(k, {"type": "string"})
    return {"name": n, "description": d, "write": w,
            "parameters": {"type": "object", "properties": props,
                           "required": [k for k in props if k not in opt]}}


def TS(n, d, props, required=(), w=False):
    """Typed tool: props are full JSON schemas (type, enum, bounds, descriptions), not just strings."""
    return {"name": n, "description": d, "write": w,
            "parameters": {"type": "object", "properties": copy.deepcopy(props),
                           "required": list(required)}}


_INT = lambda desc, lo=None, hi=None: {k: v for k, v in {"type": "integer", "description": desc,
                                                       "minimum": lo, "maximum": hi}.items() if v is not None}
_STR = lambda desc: {"type": "string", "description": desc}
_BOOL = lambda desc: {"type": "boolean", "description": desc}

TOOLS = [
    T("current_time", "Get the current date, time, weekday, timezone and year from the user's PC clock. Always live. Call it if you need the exact date again in a long session, or to confirm how much time has passed.", {}),
    TS("read_file", "Read a file with line numbers. Use offset and limit to page through large files. Returns line-numbered content, so edits can match it exactly.", {"path": _STR("File path, absolute or relative to the workspace."), "offset": _INT("1-based line to start from.", 1), "limit": _INT("Maximum number of lines to return.", 1, 2000)}, ["path"]),
    TS("list_dir", "List the entries of one directory (names, marked as dir or file). Use it to see what is in a folder; use glob to find files by pattern.", {"path": _STR("Directory to list: an absolute path, or one starting with ~/ or relative to the workspace. Use the real path, never a placeholder.")}, ["path"]),
    TS("grep", "Search file CONTENTS for a regex. Returns file:line:content. Use it to find where a function, string or TODO appears.", {"pattern": _STR("Regular expression to search for."), "path": _STR("Directory or file to search in. Defaults to the workspace."), "include": _STR("Only search files matching this glob, for example *.py."), "context": _INT("Lines of context to show before and after each match.", 0, 10), "head_limit": _INT("Maximum number of matching lines to return.", 1, 500)}, ["pattern"]),
    T("search_files", "Deprecated alias for grep. Use grep instead.", {"pattern": S_, "dir": S_}, opt=("dir",)),
    TS("glob", "Find FILES by glob pattern, for example **/*.py or src/**/*.ts. Returns matching paths, sorted. Use it to discover files instead of guessing paths.", {"pattern": _STR("Glob pattern to match file paths against."), "path": _STR("Directory to search in. Defaults to the workspace.")}, ["pattern"]),
    T("remember", "Save one durable fact about the user to memory. Use for stable preferences, profile details, ongoing projects and corrections. Do not save passing details or secrets. Duplicates are ignored.", {"fact": S_, "category": S_}, opt=("category",)),
    T("update_memory", "Correct or replace an existing memory by id when a fact has changed", {"id": S_, "fact": S_}),
    T("search_memory", "Search all saved memories by keyword. Use it when the memory you need is not in the list you were given.", {"query": S_}),
    T("forget", "Delete a memory by id", {"id": S_}),
    T("memory_list", "List the named markdown memory areas available to the assistant", {}),
    T("memory_read", "Read one markdown memory area", {"area": S_}),
    T("memory_write", "Replace or append to a markdown memory area. Use append=true to preserve existing notes.", {"area": S_, "content": S_}, True, opt=("append",)),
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
       "The source is piped straight into `python3 -` on stdin — no file is written to disk, so the workspace never fills with burner .py scripts. "
       "Give the complete source in 'code' and, optionally, a 'filename' to name the script (it is kept as a notebook cell and can be re-run later). "
       "You can also pass 'commands' — shell commands to run right after the script, separated by newlines or as a JSON array — so ONE call can check many files and run many commands. "
       "Put everything the task needs in a single script instead of one call per file or per command. "
       "The result comes back as a readable report: one section per step with its exit code, how long it took and its output, then the files that changed. That report is your result — read it instead of guessing. "
       "Scripts that only touch paths inside the workspace run straight away, and in auto mode they run without asking at all.", {"code": S_, "filename": S_, "commands": S_}, True, opt=("code", "filename", "commands")),
    T("list_library", "List files in the user's Library (saved reference files)", {}),
    T("read_library", "Read a Library file by id", {"id": S_}),
    T("save_to_library", "Save a text file into the user's Library. Use when the user asks you to save or keep something, or when you finish a document or file they will want to reuse. Returns the new library id.", {"name": S_, "content": S_}, True),
    T("nb_list", "List the cells in this chat's notebook: id, type, language and a preview.", {}),
    T("nb_write", "Create or update a notebook cell. Leave id empty to add a new cell. type is code or note; lang is python, node or bash for code. Put the full source in src. Use the notebook for code the user will run or iterate on, and for notes they should keep alongside it.", {"id": S_, "type": S_, "lang": S_, "src": S_, "name": S_}, True, opt=("id", "type", "lang", "src", "name")),
    T("nb_run", "Run a code cell in the notebook and return its output. Python cells run inside the chat's workspace, exactly like run_python. Only run code the user has asked to run or is clearly expecting to run.", {"id": S_}, True),
    T("nb_delete", "Delete a notebook cell by id.", {"id": S_}, True),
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
# --- Desktop tools ---
TOOLS.extend([
    T("desktop_state", "Get current desktop state: monitors, workspaces, open windows (class, title, geometry, workspace), and active window. Call this before any desktop interaction to know what is where.", {}),
    TS("desktop_focus", "Focus a window by class or address, or switch to a workspace. Use after desktop_state to target something specific.", {"target": _STR("Window class (e.g. 'helium'), 'address:0x…', or 'workspace:N'.")}, ["target"], w=True),
    TS("desktop_open", "Open an application by name. If it is already running, focus the existing window instead of launching a second instance.", {"app": _STR("Application name or .desktop basename (e.g. 'helium', 'kitty').")}, ["app"], w=True),
    TS("desktop_place_chat", "Float and pin the active terminal chat window in the top-right corner. Use only when the active window is the terminal running this chat.", {"width": _INT("Window width in pixels. Default 620.", 360, 3840), "height": _INT("Window height in pixels. Default 780.", 280, 2160), "margin": _INT("Screen-edge margin in pixels. Default 24.", 0, 300)}, [], w=True),
    TS("desktop_screenshot", "Take a screenshot of the desktop. Returns a downscaled PNG the model can see. Use after focusing the target window.", {"monitor": _STR("Monitor name like 'eDP-1', or empty for all."), "max_width": _INT("Max width in pixels to downscale to. Default 800.", 256, 3840)}, []),
    TS("desktop_click", "Click at screen coordinates. Requires prior desktop_screenshot to know where to click.", {"x": _INT("X coordinate in pixels."), "y": _INT("Y coordinate in pixels."), "button": _STR("'left', 'right', or 'middle'. Default 'left'.")}, ["x", "y"], w=True),
    TS("desktop_type", "Type text into the focused window using synthetic keyboard input. The target window must already be focused.", {"text": _STR("Text to type.")}, ["text"], w=True),
    TS("desktop_key", "Press a key or key combination (e.g. 'Return', 'ctrl+c', 'super+v').", {"keys": _STR("Key name or combo, evdev-style.")}, ["keys"], w=True),
    TS("desktop_move_cursor", "Move the mouse cursor to screen coordinates without clicking.", {"x": _INT("X coordinate."), "y": _INT("Y coordinate.")}, ["x", "y"], w=True),
    TS("desktop_scroll", "Scroll at the current cursor position.", {"direction": _STR("'up' or 'down'."), "amount": _INT("Number of scroll clicks. Default 3.", 1, 50)}, ["direction"], w=True),
])

# --- Git tools ---
TOOLS.extend([
    TS("git", "Read-only git in the chat workspace (or a repo path). Subcommands: status, diff, log, show, blame, branch, tag, remote. Use it to see what branch you are on and what changed before editing.", {"subcommand": _STR("status, diff, log, show, blame, branch, tag or remote."), "args": _STR("Extra arguments, e.g. '--stat' or 'HEAD~3..HEAD'. No shell."), "path": _STR("Repo directory. Defaults to the workspace.")}, ["subcommand"]),
    TS("git_write", "Write git in the chat workspace: add, commit, checkout, switch, restore, stash. Asks for approval like other write tools.", {"subcommand": _STR("add, commit, checkout, switch, restore or stash."), "args": _STR("Extra arguments, e.g. '. -m \"message\"'."), "path": _STR("Repo directory. Defaults to the workspace.")}, ["subcommand"], w=True),
])

TOOLS.append(ASK_TOOL)
TOOL_NAMES = {t["name"] for t in TOOLS}

GUARDED_TOOLS = {"run_python", "desktop_click", "desktop_type", "desktop_key", "desktop_scroll", "desktop_move_cursor"}

PLUGIN_GROUPS = {
    "web": {"label": "Web tools", "tools": {"web_search", "fetch_page", "render_page"}},
    "memory": {"label": "Memory tools", "tools": {"remember", "update_memory", "search_memory", "forget", "memory_list", "memory_read", "memory_write"}},
    "filesystem": {"label": "Computer files", "tools": {"read_file", "list_dir", "search_files", "grep", "glob", "edit", "multi_edit", "bash", "bash_output", "task", "todo_write", "load_skill", "write_file", "apply_patch", "run_shell", "run_python"}},
    "library": {"label": "Library", "tools": {"list_library", "read_library", "save_to_library"}},
    "knowledge": {"label": "Knowledge bases", "tools": {"knowledge_search"}},
    "notebook": {"label": "Notebook", "tools": {"nb_list", "nb_write", "nb_run", "nb_delete"}},
    "desktop": {"label": "Desktop control", "tools": {"desktop_state", "desktop_focus", "desktop_open", "desktop_place_chat", "desktop_screenshot", "desktop_click", "desktop_type", "desktop_key", "desktop_move_cursor", "desktop_scroll"}},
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
FILE_TOOLS = {"read_file", "list_dir", "grep", "glob", "search_files", "edit",
              "multi_edit", "write_file", "apply_patch", "fetch_page", "render_page"}
_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)
_PATCH_MOVE_RE = re.compile(r"^\*\*\* Move to: (.+)$", re.M)


def _outside_workspace(name, args, d):
    """The first path a file tool would reach outside this chat's workspace, or None.
    Only applies while Non-workspace access is off (Permissions & safety in /settings)."""
    args = args if isinstance(args, dict) else {}
    try:
        cfg = _ctx(d).get("cfg") or P.cfg()
    except Exception:
        return None
    if not isinstance(cfg, dict) or cfg.get("non_workspace_access", True) is not False:
        return None
    ws = os.path.realpath(_workspace(d))
    raws = []
    if name in ("fetch_page", "render_page"):
        url = str(args.get("url") or "").strip()
        if url and "://" not in url:
            raws.append(url)
        elif url.lower().startswith("file://"):
            raws.append(url[7:])
    else:
        raws = [str(args.get(k) or "") for k in FILE_ARG_KEYS]
    if name == "apply_patch":
        patch = str(args.get("patch") or "")
        raws += _PATCH_FILE_RE.findall(patch) + _PATCH_MOVE_RE.findall(patch)
    if name == "glob":
        pattern = str(args.get("pattern") or "")
        if os.path.isabs(_expand(pattern)) or ".." in pattern.replace("\\", "/").split("/"):
            raws.append(pattern.split("*")[0] or pattern)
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


_SECRET_ENV = re.compile(r"(?i)(api[_-]?key|access[_-]?token|secret|password|passwd|"
                         r"private[_-]?key|auth[_-]?token|bearer)")


def _child_env():
    """Environment for model-run commands: the user's, minus credentials.
    A shell command has no business inheriting the backend's provider keys."""
    return {k: v for k, v in os.environ.items()
            if not _SECRET_ENV.search(k)
            and k not in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
                          "LOCAL_API_KEY")}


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
    os.makedirs(ws, exist_ok=True)
    inner = cmd if isinstance(cmd, str) else " ".join(shlex.quote(str(x)) for x in cmd)
    argv = [bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--bind", ws, ws, "--chdir", cwd or ws, "--die-with-parent",
            "--unshare-pid", "--", "/bin/sh", "-c", inner]
    return argv, False


def execute_tool(name, args, d):
    if not isinstance(args, dict):
        args = {}
    handler = TOOL_HANDLERS.get(name)
    if not handler:
        return f"unknown tool: {name}"
    if name in TP.ALL_TOOLS:
        # desktop control: refused unless this chat holds a live /tpt grant for it
        ok, why = TP.check(str(d.get("sid") or ""), name, args)
        if not ok:
            return f"error: {why}"
    if name in FILE_TOOLS:
        outside = _outside_workspace(name, args, d)
        if outside:
            return (f"error: {outside} is outside this chat's workspace folder, and non-workspace access is off. "
                    "Ask the user to turn it on under Permissions & safety in /settings, or work inside the workspace.")
    try:
        out = handler(args, d)
    except ToolStopped:
        raise
    except Exception as e:
        return f"error executing {name}: {str(e)[:500]}"
    return out if isinstance(out, str) else str(out)


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
_FEATURE_CACHE = {"ts": 0, "val": None}
_FEATURE_TTL = 5.0
_FEATURE_LOCK = threading.Lock()

def feature_data():
    now = time.monotonic()
    with _FEATURE_LOCK:
        if _FEATURE_CACHE["val"] is not None and now - _FEATURE_CACHE["ts"] < _FEATURE_TTL:
            return copy.deepcopy(_FEATURE_CACHE["val"])
    d = C.load(C.FEATURE_P, {})
    if not isinstance(d, dict):
        d = {}
    plugins = d.get("plugins") if isinstance(d.get("plugins"), dict) else {}
    out = {
        "skills": [x for x in d.get("skills", []) if isinstance(x, dict)][:100]
                  if isinstance(d.get("skills"), list) else [],
        "connectors": [x for x in d.get("connectors", []) if isinstance(x, dict)][:30]
                      if isinstance(d.get("connectors"), list) else [],
        "plugins": {k: bool(plugins.get(k, True)) for k in PLUGIN_GROUPS},
        "mcp_servers": [x for x in d.get("mcp_servers", []) if isinstance(x, dict)][:20]
                       if isinstance(d.get("mcp_servers"), list) else [],
    }
    with _FEATURE_LOCK:
        _FEATURE_CACHE["val"] = out
        _FEATURE_CACHE["ts"] = time.monotonic()
    return copy.deepcopy(out)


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


_LIVE_TOOLS_CACHE = {"by_key": {}}
_LIVE_TOOLS_TTL = 5.0
_LIVE_TOOLS_LOCK = threading.Lock()

def live_tools(tier=None):
    """Base tools filtered by plugins, plus connectors and MCP tools.

    Tier-aware: tier small -> only CORE_SET, with SHORT_DESCS (same tools,
    ~60% fewer tokens). Tier large/medium -> full list, full descriptions.
    Cache is keyed by tier AND the mode/flags that change the list, so a
    research turn never inherits a normal turn's tools (or the reverse)."""
    if tier is None:
        tier = getattr(P._TL, "model_tier", None) or "small"
    tier = str(tier).lower() if str(tier).lower() in ("small", "medium", "large") else "small"
    c = P.cfg()
    research = getattr(P._TL, "mode", None) == "research"
    fd = feature_data()
    enabled = fd["plugins"]
    key = (tier, research, bool(c.get("web_search", True)), bool(c.get("use_memory", True)),
           bool(c.get("use_notebook", True)),
           tuple(sorted(k for k, v in enabled.items() if not v)),
           len(fd["connectors"]), len(fd["mcp_servers"]))
    now = time.monotonic()
    with _LIVE_TOOLS_LOCK:
        ent = _LIVE_TOOLS_CACHE["by_key"].get(key)
        if ent is not None and now - ent[0] < _LIVE_TOOLS_TTL:
            return copy.deepcopy(ent[1])
    off = set()
    if research:
        off |= {"ask_user"}
    if not c.get("web_search", True) and not research:
        off |= {"web_search", "fetch_page"}
    if not c.get("use_memory", True):
        off |= {"remember", "update_memory", "search_memory", "forget",
                "memory_list", "memory_read", "memory_write"}
    if not c.get("use_notebook", True):
        off |= {"nb_list", "nb_write", "nb_run", "nb_delete"}
    for pid, group in PLUGIN_GROUPS.items():
        if not enabled.get(pid, True):
            off |= group["tools"]
    out = [copy.deepcopy(t) for t in TOOLS if t["name"] not in off]
    used = {t["name"] for t in out}
    for x in fd["connectors"]:
        name = str(x.get("name", "")).strip()
        slug = connector_slug(name)
        tool_name = "connector_" + slug
        if not x.get("enabled") or not name or tool_name in used \
                or not valid_connector_url(x.get("url", "")):
            continue
        used.add(tool_name)
        desc = (str(x.get("description") or ("Call the " + name + " connector"))[:500] +
                ". Send a JSON string in payload; the connector receives it as the request body.")
        out.append(T(tool_name, desc, {"payload": S_}, True))
    for server in fd.get("mcp_servers", []):
        if not server.get("enabled"):
            continue
        tools = server.get("tools") if isinstance(server.get("tools"), list) else []
        for tool in tools:
            if not isinstance(tool, dict) or tool.get("enabled", True) is False:
                continue
            nm = str(tool.get("name", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", nm):
                continue
            key_name = "mcp_" + str(server.get("id", ""))[:8] + "__" + nm[:48]
            if key_name in used:
                continue
            used.add(key_name)
            out.append({"name": key_name,
                        "description": ("MCP server " + str(server.get("name", "")) + ": " +
                                        str(tool.get("description", "")))[:1000],
                        "write": True,
                        "parameters": copy.deepcopy(tool["inputSchema"])
                        if isinstance(tool.get("inputSchema"), dict)
                        else {"type": "object", "properties": {}}})
    if tier == "small":
        out = [t for t in out if t["name"] in CORE_SET]
        for t in out:
            if t["name"] in SHORT_DESCS:
                t["description"] = SHORT_DESCS[t["name"]]
    with _LIVE_TOOLS_LOCK:
        _LIVE_TOOLS_CACHE["by_key"][key] = (time.monotonic(), out)
    return copy.deepcopy(out)


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to URLs that pass the same public-HTTPS check,
    so a connector cannot bounce the request onto the local network."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not valid_connector_url(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirect to a non-public URL refused",
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _checked_opener():
    return urllib.request.build_opener(_CheckedRedirect())


def mcp_rpc(server, method, params=None, timeout=25):
    """Call an MCP server and return the JSON-RPC *result* (raises RuntimeError on a protocol error).
    stdio servers get the initialize handshake first; the whole exchange is bounded by timeout."""
    if not isinstance(server, dict):
        raise ValueError("MCP server is not configured")
    params = params if isinstance(params, dict) else {}
    try:
        timeout = max(1, min(float(timeout or 25), 300))
    except (TypeError, ValueError):
        timeout = 25
    if server.get("transport") == "http":
        url = str(server.get("url") or "")
        if not valid_connector_url(url):
            raise ValueError("MCP HTTP endpoint must be a public HTTPS URL")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json",
                                                 "Accept": "application/json, text/event-stream"})
        if server.get("token"):
            req.add_header("Authorization", "Bearer " + str(server["token"])[:500])
        with _checked_opener().open(req, timeout=timeout) as r:
            raw = r.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise RuntimeError("MCP response too large")
        resp = _parse_mcp_http(raw.decode("utf-8", "replace"))
    else:
        resp = _mcp_stdio(server, method, params, timeout)
    if not isinstance(resp, dict):
        raise RuntimeError("MCP server returned no JSON-RPC response")
    if resp.get("error"):
        err = resp["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise RuntimeError(str(msg or "MCP server returned an error")[:500])
    result = resp.get("result")
    return result if isinstance(result, dict) else {}


def _parse_mcp_http(text):
    """A streamable-HTTP MCP reply is either plain JSON or SSE data lines."""
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    found = None
    for line in text.splitlines():
        if line.startswith("data:"):
            try:
                msg = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(msg, dict) and "id" in msg:
                found = msg
    return found


MCP_PROTOCOL = "2024-11-05"


def _mcp_stdio(server, method, params, timeout):
    raw_args = server.get("args") if isinstance(server.get("args"), list) else []
    cmd = [str(server.get("command") or "")] + [str(a)[:1000] for a in raw_args[:32]]
    if not cmd[0]:
        raise ValueError("MCP server has no command")
    env = _child_env()
    extra = server.get("env") if isinstance(server.get("env"), dict) else {}
    env.update({str(k)[:100]: str(v)[:2000] for k, v in list(extra.items())[:32]})
    kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, env=env, **kw)
    lines = queue.Queue(maxsize=200)

    def reader():
        try:
            while True:
                line = proc.stdout.readline(1024 * 1024)
                if not line:
                    break
                if len(line) >= 1024 * 1024 and not line.endswith("\n"):
                    continue  # over-long line: drop it rather than grow memory
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                try:
                    lines.put_nowait(msg)
                except queue.Full:
                    pass
        except Exception:
            pass
        finally:
            try:
                lines.put_nowait(None)
            except queue.Full:
                pass
    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + timeout

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def reply_to(rid):
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RuntimeError(f"the MCP server did not answer within {timeout:g}s")
            try:
                msg = lines.get(timeout=left)
            except queue.Empty:
                raise RuntimeError(f"the MCP server did not answer within {timeout:g}s")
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
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            _kill_tree(proc)
        try:
            proc.wait(timeout=2)
        except Exception:
            pass


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _ctx(d):
    """Runtime context of the current tool call."""
    return d if isinstance(d, dict) else {}


def _sid(d):
    return str(_ctx(d).get("sid") or "")


def _sess(d):
    sess = _ctx(d).get("sess")
    return sess if isinstance(sess, dict) else None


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


def _resolve_in_ws(raw, d):
    """A tool path: absolute as given, relative inside the chat workspace."""
    p = _expand(raw)
    if p and not os.path.isabs(p):
        p = os.path.join(C.ensure_workspace(_sid(d)), p)
    return os.path.normpath(p) if p else p


def _atomic_write_text(path, text):
    """Write via a temp file in the same folder, then rename over the target,
    keeping the old file's permissions. A crash mid-write never truncates."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = _mkstemp_in(folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            mode = os.stat(path).st_mode
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _mkstemp_in(folder):
    import tempfile
    return tempfile.mkstemp(dir=folder, prefix=".vimpel-", suffix=".tmp")


def _int_arg(args, key, default, lo, hi):
    try:
        v = int(float(args.get(key)))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(v, hi))


def _bool_arg(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


_READ_CACHE = {}
_READ_CACHE_TTL = 2.0
_READ_CACHE_LOCK = threading.Lock()
_READ_MAX_BYTES = 8 * 1024 * 1024


def _read_cached(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    if st.st_size > _READ_MAX_BYTES:
        return "too-big"
    key = (os.path.realpath(path), st.st_mtime_ns, st.st_size)
    now = time.time()
    with _READ_CACHE_LOCK:
        ent = _READ_CACHE.get(key)
        if ent and now - ent[0] < _READ_CACHE_TTL:
            return ent[1]
    try:
        with open(path, "rb") as f:
            raw = f.read(_READ_MAX_BYTES + 1)
    except OSError:
        return None
    if b"\0" in raw[:8192]:
        return "binary"
    lines = raw.decode("utf-8", "replace").splitlines()
    with _READ_CACHE_LOCK:
        if len(_READ_CACHE) > 200:
            _READ_CACHE.clear()
        _READ_CACHE[key] = (now, lines)
    return lines


@register_handler("read_file")
def handle_read_file(args, d):
    raw = str(args.get("path") or "").strip()
    if not raw:
        return "error: read_file needs path."
    path = _expand(raw)
    if not os.path.isabs(path):
        cand = os.path.join(C.ensure_workspace(_sid(d)), path)
        if os.path.exists(cand) or not os.path.exists(path):
            path = cand
    if os.path.isdir(path):
        return "error: %s is a directory. Use list_dir." % path
    offset = _int_arg(args, "offset", 1, 1, 10 ** 9)
    limit = _int_arg(args, "limit", 2000, 1, 2000)
    lines = _read_cached(path)
    if lines is None:
        return "error reading file: no such file: %s" % path
    if lines == "binary":
        return "error: %s looks like a binary file." % path
    if lines == "too-big":
        return "error: %s is larger than %d MB; use grep or bash to inspect part of it." % (
            path, _READ_MAX_BYTES // (1024 * 1024))
    total = len(lines)
    if offset > total and total:
        return "error: %s has %d lines, offset %d is past the end." % (path, total, offset)
    sel = lines[offset - 1: offset - 1 + limit]
    width = len(str(min(total, offset - 1 + len(sel)) or 1))
    out = ["File: %s (%d lines, showing %d-%d)" % (path, total, offset, offset - 1 + len(sel))]
    for i, line in enumerate(sel, start=offset):
        if len(line) > 2000:
            line = line[:2000] + " ... [line truncated]"
        out.append("%s-> %s" % (str(i).rjust(width), line))
    if offset - 1 + len(sel) < total:
        out.append("... (%d more lines - call read_file with offset=%d)"
                   % (total - (offset - 1 + len(sel)), offset + len(sel)))
    return "\n".join(out)[:60000]


@register_handler("list_dir")
def handle_list_dir(args, d):
    raw = str(args.get("path") or "").strip()
    if not raw:
        return "error: list_dir needs path."
    p = _resolve_in_ws(raw, d)
    try:
        names = sorted(os.listdir(p))
    except OSError as e:
        return f"error listing dir: {e}"
    out = []
    for e in names[:500]:
        full = os.path.join(p, e)
        mark = "/" if os.path.isdir(full) else ""
        if os.path.islink(full):
            mark += " (symlink)"
        out.append(e + mark)
    if len(names) > 500:
        out.append("... (%d more entries)" % (len(names) - 500))
    return "\n".join(out) or "(empty directory)"


_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pcchat", "dist", "build", ".next", "target", ".idea", ".vscode"}
_SKIP_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".exe", ".dll", ".so", ".pyc", ".woff", ".woff2", ".ttf", ".ico", ".mp3", ".mp4"}

def _grep_search(pattern, root, include=None, context=0, head_limit=30):
    import fnmatch
    pattern = str(pattern or "")
    if not pattern:
        return "error: grep needs pattern."
    if len(pattern) > 500:
        return "error: grep pattern is too long (500 chars max)."
    try:
        rx = re.compile(pattern, re.MULTILINE)
    except re.error as e:
        return "error: invalid regex %r: %s" % (pattern, e)
    root = _expand(root or ".")
    if os.path.isfile(root):
        files = [root]
    elif os.path.isdir(root):
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [x for x in dirnames
                           if x not in _SKIP_DIRS and not x.startswith(".")
                           and not os.path.islink(os.path.join(dirpath, x))]
            for fn in sorted(filenames):
                if include and not fnmatch.fnmatch(fn, str(include)):
                    continue
                if os.path.splitext(fn)[1].lower() in _SKIP_EXTS:
                    continue
                full = os.path.join(dirpath, fn)
                if os.path.islink(full):
                    continue
                files.append(full)
                if len(files) >= 5000:
                    break
            if len(files) >= 5000:
                break
    else:
        return "error: no such file or directory: %s" % root
    lim = max(1, min(int(head_limit or 30), 500))
    context = max(0, min(int(context or 0), 10))
    matches = []
    for fp in files:
        try:
            if os.path.getsize(fp) > 2 * 1024 * 1024:
                continue
            with open(fp, "rb") as f:
                raw = f.read(2 * 1024 * 1024)
        except OSError:
            continue
        if b"\0" in raw[:8192]:
            continue
        lines = raw.decode("utf-8", "replace").splitlines()
        for i, line in enumerate(lines, 1):
            if rx.search(line[:4000]):
                shown = line[:300]
                if context:
                    lo = max(1, i - context)
                    hi = min(len(lines), i + context)
                    ctx = "\n".join("  %d: %s" % (n, lines[n - 1][:300])
                                     for n in range(lo, hi + 1) if n != i)
                    matches.append("%s:%d: %s\n%s" % (fp, i, shown, ctx) if ctx
                                   else "%s:%d: %s" % (fp, i, shown))
                else:
                    matches.append("%s:%d: %s" % (fp, i, shown))
                if len(matches) >= lim:
                    break
        if len(matches) >= lim:
            break
    if not matches:
        return "no matches"
    return "Grep: %d match(es) for %r in %s\n%s" % (len(matches), pattern, root,
                                                    "\n".join(matches)[:16000])


@register_handler("grep")
def handle_grep(args, d):
    root = str(args.get("path") or args.get("dir") or "")
    root = _resolve_in_ws(root, d) if root else C.ensure_workspace(_sid(d))
    return _grep_search(args.get("pattern"), root,
                        include=args.get("include") or None,
                        context=_int_arg(args, "context", 0, 0, 10),
                        head_limit=_int_arg(args, "head_limit", 30, 1, 500))


@register_handler("search_files")
def handle_search_files(args, d):
    root = str(args.get("dir") or args.get("path") or "")
    root = _resolve_in_ws(root, d) if root else C.ensure_workspace(_sid(d))
    return _grep_search(args.get("pattern"), root, head_limit=25)


@register_handler("glob")
def handle_glob(args, d):
    import fnmatch
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        return "error: glob needs pattern, e.g. **/*.py"
    if len(pattern) > 500:
        return "error: glob pattern is too long (500 chars max)."
    base = str(args.get("path") or "")
    base = _resolve_in_ws(base, d) if base else C.ensure_workspace(_sid(d))
    if not os.path.isdir(base):
        return "error: no such directory: %s" % base
    pats = [pattern]
    if pattern.startswith("**/"):
        pats.append(pattern[3:])
    found = []
    seen_entries = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [x for x in dirnames
                       if x not in _SKIP_DIRS and not x.startswith(".")
                       and not os.path.islink(os.path.join(dirpath, x))]
        for name in list(dirnames) + list(filenames):
            seen_entries += 1
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, base)
            if any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat) for pat in pats):
                found.append(rel + ("/" if os.path.isdir(full) else ""))
        if len(found) >= 400 or seen_entries >= 50000:
            break
    found = sorted(set(found))[:200]
    if not found:
        return "no files matching %r in %s" % (pattern, base)
    return "Glob: %d match(es) for %r\n%s" % (len(found), pattern, "\n".join(found))


@register_handler("write_file")
def handle_write_file(args, d):
    """Create a NEW file. A relative path lands in the chat's workspace."""
    raw = str(args.get("path") or "").strip()
    if not raw:
        return "error: write_file needs path."
    p = _resolve_in_ws(raw, d)
    if os.path.lexists(p):
        return (f"error: {p} already exists. write_file only creates new files. Change it with apply_patch "
                "('*** Update File: <path>' with context lines), or Delete File and Add File the same path in one patch.")
    content = args.get("content", "")
    if not isinstance(content, str):
        return "error: write_file content must be text."
    if len(content) > 5 * 1024 * 1024:
        return "error: content is larger than 5 MB."
    try:
        _atomic_write_text(p, content)
    except OSError as e:
        return f"error writing file: {e}"
    return json.dumps({"ok": True, "path": p}, ensure_ascii=False)


def _patch_read(p):
    """Current text of a file, with line endings kept. None when it does not exist."""
    if os.path.isdir(p):
        raise PA.PatchError(f"{p} is a folder, not a file")
    if not os.path.isfile(p):
        return None
    if os.path.getsize(p) > 8 * 1024 * 1024:
        raise PA.PatchError(f"{p} is larger than 8 MB, so it cannot be patched")
    with open(p, "rb") as f:
        raw = f.read()
    if b"\0" in raw[:8192]:
        raise PA.PatchError(f"{p} is a binary file, so it cannot be patched")
    return raw.decode("utf-8", errors="strict")


@register_handler("apply_patch")
def handle_apply_patch(args, d):
    """Apply a patch atomically: every file is checked before the first write,
    and a write failure rolls the earlier files back."""
    ws = C.ensure_workspace(_sid(d))

    def resolve(rel):
        p = _expand(rel)
        if not os.path.isabs(p):
            p = os.path.join(ws, p)
        return os.path.normpath(p)

    patch = args.get("patch", "")
    if not isinstance(patch, str) or not patch.strip():
        return "error applying patch: patch is empty"
    if len(patch) > 2 * 1024 * 1024:
        return "error applying patch: patch is larger than 2 MB"
    try:
        ops = PA.parse(patch)
        changes, summary = PA.plan(ops, resolve, _patch_read)
    except PA.PatchError as e:
        return f"error applying patch: {e}"
    except UnicodeDecodeError as e:
        return f"error applying patch: a file is not valid UTF-8 ({e})"
    originals = {}
    for p, _text in changes:
        if p not in originals:
            try:
                originals[p] = _patch_read(p)
            except Exception:
                originals[p] = None
    try:
        for p, text in changes:
            if text is None:
                if os.path.isfile(p) or os.path.islink(p):
                    os.remove(p)
                continue
            _atomic_write_text(p, text)
    except OSError as e:
        for p, orig in originals.items():
            try:
                if orig is None:
                    if os.path.isfile(p):
                        os.remove(p)
                else:
                    _atomic_write_text(p, orig)
            except OSError:
                pass
        return f"error writing patched files: {e}. The patch was rolled back."
    lines = []
    for entry in summary:
        if entry["kind"] == "deleted":
            lines.append(f"- deleted {entry['path']}")
        else:
            verb = "added" if entry["kind"] == "added" else "updated"
            lines.append(f"- {verb} {entry['path']} (+{entry['plus']} -{entry['minus']})")
    n = len(summary)
    return f"patched {n} file{'s' if n != 1 else ''}:\n" + "\n".join(lines)


def _edit_resolve(path, d):
    return _resolve_in_ws(str(path or ""), d)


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
                if first[:20] in line:
                    hint = " Line %d looks close: %s" % (i, line.strip()[:120])
                    break
        raise ValueError("old_string not found in %s (0 matches).%s Re-read the file with read_file and copy old_string exactly, including whitespace." % (path_for_err, hint))
    if count > 1 and not replace_all:
        raise ValueError("old_string matches %d times in %s. Add more surrounding context so it matches once, or set replace_all=true." % (count, path_for_err))
    return text.replace(old, new), count


def _diff_text(old, new, path):
    import difflib
    short = path.lstrip("/")
    diff = "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(),
                                           fromfile="a/" + short, tofile="b/" + short, lineterm=""))
    return diff[:8000] + ("\n... (diff truncated)" if len(diff) > 8000 else "")


def _read_for_edit(path):
    if os.path.isdir(path):
        return None, "error: %s is a directory." % path
    try:
        if os.path.getsize(path) > 8 * 1024 * 1024:
            return None, "error: %s is larger than 8 MB." % path
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        return None, "error: cannot read %s: %s. Use read_file first, or write_file to create it." % (path, e)
    if b"\0" in raw[:8192]:
        return None, "error: %s looks like a binary file." % path
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, "error: %s is not valid UTF-8." % path


@register_handler("edit")
def handle_edit(args, d):
    path = _edit_resolve(args.get("file_path") or args.get("path"), d)
    if not path:
        return "error: edit needs file_path."
    old = args.get("old_string")
    new = args.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str):
        return "error: edit needs old_string and new_string as text."
    replace_all = _bool_arg(args.get("replace_all"))
    text, err = _read_for_edit(path)
    if err:
        return err
    try:
        new_text, count = _apply_one_edit(text, old, new, replace_all, path)
    except ValueError as e:
        return "error: %s" % e
    try:
        _atomic_write_text(path, new_text)
    except OSError as e:
        return "error writing %s: %s" % (path, e)
    at = text.find(old)
    line_no = text[:at].count("\n") + 1 if at >= 0 else 0
    where = " at line %d" % line_no if line_no else ""
    return "Edited %s%s (%d replacement%s):\n```diff\n%s\n```" % (
        path, where, count, "s" if count != 1 else "", _diff_text(text, new_text, path))


@register_handler("multi_edit")
def handle_multi_edit(args, d):
    path = _edit_resolve(args.get("file_path") or args.get("path"), d)
    if not path:
        return "error: multi_edit needs file_path."
    edits = args.get("edits")
    if isinstance(edits, str):
        try:
            edits = json.loads(edits)
        except ValueError:
            return "error: edits must be a JSON array of {old_string, new_string} objects."
    if not isinstance(edits, list) or not edits:
        return "error: multi_edit needs a non-empty edits list of {old_string, new_string}."
    if len(edits) > 100:
        return "error: multi_edit takes at most 100 edits at once."
    text, err = _read_for_edit(path)
    if err:
        return err
    cur = text
    total = 0
    try:
        for i, e in enumerate(edits, 1):
            if not isinstance(e, dict):
                raise ValueError("edit %d is not an object with old_string/new_string." % i)
            old, new = e.get("old_string"), e.get("new_string")
            if not isinstance(old, str) or not isinstance(new, str):
                raise ValueError("edit %d needs old_string and new_string as text." % i)
            cur, n = _apply_one_edit(cur, old, new, _bool_arg(e.get("replace_all")), path)
            total += n
    except ValueError as e:
        return "error in edit: %s Nothing was written." % e
    try:
        _atomic_write_text(path, cur)
    except OSError as e:
        return "error writing %s: %s" % (path, e)
    return "Multi-edited %s (%d edits, %d replacements):\n```diff\n%s\n```" % (
        path, len(edits), total, _diff_text(text, cur, path))


_BASH_JOBS = {}
_BASH_JOBS_LOCK = threading.Lock()


def _bash_run_sync(command, timeout, cwd, stop_event=None, sid=None):
    started = time.time()
    try:
        code, out, err, timed_out = _run_group(command, timeout, cwd=cwd, shell=True,
                                               stop_event=stop_event, sid=sid)
    except ToolStopped:
        raise
    except Exception as e:
        return "error: could not start the command: %s" % e, None
    dur = round(time.time() - started, 2)
    if timed_out:
        return "Exit code: (timed out after %ss)\nDuration: %ss\nStdout:\n%s\nStderr:\n%s" % (
            timeout, dur, (out or "")[-4000:], (err or "")[-4000:]), None
    return "Exit code: %s\nDuration: %ss\nStdout:\n%s\nStderr:\n%s" % (
        code, dur, (out or "")[-4000:] or "(empty)", (err or "")[-4000:] or "(empty)"), code


@register_handler("bash")
def handle_bash(args, d):
    command = str(args.get("command") or "").strip()
    desc = str(args.get("description") or "").strip()
    if not command:
        return "error: bash needs command."
    if len(command) > 20000:
        return "error: bash command is too long (20000 chars max); write a script file instead."
    if not desc:
        return "error: bash needs description (3-10 words saying what the command does) - it is shown in the UI."
    timeout = _int_arg(args, "timeout", 120, 1, 600)
    bg = _bool_arg(args.get("run_in_background"))
    cwd = C.ensure_workspace(_sid(d)) if _sid(d) else os.path.expanduser("~")
    if not bg:
        body, _ = _bash_run_sync(command, timeout, cwd, stop_event=_ctx(d).get("stop_event"),
                                 sid=_sid(d))
        return body
    with _BASH_JOBS_LOCK:
        done = [k for k, v in _BASH_JOBS.items() if v.get("done")]
        for k in done[:-20]:
            _BASH_JOBS.pop(k, None)
        if sum(1 for v in _BASH_JOBS.values() if not v.get("done")) >= 8:
            return "error: 8 background bash jobs are already running; poll or wait for one."
    job_id = uuid.uuid4().hex[:8]
    rec = {"command": command, "description": desc, "out": "", "err": "", "code": None,
           "done": False, "started": time.time(), "timeout": timeout, "sid": _sid(d)}

    def _bg():
        try:
            code, out, err, timed_out = _run_group(
                command, timeout, cwd=cwd, shell=True,
                stop_event=_ctx(d).get("stop_event"), sid=_sid(d),
                on_output=lambda stream, text: rec.__setitem__(
                    stream, (rec[stream] + text)[-20000:]))
            rec.update(out=(out or "")[-20000:], err=(err or "")[-20000:],
                       code=None if timed_out else code, done=True)
        except ToolStopped:
            rec.update(err="stopped by user", done=True)
        except Exception as e:
            rec.update(err=str(e)[:500], done=True)

    t = threading.Thread(target=_bg, daemon=True)
    rec["thread"] = t
    with _BASH_JOBS_LOCK:
        _BASH_JOBS[job_id] = rec
    t.start()
    return "Started background bash job %s (%s): %s\nPoll with bash_output job_id=%s." % (
        job_id, desc, command, job_id)


@register_handler("bash_output")
def handle_bash_output(args, d):
    job_id = str(args.get("job_id") or "").strip()
    with _BASH_JOBS_LOCK:
        rec = _BASH_JOBS.get(job_id)
    if not rec or (rec.get("sid") and _sid(d) and rec["sid"] != _sid(d)):
        return "error: no background bash job %r. Start one with bash run_in_background=true." % job_id
    if not rec["done"]:
        elapsed = round(time.time() - rec["started"], 1)
        return "Job %s still running (%ss so far): %s\nOutput so far:\n%s\nCall bash_output again." % (
            job_id, elapsed, rec["command"], (rec.get("out") or "")[-2000:] or "(no output yet)")
    return "Job %s finished: %s\nExit code: %s\nStdout:\n%s\nStderr:\n%s" % (
        job_id, rec["command"], rec["code"], (rec.get("out") or "")[-4000:] or "(empty)",
        (rec.get("err") or "")[-4000:] or "(empty)")


@register_handler("run_shell")
def handle_run_shell(args, d):
    command = str(args.get("command") or "").strip()
    if not command:
        return "error: run_shell needs command."
    limit = _int_arg(_ctx(d), "timeout", 600, 1, 3600)
    cwd = C.ensure_workspace(_sid(d)) if _sid(d) else os.path.expanduser("~")
    try:
        code, out, err, timed_out = _run_group(command, limit, cwd=cwd, shell=True,
                                               stop_event=_ctx(d).get("stop_event"),
                                               sid=_sid(d))
    except ToolStopped:
        raise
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
        procs = _RUNNING_PROCS.get(str(sid))
        if procs is not None:
            procs.discard(proc)
            if not procs:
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
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10)
        else:
            try:
                pgid = os.getpgid(proc.pid)
            except OSError:
                pgid = None
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except OSError:
                    pass
                deadline = time.monotonic() + 0.5
                while proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    pass
            else:
                proc.kill()
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass


_OUTPUT_CAP = 512 * 1024


def _run_group(cmd, timeout, cwd=None, shell=False, stop_event=None, sid=None, on_output=None):
    """Run a command with no stdin (so prompts fail instead of hanging) in its own process group.
    Returns (exit_code or None, stdout, stderr, timed_out).

    Output is drained incrementally with a cap, so a timeout or a stop still
    returns what the command printed, and a chatty command cannot grow
    memory without bound. Raises ToolStopped when the user pressed stop."""
    cmd, shell = _sandbox_cmd(cmd, shell, cwd, sid)
    try:
        timeout = float(timeout or 60)
    except (TypeError, ValueError, OverflowError):
        timeout = 60.0
    if timeout != timeout or timeout in (float("inf"), float("-inf")):
        timeout = 60.0
    timeout = max(1.0, min(timeout, 3600.0))
    kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    proc = subprocess.Popen(cmd, shell=shell, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, errors="replace",
                            cwd=cwd, env=_child_env(), **kw)
    register_proc(sid, proc)
    sinks = {"out": [], "err": []}
    sizes = {"out": 0, "err": 0}

    def drain(stream, key):
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    break
                sinks[key].append(chunk)
                sizes[key] += len(chunk)
                while sizes[key] > _OUTPUT_CAP and len(sinks[key]) > 1:
                    sizes[key] -= len(sinks[key].pop(0))
                if sizes[key] > _OUTPUT_CAP:
                    sinks[key][0] = sinks[key][0][-_OUTPUT_CAP:]
                    sizes[key] = len(sinks[key][0])
                if on_output is not None:
                    try:
                        on_output(key, chunk)
                    except Exception:
                        pass
        except Exception:
            pass

    readers = [threading.Thread(target=drain, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=drain, args=(proc.stderr, "err"), daemon=True)]
    for t in readers:
        t.start()
    try:
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            if stop_event is not None and stop_event.is_set():
                _kill_tree(proc)
                proc.wait(timeout=2)
                for t in readers:
                    t.join(timeout=0.5)
                raise ToolStopped("stopped by user")
            if time.monotonic() >= deadline:
                _kill_tree(proc)
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                for t in readers:
                    t.join(timeout=0.5)
                return None, "".join(sinks["out"]), "".join(sinks["err"]), True
            time.sleep(0.02)
        for t in readers:
            t.join(timeout=2)
        return proc.returncode, "".join(sinks["out"]), "".join(sinks["err"]), False
    finally:
        unregister_proc(sid, proc)
        if proc.poll() is None:
            _kill_tree(proc)


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def scan_script(code, commands, d):
    """Static scan of everything one call would run against the workspace."""
    return pyexec.scan_batch(code or "", commands or "", _workspace(d))


_DESKTOP_INPUT = {"desktop_click", "desktop_type", "desktop_key",
                  "desktop_scroll", "desktop_move_cursor"}


def guard_check(name, args, d):
    """Decide whether a tool call needs the user's approval.

    Returns a dict with ``verdict`` ("auto" or "approve"), the code that
    would run and a human readable reason.  Tools that are not guarded get
    the default treatment: write tools ask, unless the user turned on
    auto mode.
    """
    args = args if isinstance(args, dict) else {}
    out = {"verdict": "auto", "reason": "", "code": "", "scan": None, "guarded": False}
    if name in ("edit", "multi_edit"):
        if name == "edit":
            out["code"] = "Edit %s:\n- %s\n+ %s" % (
                args.get("file_path") or args.get("path"),
                str(args.get("old_string") or "")[:500],
                str(args.get("new_string") or "")[:500])
        else:
            edits = args.get("edits")
            n = len(edits) if isinstance(edits, list) else 0
            out["code"] = "Multi-edit %s (%d edits)" % (args.get("file_path") or args.get("path"), n)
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
            out["reason"] = "the command only touches paths inside the workspace"
        return out
    if name == "apply_patch":
        patch_text = str(args.get("patch") or "")
        out["code"] = patch_text
        out["reason"] = PA.preview(patch_text)
        return out
    if name in _DESKTOP_INPUT:
        # Input injection acts on the local desktop. Moving/scrolling is
        # harmless enough to run unasked; clicking, typing and key presses
        # can submit forms and run commands in whatever has focus, so those
        # ask first (auto mode still skips the prompt).
        ask = name in ("desktop_click", "desktop_type", "desktop_key")
        out["guarded"] = True
        out["verdict"] = "approve" if ask else "auto"
        out["code"] = name + " " + json.dumps(
            {k: v for k, v in args.items() if k != "title"}, ensure_ascii=False)[:300]
        out["reason"] = "controls the local desktop"
        out["scan"] = {"verdict": out["verdict"], "inside": [], "outside": [],
                       "env": False, "dynamic": [], "error": None}
        return out
    if name not in GUARDED_TOOLS and name != "nb_run":
        return out
    commands = ""
    if name == "run_python":
        code = str(args.get("code") or "")
        raw_commands = args.get("commands")
        commands = raw_commands if isinstance(raw_commands, str) else ""
        if isinstance(raw_commands, list):
            commands = "\n".join(str(x) for x in raw_commands)
    else:
        sess = _sess(d)
        cell = next((c for c in nb_cells(sess) if c.get("id") == str(args.get("id") or "")), None)
        if not cell or cell.get("type") != "code":
            return out
        lang = str(cell.get("lang") or "python").lower()
        code = str(cell.get("src") or "")
        if lang != "python":
            # node/bash cells are not statically scanned: always ask
            out["guarded"] = True
            out["verdict"] = "approve"
            out["code"] = code
            out["reason"] = "a %s notebook cell runs outside the python guardrail" % lang
            out["scan"] = {"verdict": "approve", "inside": [], "outside": [], "env": False,
                           "dynamic": [], "error": None}
            return out
    # scan the python itself as well as the shell commands: scanning only the
    # commands let any script reach outside the workspace unasked
    scan = pyexec.scan_batch(code, commands, _workspace(d))
    out["guarded"] = True
    out["code"] = code
    out["commands"] = commands
    out["scan"] = scan
    if scan.get("error") or scan.get("verdict") == "approve":
        out["verdict"] = "approve"
        out["reason"] = pyexec.guard_summary(scan)
    else:
        out["reason"] = "the script only touches paths inside the workspace"
    return out


@register_handler("run_python")
def handle_run_python(args, d):
    """Run python — and optionally shell commands — in the chat's workspace.

    The handler answers with JSON so the UI can draw the run step by step.
    ``model_output`` turns that into the readable report the model reads.
    """
    code = args.get("code") if isinstance(args.get("code"), str) else ""
    raw_commands = args.get("commands")
    if isinstance(raw_commands, list):
        commands = "\n".join(str(x) for x in raw_commands)
    else:
        commands = raw_commands if isinstance(raw_commands, str) else ""
    filename = str(args.get("filename") or "")[:120]
    sid = _sid(d)
    if not sid:
        return json.dumps({"error": "no chat open", "steps": [], "report": "error: no chat open"})
    if len(code) > 1024 * 1024:
        return json.dumps({"error": "code is larger than 1 MB", "steps": [],
                           "report": "error: code is larger than 1 MB; write it to a file in parts"})
    if not code.strip() and not pyexec.parse_commands(commands):
        return json.dumps({"error": "give python source in 'code' or shell commands in 'commands'",
                           "steps": [], "report": "error: give python source in 'code' "
                                                  "or shell commands in 'commands'"})
    ws = C.ensure_workspace(sid)
    try:
        res = pyexec.run_batch(ws, code=code, filename=filename or None, commands=commands,
                               on_event=_ctx(d).get("on_event"),
                               stop_event=_ctx(d).get("stop_event"))
    except pyexec.Stopped:
        raise ToolStopped("stopped by user")
    if not isinstance(res, dict):
        res = {"steps": [], "error": "script runner returned no result"}
    res["auto_approved"] = bool(_ctx(d).get("auto_ran"))
    if res.get("script"):
        sess = _sess(d)
        if sess is not None:
            cell = _store_script_cell(sess, str(res["script"]), code)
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


def _str_arg(args, key, default="", cap=None):
    v = args.get(key) if isinstance(args, dict) else None
    if v is None:
        return default
    v = v if isinstance(v, str) else str(v)
    return v[:cap] if cap else v


_NB_MAX_CELLS = 200
_NB_MAX_SRC = 512 * 1024


def nb_cells(sess):
    """The chat's notebook cells, normalised in place.

    A session record comes from disk and may be hand-edited or from an older
    version, so anything that is not a list of dicts is dropped rather than
    crashing every notebook tool (and guard_check) on it."""
    if not isinstance(sess, dict):
        return []
    nb = sess.get("notebook")
    if not isinstance(nb, dict):
        nb = {}
        sess["notebook"] = nb
    cells = nb.get("cells")
    if not isinstance(cells, list):
        cells = []
        nb["cells"] = cells
    clean = [c for c in cells if isinstance(c, dict)][:_NB_MAX_CELLS]
    if len(clean) != len(cells):
        nb["cells"] = clean
        cells = clean
    seen = set()
    for c in cells:
        cid = str(c.get("id") or "").strip()
        if not cid or cid in seen:
            cid = uuid.uuid4().hex[:8]
            while cid in seen:
                cid = uuid.uuid4().hex[:8]
            c["id"] = cid
        seen.add(cid)
        if c.get("type") not in ("code", "note"):
            c["type"] = "code" if str(c.get("lang") or "") else "note"
        if not isinstance(c.get("src"), str):
            c["src"] = str(c.get("src") or "")
        if not isinstance(c.get("out"), str):
            c["out"] = str(c.get("out") or "")
    return cells


def _store_script_cell(sess, script_name, code):
    """Remember a script as a notebook cell so it can be re-run with nb_run."""
    cells = nb_cells(sess)
    name = re.sub(r"[^\w-]", "_", os.path.splitext(str(script_name or "script"))[0])[:40] or "script"
    code = str(code or "")[:_NB_MAX_SRC]
    cell = next((c for c in cells if c.get("name") == name), None)
    if cell is None:
        if len(cells) >= _NB_MAX_CELLS:
            cells.pop(0)
        cell = {"id": uuid.uuid4().hex[:8], "type": "code", "lang": "python",
                "name": name, "src": code, "out": ""}
        cells.append(cell)
    else:
        cell["src"] = code
        cell["type"] = "code"
        cell["lang"] = "python"
        cell["out"] = ""
    return cell


# --------------------------------------------------------------------------
# Notebook
# --------------------------------------------------------------------------
NB_EXT = {"python": ".py", "node": ".js", "bash": ".sh"}
NB_CMD = {"python": ["python3"], "node": ["node"], "bash": ["bash"]}


def nb_resolve(src, cells):
    """Replace [[cell]] and [[cell:out]] references with the cell's source or output."""
    by_key = {}
    for c in cells or []:
        if not isinstance(c, dict):
            continue
        for k in (c.get("name"), c.get("id")):
            if k:
                by_key.setdefault(str(k), c)

    def sub(m):
        c = by_key.get(m.group(1))
        if c is None:
            return m.group(0)
        return str(c.get("out", "") if m.group(2) else c.get("src", ""))

    return re.sub(r"\[\[([\w-]+)(:out)?\]\]", sub, str(src or ""))[:_NB_MAX_SRC]


@register_handler("nb_list")
def handle_nb_list(args, d):
    cells = nb_cells(_sess(d))
    if not cells:
        return "notebook is empty"
    return json.dumps([{"id": c["id"], "type": c["type"], "lang": str(c.get("lang") or ""),
                        "name": str(c.get("name") or ""),
                        "preview": str(c.get("src", ""))[:80]}
                       for c in cells], ensure_ascii=False)


@register_handler("nb_write")
def handle_nb_write(args, d):
    sess = _sess(d)
    if sess is None:
        return "error: no chat open"
    cells = nb_cells(sess)
    cid = _str_arg(args, "id", "", 64).strip()
    c = next((x for x in cells if x["id"] == cid), None) if cid else None
    if cid and c is None:
        return "error: no notebook cell %r; call nb_list, or leave id empty to add a cell" % cid
    if c is None:
        if len(cells) >= _NB_MAX_CELLS:
            return "error: notebook is full (%d cells); delete a cell first" % _NB_MAX_CELLS
        c = {"id": uuid.uuid4().hex[:8], "type": "note", "lang": "", "name": "",
             "src": "", "out": ""}
        cells.append(c)
    typ = _str_arg(args, "type", "", 16).strip().lower()
    if typ:
        if typ not in ("code", "note"):
            return "error: cell type must be code or note"
        c["type"] = typ
    lang = _str_arg(args, "lang", "", 16).strip().lower()
    if lang:
        if lang not in NB_CMD:
            return "error: lang must be one of " + ", ".join(sorted(NB_CMD))
        c["lang"] = lang
        c["type"] = "code"
    if c["type"] == "code" and str(c.get("lang") or "").lower() not in NB_CMD:
        c["lang"] = "python"
    if args.get("name") is not None:
        c["name"] = re.sub(r"[^\w-]", "", _str_arg(args, "name"))[:40]
    if args.get("src") is not None:
        src = args["src"] if isinstance(args["src"], str) else str(args["src"])
        if len(src) > _NB_MAX_SRC:
            return "error: cell source is larger than %d KB" % (_NB_MAX_SRC // 1024)
        if src != c.get("src"):
            c["src"] = src
            c["out"] = ""
    return f"cell {c['id']} saved"


@register_handler("nb_run")
def handle_nb_run(args, d):
    sess = _sess(d)
    if sess is None:
        return "error: no chat open"
    cells = nb_cells(sess)
    cid = _str_arg(args, "id", "", 64).strip()
    c = next((x for x in cells if x["id"] == cid), None)
    if not c:
        return "error: no such cell"
    if c.get("type") != "code":
        return "error: only code cells can run"
    try:
        c["out"] = nb_run_cell(c, cells, d=d)
    except ToolStopped:
        raise
    except Exception as e:
        c["out"] = "error running cell: %s" % str(e)[:500]
    return c["out"]


@register_handler("nb_delete")
def handle_nb_delete(args, d):
    sess = _sess(d)
    if sess is None:
        return "error: no chat open"
    cells = nb_cells(sess)
    cid = _str_arg(args, "id", "", 64).strip()
    kept = [x for x in cells if x["id"] != cid]
    if len(kept) == len(cells):
        return "error: no such cell"
    cells[:] = kept
    return f"cell {cid} deleted"


def nb_run_cell(cell, cells=None, timeout=60, d=None):
    """Execute one notebook cell inside the chat's workspace."""
    if not isinstance(cell, dict):
        return "error: no such cell"
    lang = str(cell.get("lang") or "python").lower()
    if lang not in NB_CMD:
        return f"error: cannot run {lang} cells"
    try:
        timeout = max(1, min(int(float(timeout or 60)), 600))
    except (TypeError, ValueError, OverflowError):
        timeout = 60
    src = nb_resolve(str(cell.get("src") or ""), cells)
    if not src.strip():
        return "error: cell is empty"
    sid = _sid(d or {})
    ws = C.ensure_workspace(sid) if sid else _workspace(d or {})
    stop_event = _ctx(d).get("stop_event")
    if lang == "python":
        try:
            r = pyexec.run_batch(ws, code=src, timeout=timeout, stop_event=stop_event)
        except pyexec.Stopped:
            raise ToolStopped("stopped by user")
        if not isinstance(r, dict):
            return "error: script runner returned no result"
        report = str(r.get("report") or "")
        if report:
            return report[-8000:]
        st = (r.get("steps") or [{}])[0] if isinstance(r.get("steps"), list) else {}
        parts = [str(st.get("stdout") or ""), str(st.get("stderr") or "")]
        parts = [x for x in parts if x]
        parts.append("[exit %s]" % r.get("exit_code", 0))
        if r.get("files"):
            parts.append("[files] " + ", ".join(str(x) for x in r["files"][:50]))
        return "\n".join(parts)[-8000:]
    # node/bash: run from a temp file outside the workspace, through the same
    # process-group runner as bash, so stop/timeout/sandbox all apply and
    # partial output survives a timeout.
    exe = shutil.which(NB_CMD[lang][0])
    if not exe:
        return "error: %s is not installed" % NB_CMD[lang][0]
    try:
        run_dir = C.scratch_for(os.path.basename(os.path.normpath(ws)))
        os.makedirs(run_dir, exist_ok=True)
    except OSError:
        run_dir = ws
    fd, path = _mkstemp_in(run_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(src)
        code, out, err, timed_out = _run_group(
            [exe, path], timeout, cwd=ws, stop_event=stop_event, sid=sid)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    body = ((out or "") + (err or ""))[-8000:]
    if timed_out:
        return (body + "\n" if body else "") + \
            "timed out after %ss and was stopped" % timeout
    return body + f"\n[exit {code}]"


# --------------------------------------------------------------------------
# Library
# --------------------------------------------------------------------------
@register_handler("list_library")
def handle_list_library(args, d):
    rows = W.library_list(_sid(d))
    out = []
    for x in rows[:200] if isinstance(rows, list) else []:
        if isinstance(x, dict):
            out.append("%s  %s  (%s bytes)" % (x.get("id", ""), x.get("name", "untitled"),
                                               x.get("size", 0)))
    return "\n".join(out) or "library is empty"


@register_handler("read_library")
def handle_read_library(args, d):
    lid = _str_arg(args, "id", "", 64).strip()
    if not lid:
        return "error: read_library needs id (from list_library)"
    x = W.library_load(_sid(d), lid)
    if not isinstance(x, dict):
        return "error: no such library file"
    text = str(x.get("text") or "")
    if len(text) > 12000:
        text = text[:12000] + "\n... (truncated at 12000 chars)"
    return text or "(empty library file)"


@register_handler("save_to_library")
def handle_save_to_library(args, d):
    name = _str_arg(args, "name", "", 120).strip()
    content = args.get("content")
    if not name:
        return "error: save_to_library needs name"
    if not isinstance(content, str) or not content:
        return "error: save_to_library needs content as text"
    try:
        return f"saved as library:{W.library_save(_sid(d), name, content)}"
    except ValueError as e:
        return f"error: {e}"


# --------------------------------------------------------------------------
# Memory
# --------------------------------------------------------------------------
@register_handler("remember")
def handle_remember(args, d):
    return C.mem_add(_str_arg(args, "fact", "", 2000),
                     _str_arg(args, "category", "", 80) or "general", "agent")


@register_handler("update_memory")
def handle_update_memory(args, d):
    return C.mem_update(_str_arg(args, "id", "", 64).strip(),
                        _str_arg(args, "fact", "", 2000))


@register_handler("search_memory")
def handle_search_memory(args, d):
    q = _str_arg(args, "query", "", 300).strip()
    if not q:
        return "error: search_memory needs query"
    return C.mem_search(q)


@register_handler("forget")
def handle_forget(args, d):
    return C.mem_forget(_str_arg(args, "id", "", 64).strip())


@register_handler("memory_list")
def handle_memory_list(args, d):
    return "\n".join(C.mem_areas()) or "(no memory areas)"


@register_handler("memory_read")
def handle_memory_read(args, d):
    try:
        text = C.mem_area_read(_str_arg(args, "area", "", 80))
    except ValueError as e:
        return "error: " + str(e)
    if len(text) > 12000:
        text = text[:12000] + "\n... (truncated at 12000 chars)"
    return text or "(empty memory area)"


@register_handler("memory_write")
def handle_memory_write(args, d):
    content = args.get("content")
    if not isinstance(content, str):
        return "error: memory_write needs content as text"
    try:
        return C.mem_area_write(_str_arg(args, "area", "", 80), content,
                                _bool_arg(args.get("append")))
    except ValueError as e:
        return "error: " + str(e)


# --------------------------------------------------------------------------
# Web
# --------------------------------------------------------------------------
def _run_stoppable(fn, stop_event, poll=0.05):
    """Run fn() in a background thread; notice a stop within `poll` seconds
    instead of waiting for fn's own timeout. The abandoned thread is left to
    finish on its own; its result is discarded. Raises ToolStopped."""
    if stop_event is None:
        return fn()
    if stop_event.is_set():
        raise ToolStopped("stopped by user")
    box = {}

    def _worker():
        try:
            box["v"] = fn()
        except BaseException as e:  # re-raised on the calling thread below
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


def _record_sources(d, rows):
    """Add search/fetch results to the session source list; return url -> n."""
    sess = _sess(d)
    nums = {}
    if sess is None:
        return nums
    srcs = sess.get("sources")
    if not isinstance(srcs, list):
        srcs = []
        sess["sources"] = srcs
    srcs[:] = [x for x in srcs if isinstance(x, dict) and x.get("url")][-200:]
    for i, x in enumerate(srcs, 1):
        x["n"] = i
        nums[str(x["url"])] = i
    for title, url, snippet in rows:
        if not url or url in nums or len(srcs) >= 200:
            continue
        srcs.append({"n": len(srcs) + 1, "title": str(title or url)[:300],
                     "url": url, "snippet": str(snippet or "")[:500]})
        nums[url] = len(srcs)
    return nums


@register_handler("web_search")
def handle_web_search(args, d):
    q = _str_arg(args, "query", "", 500).strip()
    if not q:
        return "error: web_search needs query"
    count = _int_arg(args, "count", 6, 1, 20)
    try:
        hits = _run_stoppable(lambda: S.web_search(q, count),
                              _ctx(d).get("stop_event"))
    except ToolStopped:
        raise
    except Exception as e:
        return "error: web_search failed: %s" % str(e)[:500]
    rows = []
    for h in hits if isinstance(hits, list) else []:
        if not isinstance(h, dict):
            continue
        url = str(h.get("url") or "").strip()
        if not url:
            continue
        rows.append((str(h.get("title") or url)[:300], url[:2000],
                     str(h.get("snippet") or "")[:1000]))
        if len(rows) >= count:
            break
    if not rows:
        return "no results"
    nums = _record_sources(d, rows)
    return "\n\n".join("[%d] %s\n%s\n%s" % (nums.get(url, i + 1), title, url, snip)
                       for i, (title, url, snip) in enumerate(rows)).strip()


def _local_path(raw, d):
    """Resolve a local path / file:// URL from a tool arg, or None if remote."""
    raw = str(raw or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low.startswith("file://"):
        rest = raw[7:]
        if rest.startswith("localhost/"):
            rest = rest[len("localhost"):]
        elif not rest.startswith("/"):
            return None  # file://host/path is not a local path we can trust
        from urllib.parse import unquote
        raw = unquote(rest)
    elif "://" in raw:
        return None
    p = os.path.expanduser(raw)
    if not os.path.isabs(p):
        p = os.path.join(_workspace(d), p)
    return os.path.realpath(p)


def _inside_ws(path, d):
    ws = os.path.realpath(_workspace(d))
    return path == ws or path.startswith(ws + os.sep)


def _shot_name(raw, default_ext=".png"):
    name = os.path.basename(str(raw or "").strip())
    name = re.sub(r"[^\w.-]+", "_", name).strip("._")[:80]
    if not name:
        name = "screenshot-" + uuid.uuid4().hex[:8] + default_ext
    elif not name.lower().endswith((".png", ".jpg", ".jpeg")):
        name += default_ext
    return name


@register_handler("fetch_page")
def handle_fetch_page(args, d):
    url = _str_arg(args, "url", "", 4000).strip() or _str_arg(args, "path", "", 4000).strip()
    if not url:
        return "error: fetch_page needs 'url' (or a local path)"
    sid = _sid(d)
    ws = C.ensure_workspace(sid) if sid else _workspace(d)
    shot = args.get("screenshot")
    want_shot = _bool_arg(shot) or (isinstance(shot, str) and shot.strip()
                                    and shot.strip().lower() not in ("0", "false", "no", "off"))
    shot_path = os.path.join(ws, _shot_name(shot if isinstance(shot, str) else "")) \
        if want_shot else None
    local = _local_path(url, d)
    stop_event = _ctx(d).get("stop_event")

    def _fetch_local():
        if not os.path.isfile(local):
            raise ValueError("no such local file: %s" % url)
        if os.path.getsize(local) > 4 * 1024 * 1024:
            raise ValueError("local file is larger than 4 MB; use read_file instead")
        with open(local, "rb") as f:
            raw = f.read(4 * 1024 * 1024)
        if b"\x00" in raw[:8192]:
            raise ValueError("that looks like a binary file; use read_file instead")
        body = raw.decode("utf-8", "replace")
        title = os.path.basename(local)
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
        if m:
            import html as _html
            title = _html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() or title
        text = S.html_to_text(body) if "<" in body[:2000] and ">" in body[:2000] else body
        doc = {"url": "file://" + local, "title": title, "text": text[:12000],
               "backend": "local file", "screenshot": ""}
        if shot_path:
            # render.py always writes JPEG; keep the name honest
            jpg = os.path.splitext(shot_path)[0] + ".jpg"
            try:
                r = RN.render_page_playwright(url=local, screenshot_path=jpg,
                                              allow_local=True)
                if isinstance(r, dict) and r.get("screenshot_ok"):
                    doc["screenshot"] = jpg
                    if str(r.get("text") or "").strip():
                        doc["text"] = str(r["text"])[:12000]
                    doc["backend"] = "local file (rendered)"
                else:
                    doc["note"] = "screenshot requested but the render produced no image"
            except Exception as e:
                doc["note"] = "screenshot requested but render failed: %s" % str(e)[:200]
        return doc

    def _do_fetch():
        if local is not None:
            return _fetch_local()
        if shot_path:
            try:
                return S.fetch_page_playwright(url, screenshot_path=shot_path)
            except Exception:
                doc = S.fetch_page(url)
                if isinstance(doc, dict):
                    doc = dict(doc)
                    doc["screenshot"] = ""
                    doc["note"] = ("screenshot requested but playwright render failed; "
                                   "returned fallback text")
                return doc
        return S.fetch_page(url)

    try:
        doc = _run_stoppable(_do_fetch, stop_event)
    except ToolStopped:
        raise
    except Exception as e:
        return "error: fetch_page failed: %s" % str(e)[:500]
    if not isinstance(doc, dict):
        return "error: fetch_page returned no result"
    doc_url = str(doc.get("url") or url)[:2000]
    title = str(doc.get("title") or doc_url)[:300]
    _record_sources(d, [(title, doc_url, "")])
    head = "# %s\n%s\nbackend: %s" % (title, doc_url, str(doc.get("backend") or ""))
    if doc.get("screenshot"):
        head += "\nscreenshot: %s" % doc["screenshot"]
    if doc.get("note"):
        head += "\nnote: %s" % str(doc["note"])[:500]
    return head + "\n\n" + str(doc.get("text") or "")[:12000]


@register_handler("render_page")
def handle_render_page(args, d):
    sid = _sid(d)
    ws = C.ensure_workspace(sid) if sid else _workspace(d)
    url = _str_arg(args, "url", "", 4000).strip()
    html = args.get("html")
    if html is not None and not isinstance(html, str):
        html = str(html)
    if html is not None and len(html) > 1024 * 1024:
        return "error: html is larger than 1 MB"
    if not url and not (html or "").strip():
        return "error: render_page needs url or html"
    local = _local_path(url, d) if url else None
    allow_local = False
    if local is not None:
        # execute_tool already refused outside-workspace paths when that
        # setting is off; allow_local is only for a path we resolved here.
        allow_local = True
        url = local
    name = _shot_name(_str_arg(args, "filename", "", 120), ".jpg")
    shot_path = os.path.join(ws, os.path.splitext(name)[0] + ".jpg")
    try:
        doc = _run_stoppable(lambda: RN.render_page_playwright(
            url=url or None, html=html,
            width=_int_arg(args, "width", 1280, 200, 3840),
            height=_int_arg(args, "height", 800, 200, 2160),
            full_page=_bool_arg(args.get("full_page")),
            wait_ms=_int_arg(args, "wait_ms", 1000, 0, 10000),
            screenshot_path=shot_path, allow_local=allow_local),
            _ctx(d).get("stop_event"))
    except ToolStopped:
        raise
    except Exception as e:
        return "error: render_page failed: " + str(e)[:500]
    if not isinstance(doc, dict):
        return "error: render_page returned no result"
    lines = ["# render: %s" % str(doc.get("url") or url or "(inline html)")[:500]]
    if doc.get("title"):
        lines.append("title: %s" % str(doc["title"])[:300])
    if doc.get("screenshot_ok") and doc.get("screenshot_path"):
        lines.append("screenshot: %s" % doc["screenshot_path"])
    errors = doc.get("errors") if isinstance(doc.get("errors"), list) else []
    if errors:
        lines.append("\nPAGE ERRORS:")
        lines.extend("  - " + str(e)[:500] for e in errors[:30])
    console = doc.get("console") if isinstance(doc.get("console"), list) else []
    if console:
        lines.append("\nCONSOLE (%d):" % len(console))
        for c in console[:60]:
            if isinstance(c, dict):
                lines.append("  [%s] %s" % (str(c.get("type") or "log")[:20],
                                            str(c.get("text") or "")[:500]))
    text = str(doc.get("text") or "").strip()
    if text:
        lines.append("\nVISIBLE TEXT (truncated):")
        lines.append(text[:6000])
    return "\n".join(lines)


@register_handler("knowledge_search")
def handle_knowledge_search(args, d):
    q = _str_arg(args, "query", "", 500).strip()
    if not q:
        return "error: knowledge_search needs query"
    hits = kb_search(q, _str_arg(args, "collection", "", 80).strip())
    out = []
    for i, x in enumerate(hits if isinstance(hits, list) else [], 1):
        if not isinstance(x, dict):
            continue
        out.append("[%d] %s (collection: %s)\n%s" % (
            i, str(x.get("source") or "document")[:200],
            str(x.get("collection") or "default")[:80],
            str(x.get("body") or "")[:2000]))
    return "\n\n".join(out) or "No matching passages in the local knowledge base."


@register_handler("current_time")
def handle_current_time(args, d):
    now = datetime.datetime.now().astimezone()
    return "%s\n%s" % (now.strftime("%A %d %B %Y, %H:%M:%S"), now.isoformat())


def _plan_steps(raw):
    """Accept a list, a JSON array string, or a newline separated list."""
    if isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        raw = str(raw or "")[:8000].strip()
        if not raw:
            return []
        items = None
        if raw.startswith("["):
            try:
                arr = json.loads(raw)
                if isinstance(arr, list):
                    items = [str(x) for x in arr]
            except ValueError:
                pass
        if items is None:
            items = raw.splitlines()
    out = []
    for line in items:
        line = re.sub(r"\s+", " ", str(line)).strip()
        line = re.sub(r"^\[[ xX~]\]\s*", "", line)
        line = re.sub(r"^[-*\u2022]\s*", "", line)
        line = re.sub(r"^\d+[.)]\s*", "", line).strip()
        if line:
            out.append(line[:120])
        if len(out) >= 12:
            break
    return out


def _plan_current(raw, steps):
    """Which step we are on: a number, or the text of a step."""
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, (int, float)):
        n = int(raw)
        return n if 1 <= n <= len(steps) else 0
    raw = str(raw or "").strip()[:200]
    if not raw:
        return 0
    if re.fullmatch(r"\d+", raw):
        n = int(raw)
        return n if 1 <= n <= len(steps) else 0
    low = raw.lower()
    for i, step in enumerate(steps):
        if low in step.lower() or (len(step) > 3 and step.lower() in low):
            return i + 1
    m = re.search(r"\bstep\s+(\d+)\b", low)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= len(steps) else 0
    return 0


@register_handler("update_plan")
def handle_update_plan(args, d):
    """Publish the plan the user sees as a progress slider."""
    steps = _plan_steps(args.get("steps"))
    if not steps:
        return "error: give the plan steps, one per line"
    current = _plan_current(args.get("current"), steps)
    status = _str_arg(args, "status", "", 32).strip().lower() or "in_progress"
    if status not in ("in_progress", "done", "blocked"):
        status = "in_progress"
    if status == "done":
        current = len(steps)
    note = _str_arg(args, "note", "", 200)
    plan = {"steps": steps, "current": current, "status": status,
            "note": note, "updated": C.ms()}
    sess = _sess(d)
    if sess is not None:
        sess["plan"] = plan
        sess["todos"] = _todos_from_plan(plan)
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
        return "error: no chat to rename"
    if sess.get("auto_titled"):
        return "this chat was already named"
    t = re.sub(r"\s+", " ", _str_arg(args, "title", "", 200)).strip()
    t = t.strip("\"'").rstrip(".!?")[:60].strip()
    if not t:
        return "error: empty title, chat not renamed"
    sess["title"] = t
    sess["auto_titled"] = True
    return "chat renamed to: " + t


# --------------------------------------------------------------------------
# Knowledge base (sqlite FTS5)
# --------------------------------------------------------------------------
_KB_LOCK = threading.Lock()


def _kb_connect():
    import sqlite3
    os.makedirs(os.path.dirname(os.path.abspath(C.KB_DB)) or ".", exist_ok=True)
    db = sqlite3.connect(C.KB_DB, timeout=10)
    db.execute("PRAGMA busy_timeout=10000")
    return db


def kb_init():
    """Create the FTS table if needed. Never raises: a broken knowledge base
    must not stop the backend importing."""
    try:
        with _KB_LOCK:
            db = _kb_connect()
            try:
                db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5("
                           "collection UNINDEXED, source UNINDEXED, body, "
                           "tokenize='unicode61')")
                db.commit()
            finally:
                db.close()
        return True
    except Exception:
        return False


def kb_add(name, text, collection="default"):
    """Index a document, replacing any earlier copy under the same
    collection+name so re-uploading a file does not duplicate it."""
    text = str(text or "")[:2_000_000]
    name = str(name or "document")[:200]
    collection = str(collection or "default")[:80]
    parts = [text[i:i + 1800] for i in range(0, len(text), 1400) if text[i:i + 1800].strip()]
    if not parts:
        return 0
    if not kb_init():
        raise RuntimeError("knowledge base is unavailable")
    with _KB_LOCK:
        db = _kb_connect()
        try:
            db.execute("DELETE FROM chunks WHERE collection=? AND source=?",
                       (collection, name))
            db.executemany("INSERT INTO chunks(collection,source,body) VALUES(?,?,?)",
                           [(collection, name, x) for x in parts])
            db.commit()
        finally:
            db.close()
    return len(parts)


def kb_search(q, collection=""):
    import sqlite3
    q = str(q or "").strip()[:300]
    collection = str(collection or "")[:80]
    terms = re.findall(r"[\w-]+", q)
    if not terms:
        return []
    expr = " OR ".join('"' + t.replace('"', "") + '"' for t in terms[:12])
    if not kb_init():
        return []
    db = _kb_connect()
    db.row_factory = sqlite3.Row
    try:
        if collection:
            rows = db.execute(
                "SELECT collection,source,body,bm25(chunks) score FROM chunks "
                "WHERE chunks MATCH ? AND collection=? ORDER BY score LIMIT 8",
                (expr, collection)).fetchall()
        else:
            rows = db.execute(
                "SELECT collection,source,body,bm25(chunks) score FROM chunks "
                "WHERE chunks MATCH ? ORDER BY score LIMIT 8", (expr,)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        db.close()
    return [dict(x) for x in rows]


# --------------------------------------------------------------------------
# Connectors and MCP tools
# --------------------------------------------------------------------------
_CONNECTOR_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}


def call_connector(slug, payload):
    slug = str(slug or "")[:64]
    fd = feature_data()
    x = next((z for z in fd.get("connectors", [])
              if isinstance(z, dict) and connector_slug(z.get("name", "")) == slug
              and z.get("enabled")), None)
    if not x or not valid_connector_url(x.get("url", "")):
        return "error: connector is unavailable or has an invalid HTTPS URL"
    if isinstance(payload, dict):
        data = payload
    else:
        raw = str(payload or "{}")
        if len(raw) > 256 * 1024:
            return "error: connector payload is larger than 256 KB"
        try:
            data = json.loads(raw)
        except ValueError:
            return "error: payload must be valid JSON"
    body = json.dumps(data).encode()
    if len(body) > 256 * 1024:
        return "error: connector payload is larger than 256 KB"
    method = str(x.get("method") or "POST").upper()
    if method not in _CONNECTOR_METHODS:
        return "error: connector method %r is not allowed" % method[:20]
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = str(x.get("token") or "")[:4096]
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(str(x["url"]), data=None if method == "GET" else body,
                                 headers=headers, method=method)
    try:
        with _checked_opener().open(req, timeout=25) as response:
            raw = response.read(8001)
            status = response.status
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(8001)
        except Exception:
            raw = b""
        status = e.code
    except Exception as e:
        return "error: connector request failed: %s" % str(e)[:500]
    text = raw[:8000].decode("utf-8", "replace")
    if len(raw) > 8000:
        text += "\n... (response truncated at 8000 bytes)"
    return "HTTP %s\n%s" % (status, text)


def _mcp_text(result):
    """Flatten an MCP result's content blocks to text."""
    if not isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False)[:8000]
    content = result.get("content")
    if isinstance(content, list):
        parts = []
        for block in content[:50]:
            if isinstance(block, dict):
                if block.get("type") == "text" or "text" in block:
                    parts.append(str(block.get("text") or ""))
                else:
                    parts.append("[%s content]" % str(block.get("type") or "non-text")[:30])
            elif block is not None:
                parts.append(str(block))
        text = "\n".join(x for x in parts if x).strip()
        if text:
            return text[:8000]
    if result.get("structuredContent") is not None:
        return json.dumps(result["structuredContent"], ensure_ascii=False)[:8000]
    return json.dumps(content if content is not None else result,
                      ensure_ascii=False)[:8000]


def call_mcp(name, args):
    name = str(name or "")
    if not name.startswith("mcp_") or "__" not in name[4:]:
        return "error: malformed MCP tool name"
    mcpid, toolname = name[4:].split("__", 1)
    if not mcpid or not toolname:
        return "error: malformed MCP tool name"
    server = next((x for x in feature_data().get("mcp_servers", [])
                   if isinstance(x, dict) and str(x.get("id", ""))[:8] == mcpid
                   and x.get("enabled")), None)
    if not server:
        return "error: MCP server disabled or missing"
    if not isinstance(args, dict):
        args = {}
    try:
        result = mcp_rpc(server, "tools/call",
                         {"name": toolname, "arguments": args}, timeout=60)
    except Exception as e:
        return "error: MCP tool %s failed: %s" % (toolname, str(e)[:500])
    if isinstance(result, dict) and result.get("isError"):
        return "error: " + _mcp_text(result)[:2000]
    return _mcp_text(result)


# --------------------------------------------------------------------------
# Todos, skills, subagents, desktop
# --------------------------------------------------------------------------
_TODO_STATUSES = ("pending", "in_progress", "completed")
_TODO_MAX = 50


def _todos_to_plan(todos):
    todos = [t for t in todos if isinstance(t, dict)] if isinstance(todos, list) else []
    steps = [str(t.get("content") or "")[:120] for t in todos]
    cur = next((i for i, t in enumerate(todos, 1)
                if t.get("status") == "in_progress"), 0)
    done = bool(todos) and all(t.get("status") == "completed" for t in todos)
    if cur == 0 and done:
        cur = len(todos)
    return {"steps": steps, "current": cur,
            "status": "done" if done else "in_progress",
            "note": "", "updated": C.ms()}


def _todos_from_plan(plan):
    if not isinstance(plan, dict):
        return []
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    try:
        cur = int(float(plan.get("current") or 0))
    except (TypeError, ValueError, OverflowError):
        cur = 0
    cur = max(0, min(cur, len(steps)))
    out = []
    for i, step in enumerate(steps[:_TODO_MAX], 1):
        if plan.get("status") == "done" or (cur and i < cur):
            st = "completed"
        elif i == cur:
            st = "in_progress"
        else:
            st = "pending"
        out.append({"content": str(step)[:200], "status": st, "priority": "medium"})
    return out


@register_handler("todo_write")
def handle_todo_write(args, d):
    todos = args.get("todos")
    if isinstance(todos, str):
        try:
            todos = json.loads(todos)
        except ValueError:
            return "error: todos must be a JSON array of {content, status} objects."
    if not isinstance(todos, list) or not todos:
        return "error: todo_write needs a non-empty todos list - the FULL list, not a delta."
    if len(todos) > _TODO_MAX:
        return "error: todo_write takes at most %d todos." % _TODO_MAX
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
        norm.append({"content": str(t["content"]).strip()[:200],
                     "status": st, "priority": pri})
    if len([t for t in norm if t["status"] == "in_progress"]) > 1:
        return "error: exactly ONE todo may be in_progress at a time."
    sess = _sess(d)
    if sess is not None:
        sess["todos"] = norm
        sess["plan"] = _todos_to_plan(norm)
    _emit(d, {"t": "plan", **_todos_to_plan(norm)})
    mark = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
    lines = ["%s %d. %s (%s)" % (mark[t["status"]], i, t["content"], t["priority"])
             for i, t in enumerate(norm, 1)]
    return "Todo list updated:\n" + "\n".join(lines)


@register_handler("load_skill")
def handle_load_skill(args, d):
    name = _str_arg(args, "skill", "", 120).strip().lower()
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
    avail = ", ".join(str(x.get("name"))[:80] for x in skills[:50]
                      if x.get("name")) or "(none)"
    return "error: no skill named %r. Available skills: %s" % (name, avail)


_TASK_TOOLS = {"glob", "grep", "read_file", "list_dir", "web_search",
               "fetch_page", "search_files"}
_TASK_MAX_CALLS = 8


@register_handler("task")
def handle_task(args, d):
    desc = _str_arg(args, "description", "", 200).strip()
    prompt = _str_arg(args, "prompt", "", 20000).strip()
    stype = _str_arg(args, "subagent_type", "", 32).strip().capitalize()
    if stype not in ("Explore", "Plan", "General"):
        stype = "General"
    if not prompt:
        return "error: task needs prompt - the full task for the subagent."
    be = getattr(P._TL, "task_be", None)
    bcfg = getattr(P._TL, "task_bcfg", None)
    if be and isinstance(bcfg, dict) and bcfg.get("model"):
        be, bcfg = str(be), dict(bcfg)
    else:
        cfg = _ctx(d).get("cfg")
        if not isinstance(cfg, dict) or not cfg:
            cfg = P.cfg()
        be = str(cfg.get("backend") or "openai")
        bcfg = dict(cfg.get(be) or {}) if isinstance(cfg.get(be), dict) else {}
    if not bcfg.get("model"):
        return "error: no model configured for the subagent."
    system = ("You are a %s subagent. You have ONLY read-only tools: glob, grep, "
              "read_file, list_dir, web_search, fetch_page. Never write, edit, or "
              "run code. Work efficiently: batch independent searches in one turn, "
              "read only the files you need, stop when you have the answer. Return "
              "a CONCISE summary (under 3000 chars) with file:line references for "
              "every claim. Do NOT paste full file contents." % stype)
    msgs = [{"role": "user", "content": prompt}]
    stop_event = _ctx(d).get("stop_event")
    # The provider layer only offers tools on this thread's allowlist, so the
    # subagent cannot even see a write tool. Restore whatever was there.
    prev_allow = getattr(P._TL, "tool_allowlist", None)
    P._TL.tool_allowlist = set(_TASK_TOOLS)
    try:
        for _ in range(6):
            if stop_event is not None and stop_event.is_set():
                raise ToolStopped("stopped by user")
            try:
                txt_out, calls = P.call(be, bcfg, system, msgs,
                                        lambda o: None, use_tools=True)
            except ToolStopped:
                raise
            except Exception as e:
                return "error: subagent model call failed: %s" % str(e)[:500]
            calls = [c for c in calls if isinstance(c, dict)][:_TASK_MAX_CALLS] \
                if isinstance(calls, list) else []
            msgs.append({"role": "assistant", "content": str(txt_out or ""),
                         "calls": calls})
            if not calls:
                break
            for k in calls:
                if stop_event is not None and stop_event.is_set():
                    raise ToolStopped("stopped by user")
                nm = str(k.get("name") or "")
                if nm not in _TASK_TOOLS:
                    msgs.append({"role": "tool", "id": k.get("id"), "name": nm,
                                 "content": "error: subagents may only use read-only "
                                            "tools. %s is not allowed." % nm,
                                 "denied": True})
                    continue
                try:
                    out = run_tool(nm, k.get("args") if isinstance(k.get("args"), dict)
                                   else {}, d)
                except ToolStopped:
                    raise
                except Exception as e:
                    out = "error: %s failed: %s" % (nm, e)
                msgs.append({"role": "tool", "id": k.get("id"), "name": nm,
                             "content": str(out)[:3000], "denied": False})
        else:
            msgs.append({"role": "user", "internal": True,
                         "content": "Subagent step limit reached. Write your final "
                                    "summary now from what you have."})
            try:
                txt_out, _ = P.call(be, bcfg, system, msgs,
                                    lambda o: None, use_tools=False)
                msgs.append({"role": "assistant", "content": str(txt_out or "")})
            except Exception:
                pass
    finally:
        if prev_allow is None:
            try:
                del P._TL.tool_allowlist
            except AttributeError:
                pass
        else:
            P._TL.tool_allowlist = prev_allow
    final = ""
    for m in reversed(msgs):
        if m.get("role") == "assistant" and str(m.get("content") or "").strip():
            final = str(m["content"]).strip()
            break
    if not final:
        return "error: subagent returned no summary."
    return "Subagent result (%s - %s):\n%s" % (stype, desc or "task", final[:4000])


# --- Desktop handlers ---

@register_handler("desktop_state")
def _desktop_state(args, d):
    return DT.get_state()


@register_handler("desktop_focus")
def _desktop_focus(args, d):
    target = _str_arg(args, "target", "", 300).strip()
    if not target:
        return "error: 'target' is required (e.g. 'helium', 'address:0x…', 'workspace:3')"
    return DT.focus(target)


@register_handler("desktop_open")
def _desktop_open(args, d):
    app = _str_arg(args, "app", "", 300).strip()
    if not app:
        return "error: 'app' is required"
    return DT.open_app(app)


@register_handler("desktop_place_chat")
def _desktop_place_chat(args, d):
    return DT.place_active_chat(_int_arg(args, "width", 620, 360, 3840),
                                _int_arg(args, "height", 780, 280, 2160),
                                _int_arg(args, "margin", 24, 0, 300))


@register_handler("desktop_screenshot")
def _desktop_screenshot(args, d):
    sid = _sid(d)
    if not sid:
        return "error: no chat open to save the screenshot into"
    monitor = _str_arg(args, "monitor", "", 80).strip() or None
    try:
        png = DT.screenshot(monitor=monitor,
                            max_width=_int_arg(args, "max_width", 1280, 256, 3840))
    except Exception as e:
        return "error: screenshot failed: %s" % str(e)[:500]
    if not isinstance(png, (bytes, bytearray)) or not png:
        return "error: screenshot failed: no image returned"
    png = bytes(png)
    ws = C.ensure_workspace(sid)
    fname = "desktop_%d_%s.png" % (int(time.time()), uuid.uuid4().hex[:6])
    with open(os.path.join(ws, fname), "wb") as f:
        f.write(png)
    aid = ""
    try:
        meta = W.store_attachment(sid, fname, png, "image/png")
        if isinstance(meta, dict):
            aid = str(meta.get("id") or "")
    except Exception:
        aid = ""
    return "screenshot saved (%d bytes, %s). image_id=%s" % (len(png), fname, aid)


def _coord(args, key):
    v = args.get(key)
    if v is None or isinstance(v, bool):
        return None
    try:
        return max(-10000, min(int(float(v)), 20000))
    except (TypeError, ValueError, OverflowError):
        return None


@register_handler("desktop_click")
def _desktop_click(args, d):
    x, y = _coord(args, "x"), _coord(args, "y")
    if x is None or y is None:
        return "error: desktop_click needs numeric x and y (from a screenshot)"
    button = _str_arg(args, "button", "", 16).strip().lower() or "left"
    if button not in ("left", "right", "middle"):
        return "error: button must be left, right or middle"
    return DT.click(x, y, button)


@register_handler("desktop_type")
def _desktop_type(args, d):
    text = args.get("text")
    if not isinstance(text, str) or not text:
        return "error: 'text' is required"
    if len(text) > 20000:
        return "error: text is longer than 20000 chars; type it in chunks"
    return DT.type_text(text)


@register_handler("desktop_key")
def _desktop_key(args, d):
    keys = _str_arg(args, "keys", "", 200).strip()
    if not keys:
        return "error: 'keys' is required"
    return DT.key(keys)


@register_handler("desktop_move_cursor")
def _desktop_move_cursor(args, d):
    x, y = _coord(args, "x"), _coord(args, "y")
    if x is None or y is None:
        return "error: desktop_move_cursor needs numeric x and y"
    return DT.move_cursor(x, y)


@register_handler("desktop_scroll")
def _desktop_scroll(args, d):
    direction = _str_arg(args, "direction", "", 16).strip().lower() or "down"
    if direction not in ("up", "down"):
        return "error: direction must be up or down"
    return DT.scroll(direction, _int_arg(args, "amount", 3, 1, 50))


@register_handler("ask_user")
def _ask_user(args, d):
    return "error: the questionnaire is shown by the chat loop; it cannot run as a tool"


GIT_READ = ("status", "diff", "log", "show", "blame", "branch", "tag", "remote")
GIT_WRITE = ("add", "commit", "checkout", "switch", "restore", "stash")


def _git_exec(args, d, allowed):
    import shlex
    sub = _str_arg(args, "subcommand", "", 32).strip().lower()
    if sub not in allowed:
        return f"error: subcommand must be one of: {', '.join(allowed)}"
    extra = _str_arg(args, "args", "", 4000).strip()
    try:
        argv = shlex.split(extra) if extra else []
    except ValueError as e:
        return f"error: could not parse args: {e}"
    cwd = C.ensure_workspace(_sid(d)) if _sid(d) and not _str_arg(args, "path", "", 512) else os.path.expanduser("~")
    path = _str_arg(args, "path", "", 512).strip()
    if path:
        cwd = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(cwd):
            return f"error: no such directory: {cwd}"
    if argv and argv[0] in ("-c", "--git-dir", "--work-tree", "--exec-path"):
        return "error: that git flag is not allowed here"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat", GIT_OPTIONAL_LOCKS="0")
    try:
        r = subprocess.run(["git", "-C", cwd, sub, *argv], capture_output=True, text=True,
                           timeout=60, env=env)
    except FileNotFoundError:
        return "error: git is not installed on this machine"
    except subprocess.TimeoutExpired:
        return f"error: git {sub} timed out after 60s"
    out = (r.stdout or "") + (("\n" + r.stderr) if (r.stderr or "").strip() else "")
    out = out.strip() or "(no output)"
    if len(out) > 20000:
        out = out[:20000] + "\n… truncated"
    return ("" if r.returncode == 0 else f"exit {r.returncode}\n") + out


@register_handler("git")
def _git_read(args, d):
    return _git_exec(args, d, GIT_READ)


@register_handler("git_write")
def _git_write(args, d):
    return _git_exec(args, d, GIT_WRITE)


def run_tool(name, args, d):
    """Run any tool by name, including connector_/mcp_ tools."""
    name = str(name or "")
    if not isinstance(args, dict):
        args = {}
    if not name:
        return "error: no tool name given"
    if name.startswith("connector_"):
        return call_connector(name[len("connector_"):], args.get("payload", "{}"))
    if name.startswith("mcp_"):
        return call_mcp(name, args)
    if name == "bash" and not str(args.get("description") or "").strip():
        cmd = str(args.get("command") or "").strip()
        args = {**args, "description": ("Run: " + cmd)[:60] if cmd
                else "Run shell command"}
    if name == "task" and not str(args.get("description") or "").strip():
        prompt = str(args.get("prompt") or "").strip()
        args = {**args, "description": ("Explore: " + prompt)[:60] if prompt
                else "Subagent task"}
    return execute_tool(name, args, d)


kb_init()
