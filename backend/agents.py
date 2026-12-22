"""Agents: each one has its own folder in ~/agents and a .soul folder of markdown files.

Layout of an agent:

    ~/agents/<name>/             the agent's workspace: chats bound to it work here
    ~/agents/<name>/.soul/*.md   how the agent should act; read in name order and
                                 used as its system instructions

When a chat is bound to an agent, the agent's soul replaces the free-form "system"
text from .pcchat/config.json. The harness rules (tools, safety, the script runner)
are still added, so an agent can change how it behaves but not what the tools allow.

Bindings (which chat uses which agent) live in .pcchat/agent_bindings.json.
This module imports nothing from the rest of the backend, so config.py can use it.
"""
import hashlib, json, os, re, shutil, threading, time

AGENTS_ROOT = os.path.abspath(os.path.expanduser(
    str(os.environ.get("AGENTS_ROOT") or "~/agents").strip() or "~/agents"))
SOUL_DIR = ".soul"
SESSIONS_DIR = ".sessions"
SOUL_MAX_BYTES = 24 * 1024
SOUL_FILE_MAX_BYTES = 12 * 1024   # per file, the same limit OpenClaw uses for its bootstrap files
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
# the same data folder config.py uses (VIMPEL_DATA_DIR, else PCCHAT_DATA, else PCCHAT_DIR, else ~/.pcchat).
# Defined here, before anything reads it, so importing this module can't fail.
_DATA = (os.environ.get("VIMPEL_DATA_DIR") or os.environ.get("VIMPEL_DATA")
         or os.environ.get("PCCHAT_DATA") or os.environ.get("PCCHAT_DIR")
         or os.path.join(os.path.expanduser("~"), ".pcchat"))
_DATA = os.path.abspath(os.path.expanduser(str(_DATA).strip() or os.path.join(os.path.expanduser("~"), ".pcchat")))
BINDINGS = os.path.join(_DATA, "agent_bindings.json")


def set_data_dir(data):
    global BINDINGS, _DATA
    if not str(data or "").strip():
        return
    _DATA = os.path.abspath(os.path.expanduser(str(data).strip()))
    BINDINGS = os.path.join(_DATA, "agent_bindings.json")
_LOCK = threading.Lock()

# the three files every .soul folder expects, in the order they are read:
#   identity.md     who the agent is: its name, role and who it works for
#   personality.md  how it acts: tone, how much to explain, when to ask before acting
#   user.md         who it is working with: their preferences and context
SOUL_FILES = ("identity.md", "personality.md", "user.md")
DEFAULT_SOUL = {
    "identity.md": "# Identity\n\nWho this agent is, in a few lines: its name, its role, and who it works for.\n",
    "personality.md": "# Personality\n\nHow it should act: tone, how much to explain, when to ask before acting, and what it will not do.\n",
    "user.md": "# User\n\nWho it is working with: their preferences, their context, and how they like to be addressed.\n",
}


class AgentError(ValueError):
    pass


def check_name(name):
    n = str(name or "").strip().lower()
    if n in ("con", "prn", "aux", "nul") or re.fullmatch(r"(com|lpt)[1-9]", n):
        raise AgentError("that agent name is reserved")
    if not NAME_RE.match(n):
        raise AgentError("agent names use lowercase letters, digits, '-' and '_' (max 40 characters)")
    return n


def agent_dir(name):
    return os.path.join(AGENTS_ROOT, check_name(name))


def list_agents():
    """Every folder in ~/agents that has a .soul folder, sorted by name."""
    out = []
    if not os.path.isdir(AGENTS_ROOT):
        return out
    try:
        names = sorted(os.listdir(AGENTS_ROOT))
    except OSError:
        return out
    for name in names:
        d = os.path.join(AGENTS_ROOT, name)
        if NAME_RE.match(name) and os.path.isdir(os.path.join(d, SOUL_DIR)):
            out.append({"name": name, "path": d})
    return out


def create_agent(name):
    """Make ~/agents/<name> with a starter .soul folder. Refuses to overwrite an existing agent."""
    n = check_name(name)
    d = os.path.join(AGENTS_ROOT, n)
    soul = os.path.join(d, SOUL_DIR)
    if os.path.exists(soul):
        raise AgentError(f"agent '{n}' already exists")
    if os.path.exists(d) and not os.path.isdir(d):
        raise AgentError(f"'{d}' exists and is not a folder")
    os.makedirs(soul, exist_ok=True)
    for fn in SOUL_FILES:
        try:
            with open(os.path.join(soul, fn), "x", encoding="utf8") as f:
                f.write(DEFAULT_SOUL[fn])
        except FileExistsError:
            pass
    return {"name": n, "path": d}


def soul_text(name):
    """The agent's instructions: identity.md, personality.md and user.md from its .soul folder, in that
    order, capped in size. Missing or empty files are skipped. Returns "" when there is no soul,
    so the caller can fall back to config.json."""
    try:
        d = os.path.join(agent_dir(name), SOUL_DIR)
    except AgentError:
        return ""
    if not os.path.isdir(d):
        return ""
    try:
        present = {f.lower(): f for f in sorted(os.listdir(d))}
    except OSError:
        return ""
    parts, used = [], 0
    for want in SOUL_FILES:
        fn = present.get(want)
        if not fn:
            continue
        try:
            with open(os.path.join(d, fn), "rb") as f:
                body = f.read(SOUL_FILE_MAX_BYTES + 1).decode("utf8", "replace").strip()
        except OSError:
            continue
        if not body:
            continue
        room = SOUL_MAX_BYTES - used
        if room <= 0:
            break
        body = body.encode("utf8")[:min(room, SOUL_FILE_MAX_BYTES)].decode("utf8", "ignore")
        used += len(body.encode("utf8"))
        # the file's own "# Title" line would repeat the heading we add, so drop it
        lines = body.splitlines()
        if lines and lines[0].lstrip().startswith("#"):
            body = "\n".join(lines[1:]).strip()
        if not body:
            continue
        parts.append(f"## {want[:-3].capitalize()}\n{body}")
    return "\n\n".join(parts)


def _read_bindings():
    try:
        with open(BINDINGS, encoding="utf8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        # Quarantine instead of returning {}: the next bind() would otherwise
        # overwrite every existing binding with just the new one.
        try:
            os.replace(BINDINGS, f"{BINDINGS}.corrupt-{int(time.time() * 1000)}")
        except OSError:
            pass
        return {}
    except OSError:
        return {}
    return data if isinstance(data, dict) else {}


def bound_agent(sid):
    """The agent name a chat is bound to, or '' for none."""
    data = _read_bindings()
    name = data.get(str(sid)) or data.get(_safe_sid(sid)) or ""
    try:
        return check_name(name) if name else ""
    except AgentError:
        return ""


_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_WIN_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def _safe_sid(sid):
    """Identical to config._safe_sid: valid ids map to themselves, anything
    else to a deterministic placeholder (never the parent folder)."""
    s = str(sid or "")
    if _SID_RE.match(s) and s.lower() not in _WIN_RESERVED:
        return s
    return "_invalid-" + hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:16]


def session_dir(name, sid):
    """Where a conversation's files live: ~/agents/<name>/.sessions/<sid>/."""
    return os.path.join(agent_dir(name), SESSIONS_DIR, _safe_sid(sid))


def session_dir_for(sid):
    """The bound agent's session folder for this conversation, or None when it has no agent yet."""
    name = bound_agent(sid)
    if not name:
        return None
    try:
        return session_dir(name, sid)
    except AgentError:
        return None


def bound_session_ids():
    """Conversations that already live in an agent's .sessions folder."""
    out = []
    for sid, name in _read_bindings().items():
        try:
            if _SID_RE.match(str(sid)) and os.path.isdir(session_dir(name, sid)):
                out.append(str(sid))
        except AgentError:
            continue
    return out


def bind(sid, name, legacy_dir=None):
    """Bind a conversation to an agent ('' unbinds it). When it is bound, its folder moves
    from the old data folder (legacy_dir) into the agent's .sessions folder.

    The folder moves BEFORE the binding is recorded, so a failed move never
    leaves a binding pointing at an empty session folder."""
    key = _safe_sid(sid)
    checked = check_name(name) if name else ""
    moved_from = None
    with _LOCK:
        if checked and legacy_dir and os.path.isdir(legacy_dir):
            dst = session_dir(checked, sid)
            if os.path.abspath(legacy_dir) != os.path.abspath(dst) and not os.path.exists(dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(legacy_dir, dst)
                moved_from = (dst, legacy_dir)
        try:
            data = _read_bindings()
            if checked:
                data[key] = checked
            else:
                data.pop(key, None)
                data.pop(str(sid), None)
            os.makedirs(os.path.dirname(BINDINGS) or ".", exist_ok=True)
            tmp = f"{BINDINGS}.{os.getpid()}-{time.monotonic_ns()}.tmp"
            try:
                with open(tmp, "w", encoding="utf8") as f:
                    json.dump(data, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, BINDINGS)
            except BaseException:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
        except BaseException:
            if moved_from:
                try:
                    shutil.move(moved_from[0], moved_from[1])
                except OSError:
                    pass
            raise


def workspace_for(sid):
    """The agent's folder when the chat is bound to one, else None."""
    name = bound_agent(sid)
    if not name:
        return None
    try:
        return agent_dir(name)
    except AgentError:
        return None


def soul_stamp(sid):
    """A value that changes whenever the chat's agent soul changes, so the cached system
    prompt is rebuilt the moment a .soul file is edited (not a minute later)."""
    try:
        name = bound_agent(sid) or default_agent()
        d = os.path.join(agent_dir(name), SOUL_DIR)
    except AgentError:
        return ""
    try:
        return str(max((os.path.getmtime(os.path.join(d, f)) for f in os.listdir(d) if f.endswith(".md")), default=0))
    except OSError:
        return ""


def _default_file():
    return os.path.join(_DATA, "default_agent")


def default_agent():
    """The agent every new conversation starts with: AGENT_DEFAULT if set, else the one chosen
    with /agent default, else 'default'."""
    env = os.environ.get("AGENT_DEFAULT", "").strip()
    if env:
        try:
            return check_name(env)
        except AgentError:
            pass
    try:
        with open(_default_file(), encoding="utf8") as f:
            saved = f.read().strip()
        if saved:
            return check_name(saved)
    except (OSError, AgentError):
        pass
    return "default"


def set_default_agent(name):
    """Make an existing agent the default for new conversations, and remember it."""
    n = check_name(name)
    if n != "default" and n not in [a["name"] for a in list_agents()]:
        raise AgentError(f"no agent named '{n}' to make the default")
    with _LOCK:
        os.makedirs(_DATA, exist_ok=True)
        target = _default_file()
        tmp = f"{target}.{os.getpid()}-{time.monotonic_ns()}.tmp"
        try:
            with open(tmp, "w", encoding="utf8") as f:
                f.write(n + "\n")
            os.replace(tmp, target)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    return n


def ensure_default(seed_system=""):
    """Make sure the default agent exists. When it is created, its identity starts from the
    free-form system text in config.json, so nothing the user already wrote is lost."""
    n = default_agent()
    soul = os.path.join(agent_dir(n), SOUL_DIR)
    if os.path.isdir(soul):
        return n
    os.makedirs(soul, exist_ok=True)
    seeded = dict(DEFAULT_SOUL)
    if seed_system and str(seed_system).strip():
        seeded["identity.md"] = "# Identity\n\n" + str(seed_system).strip() + "\n"
    for fn in SOUL_FILES:
        try:
            with open(os.path.join(soul, fn), "x", encoding="utf8") as f:
                f.write(seeded[fn])
        except FileExistsError:
            pass
    return n
