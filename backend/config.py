"""Paths, environment and small persistent stores.

Layout on disk (VIMPEL_DATA_DIR, else PCCHAT_DATA, else ~/.pcchat):

    workspaces/<session_id>/     one folder per chat — the workspace
        session.json              transcript, notebook, chat metadata
        artifacts/                artifact records for this chat
        attachments/              uploads belonging to this chat
        library/                  files this chat saved to the Library
        <other files>             whatever a python script wrote here
    workspaces/_shared/library/   library files shared by every chat
    ui/                          theme tokens + custom css
    knowledge.sqlite3            local knowledge base
    memory.json, notes.json, projects.json, usage.json, config.json …

The pre-workspace layout (sessions/, artifacts/, attachments/, library/)
is still read once at startup so old installs migrate instead of losing
history — see core/workspace.py.
"""
import json, os, re, shutil, time
from backend import agents as AG

# ---- project paths ---------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)


def load_env(p):
    try:
        for ln in open(p):
            ln = ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            k, v = ln.split("=", 1)
            v = v.strip()
            if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            os.environ.setdefault(k.strip().removeprefix("export "), v)
        return True
    except OSError:
        return False


ENV_OK = load_env(PROJECT_ROOT + "/.env")
E = lambda k, d="": os.environ.get(k, d)

# ---- data root -------------------------------------------------------------
def _has_chats(d):
    ws = os.path.join(d, "workspaces")
    return os.path.isdir(ws) and any(not e.startswith("_") for e in os.listdir(ws))


def _fresh(d):
    """true when d holds no real data yet: at most empty folders and server.log"""
    for name in os.listdir(d):
        p = os.path.join(d, name)
        if name == "server.log" or name.startswith("."):
            continue
        if not os.path.isdir(p) or os.listdir(p):
            return False
    return True


def _migrate_data(src, dst):
    """carry a pre-rename (~/.pcchat) data folder over to the new place, never overwriting"""
    for name in os.listdir(src):
        s, d = os.path.join(src, name), os.path.join(dst, name)
        if os.path.isdir(s):
            os.makedirs(d, exist_ok=True)
            for inner in os.listdir(s):
                if not os.path.exists(os.path.join(d, inner)):
                    shutil.move(os.path.join(s, inner), os.path.join(d, inner))
        elif not os.path.exists(d):
            shutil.move(s, d)
    try:
        with open(os.path.join(src, "MOVED.txt"), "w") as f:
            f.write("vimpel moved this data folder to %s\n" % dst)
    except OSError:
        pass


def _data_root():
    """VIMPEL_DATA_DIR wins; PCCHAT_DATA is the pre-rename name of the same setting"""
    new = E("VIMPEL_DATA_DIR") or E("VIMPEL_DATA")
    old = os.path.expanduser(E("PCCHAT_DATA", "~/.pcchat"))
    if not new:
        return old
    new = os.path.expanduser(new)
    if new == old:
        return new
    try:
        os.makedirs(new, exist_ok=True)
        # installs from before the rename keep their chats in ~/.pcchat: carry them over once
        if _fresh(new) and _has_chats(old):
            _migrate_data(old, new)
    except OSError:
        return old
    return new if _has_chats(new) or not _has_chats(old) else old


DATA = _data_root()

SD = DATA + "/sessions"
AD = DATA + "/artifacts"
LD = DATA + "/library"
ATD = DATA + "/attachments"

WS_ROOT = DATA + "/workspaces"
SHARED_WS = "_shared"

CFG_P = DATA + "/config.json"
MEM_P = DATA + "/memory.json"
MEM_DIR = DATA + "/memory"
PRJ_P = DATA + "/projects.json"
FEATURE_P = DATA + "/features.json"
NOTES_P = DATA + "/notes.json"
PROMPTS_P = DATA + "/prompts.json"
USAGE_P = DATA + "/usage.json"
SHARE_D = DATA + "/shares"
KB_DB = DATA + "/knowledge.sqlite3"

UI_DIR = DATA + "/ui"
UI_THEME_P = UI_DIR + "/theme.json"
UI_CSS_P = UI_DIR + "/custom.css"

for _d in (DATA, WS_ROOT, SHARE_D, UI_DIR, MEM_DIR):
    os.makedirs(_d, exist_ok=True)

# ---- limits ----------------------------------------------------------------
MAX_IMG = int(E("MAX_IMAGE_MB", "8")) * 1024 * 1024
MAX_PDF = int(E("MAX_PDF_MB", "25")) * 1024 * 1024
MAX_PAGES = int(E("MAX_PDF_PAGES", "80"))
IMG_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}

PY_TIMEOUT = int(E("PYTHON_TIMEOUT", "120"))
PY_OUTPUT_MAX = int(E("PYTHON_OUTPUT_KB", "0")) * 1024
PY_REPORT_MAX = int(E("PYTHON_REPORT_KB", "96")) * 1024


# ---- workspace helpers -----------------------------------------------------
def _safe_sid(sid):
    """Session ids become folder names — keep them to a safe alphabet."""
    return re.sub(r"[^A-Za-z0-9_-]", "", str(sid or ""))[:64]


def legacy_chat_dir(sid):
    """The folder a conversation had before it was bound to an agent."""
    return os.path.join(WS_ROOT, _safe_sid(sid))


def chat_dir(sid):
    """The conversation's own folder: transcript, attachments, library. Once the conversation
    has an agent this is ~/agents/<agent>/.sessions/<id>/; before that it is the data folder."""
    return AG.session_dir_for(sid) or legacy_chat_dir(sid)


def workspace_dir(sid):
    """The folder the chat works in. For a chat bound to an agent that is the agent's folder
    in ~/agents; otherwise it is the chat's own folder."""
    agent_ws = AG.workspace_for(sid) if sid else None
    return agent_ws or chat_dir(sid)


def ws_session_path(sid):
    return os.path.join(chat_dir(sid), "session.json")


def ws_artifacts_dir(sid):
    return os.path.join(chat_dir(sid), "artifacts")


def ws_attachments_dir(sid):
    return os.path.join(chat_dir(sid), "attachments")


def ws_library_dir(sid):
    return os.path.join(chat_dir(sid), "library")


_ENSURED_WS = set()
def ensure_workspace(sid):
    """Create the workspace folder and its sub-folders; return its path.

    v2: makedirs runs once per sid per process. It was called on every
    tool call (5000+ stat/makedirs in the profile) for a dir that already
    exists. If the dir was deleted, isdir check falls through to makedirs.
    """
    d = workspace_dir(sid)
    chat = chat_dir(sid)
    if sid in _ENSURED_WS and os.path.isdir(chat) and os.path.isdir(d):
        return d
    # the chat's bookkeeping always lives in its own folder; the working folder is only created
    # here when it is not an agent's folder (an agent's folder is made by agents.create_agent)
    os.makedirs(chat, exist_ok=True)
    for sub in ("attachments", "library"):
        os.makedirs(os.path.join(chat, sub), exist_ok=True)
    os.makedirs(d, exist_ok=True)
    _ENSURED_WS.add(sid)
    return d


def shared_library_dir():
    """Library files that belong to the user, not to one chat."""
    d = os.path.join(WS_ROOT, SHARED_WS, "library")
    os.makedirs(d, exist_ok=True)
    return d


# ---- small helpers ---------------------------------------------------------
def load(p, d):
    """Parsed file, or d when the file is missing. A file that exists but can't
    be parsed is moved aside to <name>.corrupt-<ms> so it is never overwritten."""
    if not os.path.exists(p):
        return d
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        try:
            os.replace(p, f"{p}.corrupt-{ms()}")
        except OSError:
            pass
        return d


def load_strict(p, d):
    """Like load(), but raises if the file exists and can't be parsed. Use before saving."""
    if not os.path.exists(p):
        return d
    with open(p) as f:
        return json.load(f)


def save(p, o):
    # unique tmp per write: a fixed "<p>.tmp" let two concurrent saves clobber each other
    tmp = f"{p}.{os.getpid()}-{time.monotonic_ns()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(o, f, indent=1)
        os.replace(tmp, p)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise


ms = lambda: int(time.time() * 1000)


def write_text(p, text):
    """Write plain text (never JSON-encoded) — used by write_file and friends."""
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text if isinstance(text, str) else str(text))
    return p


# ---- system instructions ----------------------------------------------------
INSTRUCTIONS_PATH = PROJECT_ROOT + "/system_instructions.txt"


def system_prompt():
    """Return the system prompt: prefer system_instructions.txt, then SYSTEM_PROMPT env var."""
    try:
        with open(INSTRUCTIONS_PATH, "r", encoding="utf-8") as f:
            content = f.read().strip()
            if content:
                return content
    except OSError:
        pass
    return E("SYSTEM_PROMPT", "")


# ---- UI source of truth ----------------------------------------------------
UI_COLORS = ["base", "raised", "overlay", "subtle", "elevated", "text", "text-muted",
             "text-subtle", "border", "border-light", "accent", "accent-hover",
             "accent-alt", "error", "warning", "on-accent"]
UI_DEFAULT = {
    "dark": {"base": "#0d0d0f", "raised": "#15151a", "overlay": "#1d1d24", "subtle": "#18181e",
             "elevated": "#26262f", "text": "#ecebf2", "text-muted": "#a3a2b3",
             "text-subtle": "#6e6d80", "border": "#33333f", "border-light": "#24242c",
             "accent": "#ff5a36", "accent-hover": "#e0432a", "accent-alt": "#2bb673",
             "error": "#e5484d", "warning": "#f5a524", "on-accent": "#ffffff"},
    "light": {"base": "#f5f3ee", "raised": "#ebe8e0", "overlay": "#e0dcd2", "subtle": "#e8e4da",
              "elevated": "#d4cfc2", "text": "#1c1b22", "text-muted": "#5a5866",
              "text-subtle": "#8a8795", "border": "#a8a49a", "border-light": "#d6d1c5",
              "accent": "#ff5a36", "accent-hover": "#e0432a", "accent-alt": "#2bb673",
              "error": "#e5484d", "warning": "#f5a524", "on-accent": "#ffffff"}}
UI_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
UI_CSS_BAD = re.compile(r"@import|</?style|<script|url\s*\(\s*['\"]?https?:|expression\s*\(", re.I)
UI_CSS_MAX = 32768


def ui_theme():
    t = load(UI_THEME_P, None)
    if not isinstance(t, dict) or "dark" not in t or "light" not in t:
        t = json.loads(json.dumps(UI_DEFAULT))
        save(UI_THEME_P, t)
    return t


def ui_custom_css():
    try:
        with open(UI_CSS_P, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def ui_theme_css():
    t = ui_theme()
    edge = "--color-edge:color-mix(in srgb,var(--color-text) 62%,var(--color-base))"

    def block(sel, pal):
        decl = ";".join(f"--color-{k}:{pal[k]}" for k in UI_COLORS if k in pal)
        return sel + "{" + decl + ";" + edge + "}"

    return (block(":root", t["dark"]) + "\n@media(prefers-color-scheme:light){"
            + block(":root:not([data-theme=dark])", t["light"]) + "}\n"
            + block("[data-theme=light]", t["light"]) + "\n")


def ui_version():
    m = lambda p: int(os.path.getmtime(p) * 1000) if os.path.exists(p) else 0
    return {"theme": m(UI_THEME_P), "custom": m(UI_CSS_P),
            "page": m(os.path.join(PROJECT_ROOT, "index.html"))}


def ui_set_color(token, dark="", light=""):
    token = str(token or "").strip().lower()
    if token not in UI_COLORS:
        return "error: unknown token. use one of: " + ", ".join(UI_COLORS)
    dark, light = str(dark or "").strip(), str(light or "").strip()
    if not dark and not light:
        return "error: give dark and/or light as #rrggbb"
    if any(v and not UI_HEX.match(v) for v in (dark, light)):
        return "error: colours must be #rrggbb"
    t = ui_theme()
    if dark:
        t["dark"][token] = dark.lower()
    if light:
        t["light"][token] = light.lower()
    save(UI_THEME_P, t)
    return f"set {token} (applies live)"


def ui_set_css(css, append=False):
    css = str(css or "")
    if not css.strip():
        return "error: empty css"
    if UI_CSS_BAD.search(css):
        return "error: css may not import remote resources or contain markup"
    os.makedirs(UI_DIR, exist_ok=True)
    old = ui_custom_css() if append else ""
    new = (old + ("\n" if old and not old.endswith("\n") else "") + css) if append else css
    if len(new.encode()) > UI_CSS_MAX:
        return "error: custom css would exceed 32 KB"
    with open(UI_CSS_P, "w", encoding="utf-8") as f:
        f.write(new)
    return ("custom css appended" if append else "custom css replaced") + " (applies live)"


# ---- persistent memory -----------------------------------------------------
MEM_BUDGET = int(E("MEMORY_PROMPT_CHARS", "6000"))
MEM_AREA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
MEM_DEFAULT_AREAS = {
    "profile": "Stable facts about the user: identity, preferences, accessibility needs, and communication style.",
    "projects": "Ongoing projects, goals, decisions, and useful project context.",
    "instructions": "Durable instructions the user has explicitly asked the assistant to follow.",
    "notes": "Other durable notes that do not belong in the more specific areas.",
}

def _mem_area(name):
    name = str(name or "").strip().lower()
    if not MEM_AREA_RE.fullmatch(name):
        raise ValueError("invalid memory area")
    return name

def mem_area_path(name):
    return os.path.join(MEM_DIR, _mem_area(name) + ".md")

def mem_areas():
    os.makedirs(MEM_DIR, exist_ok=True)
    for name, desc in MEM_DEFAULT_AREAS.items():
        p = mem_area_path(name)
        if not os.path.exists(p):
            write_text(p, "# " + name.title() + "\n\n" + desc + "\n")
    return sorted(os.path.splitext(x)[0] for x in os.listdir(MEM_DIR) if x.endswith(".md") and MEM_AREA_RE.fullmatch(os.path.splitext(x)[0]))

def mem_area_read(name):
    p = mem_area_path(name)
    try:
        with open(p, encoding="utf-8") as f: return f.read()
    except OSError: return ""

def mem_area_write(name, content, append=False):
    p = mem_area_path(name)
    text = str(content or "")
    if not text.strip(): return "error: empty memory content"
    if append and os.path.exists(p):
        old = mem_area_read(name)
        text = old.rstrip() + "\n\n" + text.lstrip()
    write_text(p, text if text.endswith("\n") else text + "\n")
    return "updated memory area:" + _mem_area(name)

_MEM_BLOCK_CACHE = {"key": None, "val": ""}
def mem_areas_block():
    try:
        names = mem_areas()
        key = []
        for name in names:
            try:
                st = os.stat(mem_area_path(name))
                key.append((name, st.st_mtime_ns, st.st_size))
            except OSError:
                key.append((name, 0, 0))
        key = tuple(key)
        if key == _MEM_BLOCK_CACHE["key"]:
            return _MEM_BLOCK_CACHE["val"]
        parts = []
        for name in names:
            text = mem_area_read(name).strip()
            if text: parts.append("## " + name + "\n" + text)
        val = "\n\n".join(parts) or "(empty)"
        _MEM_BLOCK_CACHE["key"] = key
        _MEM_BLOCK_CACHE["val"] = val
        return val
    except Exception:
        parts = []
        for name in mem_areas():
            text = mem_area_read(name).strip()
            if text: parts.append("## " + name + "\n" + text)
        return "\n\n".join(parts) or "(empty)"


def mem_load():
    """Normalised memory list. Older entries ({id, fact}) gain the newer fields on read."""
    out = []
    for x in load(MEM_P, []):
        if not isinstance(x, dict) or not str(x.get("fact", "")).strip():
            continue
        t = int(x.get("created") or x.get("updated") or 0)
        out.append({"id": str(x.get("id") or ""), "fact": str(x["fact"]),
                    "category": str(x.get("category") or "general"),
                    "source": str(x.get("source") or "user"),
                    "created": t, "updated": int(x.get("updated") or t)})
    return out


def mem_date(t):
    return time.strftime("%Y-%m-%d", time.localtime((t or 0) / 1000)) if t else "unknown"


def mem_add(fact, category="general", source="agent"):
    import uuid
    fact = " ".join(str(fact or "").split())[:400]
    if not fact:
        return "error: empty fact"
    L = mem_load()
    for x in L:
        if x["fact"].lower() == fact.lower():
            return f"already saved as memory:{x['id']}"
    t = ms()
    i = uuid.uuid4().hex[:6]
    L.append({"id": i, "fact": fact,
              "category": " ".join(str(category or "general").split())[:40] or "general",
              "source": source, "created": t, "updated": t})
    save(MEM_P, L)
    return f"saved memory:{i}"


def mem_update(i, fact):
    fact = " ".join(str(fact or "").split())[:400]
    if not fact:
        return "error: empty fact"
    L = mem_load()
    for x in L:
        if x["id"] == i:
            x.update(fact=fact, updated=ms())
            save(MEM_P, L)
            return f"updated memory:{i}"
    return "error: no such memory"


def mem_forget(i):
    L = mem_load()
    M = [x for x in L if x["id"] != i]
    save(MEM_P, M)
    return "forgotten" if len(M) < len(L) else "error: no such memory"


def mem_search(q):
    q = str(q or "").lower().strip()
    hits = [x for x in mem_load() if q and q in (x["fact"] + " " + x["category"]).lower()]
    return "\n".join(f"- [{x['id']}] ({x['category']}, {mem_date(x['updated'])}) {x['fact']}"
                     for x in hits) or "no matching memories"


def mem_block():
    """Newest-first memories that fit the prompt budget; the rest stay reachable via search_memory."""
    L = sorted(mem_load(), key=lambda x: -x["updated"])
    lines, used, hidden = [], 0, 0
    for x in L:
        line = f"- [{x['id']}] ({x['category']}, {mem_date(x['updated'])}) {x['fact']}"
        if used + len(line) > MEM_BUDGET:
            hidden += 1
            continue
        lines.append(line)
        used += len(line) + 1
    txt = "\n".join(lines) or "(empty)"
    if hidden:
        txt += f"\n({hidden} older memories not shown; use search_memory to look for them)"
    return txt
