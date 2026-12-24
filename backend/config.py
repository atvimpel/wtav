"""Paths, environment and small persistent stores.

Layout on disk (VIMPEL_DATA_DIR, else PCCHAT_DATA, else ~/.pcchat):

    workspaces/<session_id>/     one folder per chat — the workspace
        session.json              transcript, notebook, chat metadata
        artifacts/                artifact records for this chat
        attachments/              uploads belonging to this chat
        library/                  files this chat saved to the Library
        <other files>             whatever a python script wrote here
    workspaces/_shared/library/   library files shared by every chat
    knowledge.sqlite3            local knowledge base
    memory.json, notes.json, projects.json, usage.json, config.json …

The pre-workspace layout (sessions/, artifacts/, attachments/, library/)
is still read once at startup so old installs migrate instead of losing
history — see core/workspace.py.
"""
import copy, hashlib, json, os, re, shutil, threading, time
from backend import agents as AG

# ---- project paths ---------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)


def load_env(p):
    """Load KEY=value lines into os.environ (existing values win).

    Tolerates BOM, CRLF, `export KEY=`, quoted values and inline comments.
    A malformed file must never crash startup or half-load."""
    try:
        with open(p, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    pairs = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            continue
        v = v.strip()
        if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].rstrip()
        pairs.append((k, v))
    for k, v in pairs:
        os.environ.setdefault(k, v)
    return True


ENV_OK = load_env(PROJECT_ROOT + "/.env")
E = lambda k, d="": os.environ.get(k, d)

# ---- data root -------------------------------------------------------------
def _has_chats(d):
    ws = os.path.join(d, "workspaces")
    try:
        return os.path.isdir(ws) and any(
            not e.startswith("_") and os.path.isdir(os.path.join(ws, e))
            for e in os.listdir(ws))
    except OSError:
        return False


def _fresh(d):
    """true when d holds no real data yet: at most empty folders and server.log"""
    try:
        names = os.listdir(d)
    except OSError:
        return True
    for name in names:
        p = os.path.join(d, name)
        if name == "server.log" or name.startswith("."):
            continue
        if not os.path.isdir(p) or os.path.islink(p):
            return False
        try:
            if os.listdir(p):
                return False
        except OSError:
            return False
    return True


def _migrate_data(src, dst):
    """Carry a pre-rename (~/.pcchat) data folder over to the new place.

    Recursive merge, never overwriting, never following symlinks, and a
    failure on one entry does not strand the rest. Returns True when
    everything movable was moved."""
    ok = True
    try:
        names = os.listdir(src)
    except OSError:
        return False
    for name in names:
        if name == "MOVED.txt":
            continue
        s, d = os.path.join(src, name), os.path.join(dst, name)
        try:
            if os.path.islink(s):
                continue
            if os.path.isdir(s):
                if os.path.islink(d) or (os.path.exists(d) and not os.path.isdir(d)):
                    ok = False
                    continue
                os.makedirs(d, exist_ok=True)
                if not _migrate_data(s, d):
                    ok = False
                try:
                    os.rmdir(s)
                except OSError:
                    pass
            elif os.path.isfile(s):
                if not os.path.exists(d):
                    shutil.move(s, d)
            # special files (sockets, fifos) are left alone
        except OSError:
            ok = False
    if ok and os.path.abspath(src) != os.path.abspath(dst):
        try:
            with open(os.path.join(src, "MOVED.txt"), "x", encoding="utf-8") as f:
                f.write("vimpel moved this data folder to %s\n" % dst)
        except OSError:
            pass
    return ok


def _clean_path(v, default):
    v = str(v or "").strip()
    return os.path.abspath(os.path.expanduser(v)) if v else default


def _data_root():
    """VIMPEL_DATA_DIR wins; PCCHAT_DATA is the pre-rename name of the same setting"""
    old = _clean_path(E("PCCHAT_DATA") or E("PCCHAT_DIR"),
                      os.path.join(os.path.expanduser("~"), ".pcchat"))
    new_raw = E("VIMPEL_DATA_DIR") or E("VIMPEL_DATA")
    if not str(new_raw or "").strip():
        return old
    new = _clean_path(new_raw, old)
    if os.path.realpath(new) == os.path.realpath(old):
        return new
    # Refuse nested roots: migrating a folder into itself loses data.
    try:
        common = os.path.commonpath([os.path.realpath(new), os.path.realpath(old)])
        if common in (os.path.realpath(new), os.path.realpath(old)):
            return old
    except ValueError:
        pass
    try:
        os.makedirs(new, exist_ok=True)
        # installs from before the rename keep their chats in ~/.pcchat: carry them over once.
        # Migrate whenever the old root has chats the new one lacks, so a partial
        # earlier migration resumes instead of stranding files.
        if _has_chats(old) and not _has_chats(new):
            _migrate_data(old, new)
    except OSError:
        return old
    return new if _has_chats(new) or not _has_chats(old) else old


DATA = _data_root()

# Load .env from data directory (for user-specific API keys)
_data_env = DATA + "/.env"
if os.path.exists(_data_env):
    load_env(_data_env)
# agents.py reads env at import, before .env is loaded, and must agree with
# config on where data lives or bindings end up in a different folder.
AG.set_data_dir(DATA)
if str(E("AGENTS_ROOT") or "").strip():
    AG.AGENTS_ROOT = _clean_path(E("AGENTS_ROOT"), AG.AGENTS_ROOT)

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

for _d in (DATA, WS_ROOT, SHARE_D, MEM_DIR):
    try:
        os.makedirs(_d, exist_ok=True)
    except OSError:
        pass

# ---- limits ----------------------------------------------------------------
def _env_int(name, default, lo, hi):
    try:
        v = int(float(str(E(name, str(default))).strip()))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


MAX_IMG = _env_int("MAX_IMAGE_MB", 8, 1, 200) * 1024 * 1024
MAX_PDF = _env_int("MAX_PDF_MB", 25, 1, 500) * 1024 * 1024
MAX_PAGES = _env_int("MAX_PDF_PAGES", 80, 1, 2000)
IMG_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}

PY_TIMEOUT = _env_int("PYTHON_TIMEOUT", 120, 1, 3600)
PY_OUTPUT_MAX = _env_int("PYTHON_OUTPUT_KB", 0, 0, 102400) * 1024
PY_REPORT_MAX = _env_int("PYTHON_REPORT_KB", 96, 1, 102400) * 1024


# ---- workspace helpers -----------------------------------------------------
_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_WIN_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def valid_sid(sid):
    """True for a session id that is safe to use as a folder name and is not
    a reserved internal name. Server endpoints must reject anything else."""
    s = str(sid or "")
    return bool(_SID_RE.match(s)) and s != SHARED_WS and s.lower() not in _WIN_RESERVED


def _safe_sid(sid):
    """Session ids become folder names. A valid id maps to itself; anything
    else (empty, '..', punctuation, overlong) maps to a deterministic
    placeholder folder, never to the workspaces root and never colliding
    with a different id the way character-stripping did."""
    s = str(sid or "")
    if _SID_RE.match(s) and s.lower() not in _WIN_RESERVED:
        return s
    return "_invalid-" + hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:16]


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


def scratch_for(sid):
    """Throwaway folder for burner scripts the model runs. Lives in the data dir, never
    inside the chat's workspace or an agent's folder, so it can't pile up there."""
    return os.path.join(DATA, "runs", sid or "default")


_ENSURED_WS = set()
def ensure_workspace(sid):
    """Create the workspace folder and its sub-folders; return its path.

    v2: makedirs runs once per sid per process. It was called on every
    tool call (5000+ stat/makedirs in the profile) for a dir that already
    exists. If the dir was deleted, isdir check falls through to makedirs.
    """
    d = workspace_dir(sid)
    chat = chat_dir(sid)
    # key by resolved paths: binding a chat to an agent changes both folders
    key = (chat, d)
    if key in _ENSURED_WS and os.path.isdir(chat) and os.path.isdir(d):
        return d
    # the chat's bookkeeping always lives in its own folder; the working folder is only created
    # here when it is not an agent's folder (an agent's folder is made by agents.create_agent)
    os.makedirs(chat, exist_ok=True)
    for sub in ("attachments", "library"):
        os.makedirs(os.path.join(chat, sub), exist_ok=True)
    os.makedirs(d, exist_ok=True)
    if len(_ENSURED_WS) > 4096:
        _ENSURED_WS.clear()
    _ENSURED_WS.add(key)
    return d


def shared_library_dir():
    """Library files that belong to the user, not to one chat."""
    d = os.path.join(WS_ROOT, SHARED_WS, "library")
    os.makedirs(d, exist_ok=True)
    return d


# ---- small helpers ---------------------------------------------------------
def _type_ok(val, default):
    if isinstance(default, dict):
        return isinstance(val, dict)
    if isinstance(default, list):
        return isinstance(val, list)
    return True


def load(p, d):
    """Parsed file, or a copy of d when the file is missing. A file that exists
    but can't be parsed is moved aside to <name>.corrupt-<ms> so it is never
    overwritten. A permission error is NOT corruption: the file is left alone."""
    if not os.path.exists(p):
        return copy.deepcopy(d)
    try:
        with open(p, encoding="utf-8") as f:
            val = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        try:
            os.replace(p, f"{p}.corrupt-{ms()}")
        except OSError:
            pass
        return copy.deepcopy(d)
    except OSError:
        return copy.deepcopy(d)
    if not _type_ok(val, d):
        try:
            os.replace(p, f"{p}.corrupt-{ms()}")
        except OSError:
            pass
        return copy.deepcopy(d)
    return val


def load_strict(p, d):
    """Like load(), but raises if the file exists and can't be parsed. Use before saving."""
    if not os.path.exists(p):
        return copy.deepcopy(d)
    with open(p, encoding="utf-8") as f:
        val = json.load(f)
    if not _type_ok(val, d):
        raise ValueError(f"{p} contains {type(val).__name__}, expected {type(d).__name__}")
    return val


def _atomic_write(p, write_fn):
    """Write via a unique temp file in the same directory + os.replace.
    Preserves the existing file's mode; replaces a symlink itself rather
    than following it outside the intended folder."""
    d = os.path.dirname(os.path.abspath(p))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{os.path.basename(p)}.{os.getpid()}-{time.monotonic_ns()}.tmp")
    mode = None
    try:
        if os.path.exists(p) and not os.path.islink(p):
            mode = os.stat(p).st_mode & 0o777
    except OSError:
        pass
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            write_fn(f)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        os.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def save(p, o):
    _atomic_write(p, lambda f: json.dump(o, f, indent=1, ensure_ascii=False))


ms = lambda: int(time.time() * 1000)


def write_text(p, text):
    """Write plain text (never JSON-encoded) — used by write_file and friends."""
    _atomic_write(p, lambda f: f.write(text if isinstance(text, str) else str(text)))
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


# ---- persistent memory -----------------------------------------------------
MEM_BUDGET = _env_int("MEMORY_PROMPT_CHARS", 6000, 0, 200000)
_MEM_LOCK = threading.RLock()
MEM_AREA_MAX = 256 * 1024
MEM_MAX = 2000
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
            try:
                with open(p, "x", encoding="utf-8") as f:
                    f.write("# " + name.title() + "\n\n" + desc + "\n")
            except OSError:
                pass
    try:
        names = os.listdir(MEM_DIR)
    except OSError:
        return sorted(MEM_DEFAULT_AREAS)
    return sorted(os.path.splitext(x)[0] for x in names if x.endswith(".md") and MEM_AREA_RE.fullmatch(os.path.splitext(x)[0]))

def mem_area_read(name):
    p = mem_area_path(name)
    try:
        with open(p, encoding="utf-8") as f: return f.read(MEM_AREA_MAX + 1)
    except (OSError, UnicodeDecodeError): return ""

def mem_area_write(name, content, append=False):
    p = mem_area_path(name)
    text = str(content or "")
    if not text.strip(): return "error: empty memory content"
    with _MEM_LOCK:
        if append and os.path.exists(p):
            old = mem_area_read(name)
            text = old.rstrip() + "\n\n" + text.lstrip()
        if len(text.encode("utf-8", "replace")) > MEM_AREA_MAX:
            return "error: memory area would exceed 256 KB"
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


def _mem_ts(v):
    try:
        return max(0, int(float(v)))
    except (TypeError, ValueError):
        return 0


def mem_load():
    """Normalised memory list. Older entries ({id, fact}) gain the newer fields on read."""
    out = []
    seen_ids = set()
    for idx, x in enumerate(load(MEM_P, [])):
        if not isinstance(x, dict) or not str(x.get("fact", "")).strip():
            continue
        t = _mem_ts(x.get("created") or x.get("updated"))
        mid = str(x.get("id") or "").strip()
        if not mid or mid in seen_ids:
            mid = f"mem{idx}"
            while mid in seen_ids:
                mid += "x"
        seen_ids.add(mid)
        out.append({"id": mid, "fact": str(x["fact"]),
                    "category": str(x.get("category") or "general"),
                    "source": str(x.get("source") or "user"),
                    "created": t, "updated": _mem_ts(x.get("updated")) or t})
    return out


def mem_date(t):
    return time.strftime("%Y-%m-%d", time.localtime((t or 0) / 1000)) if t else "unknown"


def mem_add(fact, category="general", source="agent"):
    import uuid
    fact = " ".join(str(fact or "").split())[:400]
    if not fact:
        return "error: empty fact"
    with _MEM_LOCK:
        return _mem_add_locked(fact, category, source)


def _mem_add_locked(fact, category, source):
    import uuid
    L = mem_load()
    for x in L:
        if x["fact"].lower() == fact.lower():
            return f"already saved as memory:{x['id']}"
    if len(L) >= MEM_MAX:
        return "error: memory is full; forget something first"
    t = ms()
    existing = {x["id"] for x in L}
    i = uuid.uuid4().hex[:6]
    while i in existing:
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
    with _MEM_LOCK:
        L = mem_load()
        for x in L:
            if x["id"] == i:
                x.update(fact=fact, updated=ms())
                save(MEM_P, L)
                return f"updated memory:{i}"
    return "error: no such memory"


def mem_forget(i):
    with _MEM_LOCK:
        L = mem_load()
        M = [x for x in L if x["id"] != i]
        if len(M) == len(L):
            return "error: no such memory"
        save(MEM_P, M)
    return "forgotten"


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
