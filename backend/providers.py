"""Provider adapters and runtime configuration.

Three backends are supported: any OpenAI-compatible endpoint (OpenAI,
OpenRouter, Groq, Together, Ollama, LM Studio, vLLM...), the Claude API and
the Gemini API.  Each adapter streams text and native tool calls back to
the caller through ``emit``.
"""
import copy, json, math, os, re, socket, sys, threading, time
import urllib.error, urllib.request, uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlparse

from backend import config as C
from backend import touchpoint as TP
from backend import workspace as W
from backend.status import SET_STATUS_TOOL

BACKENDS = ("openai", "anthropic", "gemini")
BE_LABEL = {"openai": "OpenAI-compatible", "anthropic": "Claude API", "gemini": "Gemini API"}

_TL = threading.local()


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _env_num(name, default, lo, hi, integer=False):
    try:
        v = float(str(C.E(name, str(default))).strip())
        if not math.isfinite(v):
            raise ValueError
    except (TypeError, ValueError):
        return default
    v = max(lo, min(hi, v))
    return int(v) if integer else v


def _num(v, default=None):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def _as_bool(v, default=False):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off", ""):
            return False
    return default


def _clean_url(v):
    """A usable http(s) base URL with no embedded credentials, or ''."""
    u = str(v or "").strip()[:500]
    if not u:
        return ""
    try:
        p = urlparse(u)
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.netloc or p.username or p.password:
        return ""
    return u.rstrip("/")


def _host_of(url):
    try:
        return (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def envd():
    """Everything defined in .env; config.json only holds runtime choices."""
    backend = str(C.E("BACKEND", "openai") or "openai").strip().lower()
    if backend == "local":
        backend = "openai"
    return {"backend": backend if backend in BACKENDS else "openai",
            "auto": _as_bool(C.E("AUTO_MODE")),
            "system": C.system_prompt(),
            "max_steps": _env_num("MAX_STEPS", 50, 1, 500, integer=True),
            "shell_timeout": _env_num("SHELL_TIMEOUT", 600, 1, 3600, integer=True),
            "research_depth": str(C.E("RESEARCH_DEPTH", "standard") or "standard")[:40],
            "search_provider": str(C.E("SEARCH_PROVIDER", "auto") or "auto")[:40],
            "openai": {"url": _clean_url(C.E("OPENAI_BASE_URL") or C.E("LOCAL_URL"))
                       or "https://api.openai.com/v1",
                       "model": str(C.E("OPENAI_MODEL") or C.E("LOCAL_MODEL") or "").strip()[:200],
                       "key": str(C.E("OPENAI_API_KEY") or C.E("LOCAL_API_KEY") or "").strip()},
            "anthropic": {"url": _clean_url(C.E("ANTHROPIC_BASE_URL"))
                          or "https://api.anthropic.com",
                          "model": str(C.E("ANTHROPIC_MODEL", "claude-sonnet-5-5") or "").strip()[:200],
                          "key": str(C.E("ANTHROPIC_API_KEY") or "").strip()},
            "gemini": {"url": _clean_url(C.E("GEMINI_BASE_URL"))
                       or "https://generativelanguage.googleapis.com",
                       "model": str(C.E("GEMINI_MODEL", "gemini-2.5-flash") or "").strip()[:200],
                       "key": str(C.E("GEMINI_API_KEY") or "").strip()}}


def clean_models(L):
    out = []
    seen_ids, seen_aliases = set(), set()
    for x in (L if isinstance(L, list) else [])[:50]:
        if not isinstance(x, dict):
            continue
        alias = str(x.get("alias") or "").strip()[:40]
        model = str(x.get("model") or "").strip()[:200]
        be = x.get("backend")
        if be == "local":
            be = "openai"
        url = _clean_url(x.get("url"))
        ke = str(x.get("key_env") or "").strip()[:60]
        if not alias or not model or be not in BACKENDS:
            continue
        if alias.lower() in seen_aliases:
            continue
        ctx = _num(x.get("ctx"), 0)
        ctx = max(0, min(int(ctx), 100_000_000))
        if ke and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ke):
            ke = ""
        mid = str(x.get("id") or "").strip()[:12]
        if not mid or mid in seen_ids or not re.fullmatch(r"[A-Za-z0-9_-]+", mid):
            mid = uuid.uuid4().hex[:6]
            while mid in seen_ids:
                mid = uuid.uuid4().hex[:6]
        seen_ids.add(mid)
        seen_aliases.add(alias.lower())
        out.append({"id": mid, "alias": alias,
                    "name": str(x.get("name") or "").strip()[:60],
                    "backend": be, "model": model, "url": url, "key_env": ke,
                    "ctx": ctx, "vision": x.get("vision") is True})
    return out


def _build_extra_settings(c):
    """Extra-instructions block from config.json settings, capped at ~250 tokens.
    Only known scalar settings, truncated: config values are not a prompt channel."""
    if not isinstance(c, dict):
        return ""
    parts = []
    for key, label in (("research_depth", "Research depth"),
                       ("search_provider", "Search provider")):
        v = c.get(key)
        if isinstance(v, str) and v.strip():
            parts.append(f"{label}: {v.strip()[:40]}")
    for key, label in (("max_steps", "Max steps"), ("shell_timeout", "Shell timeout")):
        v = _num(c.get(key))
        if v:
            parts.append(f"{label}: {int(v)}")
    if c.get("use_memory") is not None:
        parts.append(f"Memory enabled: {_as_bool(c['use_memory'], True)}")
    if c.get("web_search") is not None:
        parts.append(f"Web search: {_as_bool(c['web_search'], True)}")
    if not parts:
        return ""
    line = "Custom settings: " + ", ".join(parts) + ". "
    words = line.split()
    if len(words) > 250:
        line = " ".join(words[:250]) + "."
    return line


def _alias_key(m, default_url, default_key):
    """The key to use for a saved model. A custom endpoint never receives the
    backend's default key unless it names its own key_env: sending an OpenAI
    key to an arbitrary saved URL would leak it."""
    if m.get("key_env"):
        return os.environ.get(m["key_env"], "")
    if m.get("url") and _clean_url(m["url"]) != _clean_url(default_url):
        return ""
    return default_key


def cfg(alias=True):
    d = envd()
    c = C.load(C.CFG_P, {})
    if not isinstance(c, dict):
        c = {}
    d["web_search"] = True
    d["use_memory"] = True
    d["use_notebook"] = True
    d["non_workspace_access"] = True
    d["sandbox"] = False
    d["auto_compact"] = True
    if c.get("backend") == "local":
        c = dict(c, backend="openai")
    if isinstance(c.get("local"), dict) and not isinstance(c.get("openai"), dict):
        c = dict(c, openai=c["local"])
    if c.get("backend") in BACKENDS:
        d["backend"] = c["backend"]
    for k in ("auto", "web_search", "use_memory", "use_notebook",
              "non_workspace_access", "sandbox", "auto_compact"):
        if k in c:
            d[k] = _as_bool(c[k], d[k])
    # settings-menu fields: saved in config.json, read back through cfg()
    for k, allowed in (("agent_mode", ("auto", "default", "accept-edits", "plan")),
                       ("tool_permission", ("request-review", "strict", "always-proceed")),
                       ("verbosity", ("high", "medium", "low")),
                       ("output_style", ("default", "explanatory", "concise")),
                       ("personality", ("pragmatic", "friendly", "direct")),
                       ("model_tier", ("small", "medium", "large"))):
        if c.get(k) in allowed:
            d[k] = c[k]
    if isinstance(c.get("system"), str):
        d["system"] = c["system"][:100000]
    for k, lo, hi in (("max_steps", 1, 500), ("shell_timeout", 1, 3600)):
        v = _num(c.get(k))
        if v is not None:
            d[k] = max(lo, min(hi, int(v)))
    for k in ("research_depth", "search_provider"):
        if isinstance(c.get(k), str) and c[k].strip():
            d[k] = c[k].strip()[:40]
    for be in BACKENDS:
        sec = c.get(be)
        if isinstance(sec, dict) and isinstance(sec.get("model"), str) and sec["model"].strip():
            d[be]["model"] = sec["model"].strip()[:200]
    d["models"] = clean_models(c.get("models", []))
    d["alias_id"] = None
    d["ctx"] = _env_num("CONTEXT_WINDOW", 450000, 1000, 100_000_000, integer=True)
    x = next((m for m in d["models"] if m["id"] == c.get("alias")), None) if alias else None
    if x:
        be = x["backend"]
        d["backend"] = be
        d[be]["model"] = x["model"]
        d["alias_id"] = x["id"]
        if x["url"]:
            d[be]["key"] = _alias_key(x, d[be]["url"], d[be]["key"])
            d[be]["url"] = x["url"]
        elif x["key_env"]:
            d[be]["key"] = os.environ.get(x["key_env"], "")
        if x["ctx"]:
            d["ctx"] = x["ctx"]
        d[be]["vision"] = x["vision"]
    extra = _build_extra_settings(c)
    if extra:
        base_sys = d.get("system", "")
        d["system"] = (base_sys + "\n\n" + extra) if base_sys else extra
    return d


def users():
    return [x.strip() for x in C.E("PCCHAT_USERS").split(",") if x.strip()]


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _use(i=None, o=None):
    u = getattr(_TL, "usage", None)
    if u is None:
        u = _TL.usage = {}
    for k, v in (("in", i), ("out", o)):
        n = _num(v)
        if n is not None and n >= 0:
            u[k] = int(n)


_UL = threading.Lock()


def _usage_int(v):
    n = _num(v, 0)
    return max(0, int(n))


def record_usage(be, model, tin, tout, est, secs, tools):
    """Leaderboard bookkeeping: one row per backend+model, plus per-tool and per-day tallies."""
    be = str(be or "unknown")[:40]
    model = str(model or "unknown")[:200]
    tools = [str(t)[:80] for t in (tools or []) if isinstance(t, str)][:200]
    with _UL:
        U = C.load(C.USAGE_P, {})
        if not isinstance(U, dict):
            U = {}
        for k in ("models", "tools", "days"):
            if not isinstance(U.get(k), dict):
                U[k] = {}
        now = C.ms()
        key = be + "::" + model
        m = U["models"].get(key)
        if not isinstance(m, dict):
            m = {"model": model, "backend": be, "replies": 0, "in": 0, "out": 0,
                 "est": 0, "secs": 0.0, "tools": 0, "first": now, "last": 0, "best_out": 0}
            U["models"][key] = m
        m["model"], m["backend"] = model, be
        m["replies"] = _usage_int(m.get("replies")) + 1
        m["in"] = _usage_int(m.get("in")) + _usage_int(tin)
        m["out"] = _usage_int(m.get("out")) + _usage_int(tout)
        m["est"] = _usage_int(m.get("est")) + (1 if est else 0)
        m["secs"] = round(max(0.0, _num(m.get("secs"), 0)) + max(0.0, _num(secs, 0)), 2)
        m["tools"] = _usage_int(m.get("tools")) + len(tools)
        m["first"] = _usage_int(m.get("first")) or now
        m["last"] = now
        m["best_out"] = max(_usage_int(m.get("best_out")), _usage_int(tout))
        for n in tools:
            U["tools"][n] = _usage_int(U["tools"].get(n)) + 1
        day = time.strftime("%Y-%m-%d")
        d = U["days"].get(day)
        if not isinstance(d, dict):
            d = {"replies": 0, "out": 0}
            U["days"][day] = d
        d["replies"] = _usage_int(d.get("replies")) + 1
        d["out"] = _usage_int(d.get("out")) + _usage_int(tout)
        if len(U["days"]) > 400:
            for old in sorted(U["days"])[:-400]:
                U["days"].pop(old, None)
        if not _usage_int(U.get("since")):
            U["since"] = now
        C.save(C.USAGE_P, U)


_TOOLS_CACHE = {"by_tier": {}}
_TOOLS_TTL = 60.0
_TOOLS_LOCK = threading.Lock()


def _hide_desktop(tools):
    """Drop desktop tools this chat holds no touchpoint grant for.

    The cache is shared between chats, so this runs on every call. With no
    chat id set, every desktop tool is hidden (fail closed)."""
    sid = getattr(_TL, "tp_sid", None)
    keep = TP.allowed_tools(sid) if sid else set()
    return [t for t in tools if t.get("name") not in TP.ALL_TOOLS or t.get("name") in keep]


def _tools():
    """Tools offered to the model: the chat's live tools plus set_status.

    Tier-aware: _TL.model_tier (set by the agent loop from the model's ctx)
    selects the small or large list. Cache is keyed by tier, and callers get
    deep copies so one adapter mutating a schema can't poison the cache."""
    tier = getattr(_TL, "model_tier", None)
    tier = tier if tier in ("small", "large") else "small"
    allow = getattr(_TL, "tool_allowlist", None)
    now = time.monotonic()
    if allow is None:
        with _TOOLS_LOCK:
            ent = _TOOLS_CACHE["by_tier"].get(tier)
            if ent is not None and now - ent[0] < _TOOLS_TTL:
                return _hide_desktop(copy.deepcopy(ent[1]))
    from backend import tools as T
    live = []
    seen = set()
    for t in T.live_tools(tier=tier):
        if not isinstance(t, dict):
            continue
        name = t.get("name")
        if not isinstance(name, str) or name.startswith("nb_") or name == "set_status":
            continue
        clean = _sanitize_tool(t)
        if clean is None or clean["name"] in seen:
            continue
        seen.add(clean["name"])
        live.append(_with_call_title(clean))
    if allow is not None:
        live = [t for t in live if t["name"] in allow]
        return _hide_desktop(copy.deepcopy(live))
    val = live + [copy.deepcopy(SET_STATUS_TOOL)]
    with _TOOLS_LOCK:
        _TOOLS_CACHE["by_tier"][tier] = (now, val)
    return _hide_desktop(copy.deepcopy(val))


_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SCHEMA_TYPES = {"string", "number", "integer", "boolean", "array", "object", "null"}


def _clean_schema(node, depth=0):
    """Rewrite a JSON schema into the subset strict providers accept.

    Allowlisted keys only: $ref, format, pattern, minimum and friends are
    dropped (strict tool use rejects several of them, and one odd MCP tool
    must not fail the whole request). Arrays always get "items", nested
    objects get "properties", and "required" names real properties once."""
    if not isinstance(node, dict) or depth > 8:
        return {"type": "string"}
    out = {}
    typ = node.get("type")
    if isinstance(typ, list):
        typ = next((t for t in typ if t in _SCHEMA_TYPES and t != "null"), "string")
    if typ not in _SCHEMA_TYPES:
        typ = "object" if isinstance(node.get("properties"), dict) else "string"
    out["type"] = typ
    desc = node.get("description")
    if isinstance(desc, str) and desc.strip():
        out["description"] = desc[:500]
    if typ == "object":
        props = node.get("properties") if isinstance(node.get("properties"), dict) else {}
        out["properties"] = {str(k)[:64]: _clean_schema(v, depth + 1)
                             for k, v in list(props.items())[:64]}
        req = node.get("required") if isinstance(node.get("required"), list) else []
        req = list(dict.fromkeys(r for r in req if isinstance(r, str) and r in out["properties"]))
        if req:
            out["required"] = req
        if isinstance(node.get("additionalProperties"), bool):
            out["additionalProperties"] = node["additionalProperties"]
    elif typ == "array":
        out["items"] = _clean_schema(node.get("items"), depth + 1) \
            if isinstance(node.get("items"), dict) else {"type": "string"}
    for combo in ("anyOf", "oneOf", "allOf"):
        opts = node.get(combo)
        if isinstance(opts, list) and opts:
            cleaned = [_clean_schema(o, depth + 1) for o in opts[:8] if isinstance(o, dict)]
            if cleaned:
                out[combo] = cleaned
            break
    enum = node.get("enum")
    if isinstance(enum, list) and enum:
        vals = [v for v in enum[:100] if isinstance(v, (str, int, float, bool)) or v is None]
        if vals:
            out["enum"] = vals
    return out


def _sanitize_tool(t):
    """One tool as the provider should see it, or None when its name can't be sent."""
    if not isinstance(t, dict):
        return None
    name = str(t.get("name") or "")
    if not _TOOL_NAME.fullmatch(name):
        print(f"[tools] left out {name[:40]!r}: its name has characters providers reject",
              file=sys.stderr, flush=True)
        return None
    params = t.get("parameters") if isinstance(t.get("parameters"), dict) else {}
    params = _clean_schema(dict(params, type="object"))
    params.setdefault("properties", {})
    out = {k: v for k, v in t.items() if k in ("name", "description", "parameters", "write")}
    out.update(name=name,
               description=str(t.get("description") or name)[:1024],
               parameters=params)
    return out


_CALL_TITLE = {"type": "string", "description": "5 to 13 plain words saying what this call does for the user, e.g. \"Check monitor layout\". Optional."}


def _with_call_title(tool):
    """Every real tool call carries its own title argument: the label the UI shows for that call.

    A tool that already takes its own "title" (rename_chat) keeps it, and "title" is never listed
    twice in "required": providers such as Bedrock reject a schema whose required list repeats a name.
    The title is optional: the harness labels each call itself, so a missing
    title must never reject the call."""
    t = copy.deepcopy(tool)
    params = t.get("parameters") if isinstance(t.get("parameters"), dict) else {}
    params = dict(params, type="object")
    props = dict(params.get("properties") or {})
    if "title" not in props:
        props["title"] = dict(_CALL_TITLE)
    params["properties"] = props
    req = params.get("required") if isinstance(params.get("required"), list) else []
    req = list(dict.fromkeys(r for r in req if isinstance(r, str) and r in props))
    if req:
        params["required"] = req
    else:
        params.pop("required", None)
    t["parameters"] = params
    return t


STREAM_IDLE_SECS = _env_num("STREAM_IDLE_SECS", 300, 5, 3600)
FIRST_EVENT_SECS = _env_num("FIRST_EVENT_SECS", 60, 1, 3600)
CONNECT_TIMEOUT = _env_num("CONNECT_TIMEOUT", 300, 1, 3600)
IMAGE_FIRST_EVENT_SECS = _env_num("IMAGE_FIRST_EVENT_SECS", 120, 1, 3600)
_IMAGE_MARK = re.compile(rb'data:image/|"(?:media_type|mime_type)"\s*:\s*"image/')


def _first_event_secs(data):
    """The first-event grace for this request body: longer when it carries images."""
    return IMAGE_FIRST_EVENT_SECS if _IMAGE_MARK.search(data) else FIRST_EVENT_SECS


CONNECT_RETRIES = 1
MODEL_RETRIES = 1


def _redact_detail(text):
    text = re.sub(r"(?i)\b(authorization|x-api-key|api-key)\s*[:=]\s*[^\s'\"]+",
                  r"\1: [redacted]", str(text or ""))
    text = re.sub(r"\b(?:sk-ant-|sk-proj-|sk-|AIza|gh[pousr]_|xai-|gsk_)[A-Za-z0-9._~+/=-]{6,}",
                  "[redacted]", text)
    text = re.sub(r"([?&](?:key|api_key|token)=)[^&\s'\"]+", r"\1[redacted]", text)
    return text[:500]


def _urlopen_stoppable(req, timeout):
    """urlopen() that gives up as soon as the user presses stop.

    urlopen() blocks until the response headers arrive, which can take up to
    CONNECT_TIMEOUT. It runs in a helper thread here, and this thread checks the
    stop event every 50 ms. On stop, Stopped is raised right away and the
    response is closed whichever side of the race it lands on."""
    ev = getattr(_TL, "stop_event", None)
    if ev is None:
        return urllib.request.urlopen(req, timeout=timeout)
    box = {}
    lock = threading.Lock()
    abandoned = [False]

    def run():
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
        except BaseException as e:
            with lock:
                box["err"] = e
            return
        with lock:
            if abandoned[0]:
                close = r
            else:
                box["r"] = r
                close = None
        if close is not None:
            try:
                close.close()
            except Exception:
                pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    while t.is_alive():
        if ev.is_set():
            with lock:
                abandoned[0] = True
                r = box.pop("r", None)
            if r is not None:
                try:
                    r.close()
                except Exception:
                    pass
            raise Stopped("stopped by user")
        t.join(0.05)
    if "err" in box:
        raise box["err"]
    return box["r"]


def _sleep_stoppable(secs):
    """Back off between retries, but wake at once if the user pressed stop."""
    ev = getattr(_TL, "stop_event", None)
    if ev is None:
        time.sleep(secs)
        return
    if ev.wait(secs):
        raise Stopped("stopped by user")


def _retry_after(e, attempt):
    try:
        v = float(e.headers.get("Retry-After") or "")
        if math.isfinite(v):
            return max(0.5, min(v, 30.0))
    except (TypeError, ValueError, AttributeError):
        pass
    return min(2 ** attempt, 4)


def _connect(url, data, h, timeout=None):
    """Open the request, retrying connection failures and 429/5xx. Returns the response."""
    timeout = timeout or CONNECT_TIMEOUT
    attempt = 0
    while True:
        req = urllib.request.Request(url, data, {"Content-Type": "application/json", **h})
        try:
            return _urlopen_stoppable(req, timeout)
        except urllib.error.HTTPError as e:
            try:
                detail = e.read(4096).decode("utf-8", "replace")
            except Exception:
                detail = ""
            try:
                e.close()
            except Exception:
                pass
            if e.code in (408, 425, 429, 500, 502, 503, 504) and attempt < CONNECT_RETRIES:
                attempt += 1
                _sleep_stoppable(_retry_after(e, attempt))
                continue
            raise RuntimeError(f"HTTP {e.code}: {_redact_detail(detail)}")
        except Stopped:
            raise
        except OSError as e:
            if attempt < CONNECT_RETRIES:
                attempt += 1
                _sleep_stoppable(min(2 ** attempt, 4))
                continue
            raise RuntimeError(f"connection failed: {_redact_detail(getattr(e, 'reason', e))}")


def _sock_of(r):
    try:
        return r.fp.raw._sock
    except Exception:
        return None


def _relax_timeout(r, secs):
    """After the first event, allow the normal mid-stream silence instead of the short first-event limit."""
    sock = _sock_of(r)
    if sock is not None:
        try:
            sock.settimeout(secs)
        except Exception:
            pass


class Stopped(Exception):
    """The model call was stopped by the user pressing stop."""


class Woken(Exception):
    """A message was injected into the running reply (ctrl+enter): stop streaming now and
    let the next step read it. Carries the text produced so far."""

    def __init__(self, text="", calls=None):
        super().__init__("woken by an injected message")
        self.text = text or ""
        self.calls = calls or []


class Interrupted(Exception):
    """The provider's stream broke while the reply was still coming.

    Carries what DID arrive (text, tool calls) so the caller can keep it.
    Before this existed the partial reply was thrown away and the turn ended
    with a bare timeout error, so the user saw an answer on screen and then
    the transcript replaced it with "the model took too long".
    """

    def __init__(self, message, text="", calls=None):
        super().__init__(message)
        self.text = text or ""
        self.calls = list(calls or [])


def _readline_capped(r, cap=8 * 1024 * 1024):
    """One line, however long, up to a hard cap. A provider that never sends
    a newline must not grow memory without bound."""
    chunks = []
    total = 0
    while True:
        chunk = r.readline(cap)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if chunk.endswith(b"\n") or total >= 32 * 1024 * 1024:
            break
        if len(chunk) < cap:
            break
    return b"".join(chunks)


def sse(url, body, h, state=None):
    """Stream server-sent events.

    If the model sends nothing for the first-event grace (FIRST_EVENT_SECS, or IMAGE_FIRST_EVENT_SECS when
    the request carries images), the request is dropped and sent again, silently,
    up to MODEL_RETRIES times. Retries only happen before the first event, so nothing shown is repeated.
    Once a reply has started, a silence longer than STREAM_IDLE_SECS fails the turn.
    Multi-line data: fields are joined per the SSE spec."""
    data = json.dumps(body).encode()
    grace = _first_event_secs(data)
    for attempt in range(MODEL_RETRIES + 1):
        r = _connect(url, data, h)
        started = False
        last = time.monotonic()
        pending = []
        try:
            import select as _select
            _relax_timeout(r, STREAM_IDLE_SECS)
            _sock = _sock_of(r)
            while True:
                ev_stop = getattr(_TL, "stop_event", None)
                if ev_stop is not None and ev_stop.is_set():
                    raise Stopped("stopped by user")
                ev_wake = getattr(_TL, "wake_event", None)
                if ev_wake is not None and ev_wake.is_set():
                    # a message was pushed into this reply: cut the answer here (partial text kept)
                    st = state or {}
                    raise Woken(text=st.get("text", ""), calls=[])
                if _sock is not None:
                    try:
                        _buffered = bool(r.fp is not None and r.fp.peek(1))
                    except Exception:
                        _buffered = False
                    if not _buffered:
                        try:
                            _ready, _, _ = _select.select([_sock], [], [], 0.02)
                        except (OSError, ValueError):
                            _ready = [_sock]
                        if not _ready:
                            idle = time.monotonic() - last
                            limit = STREAM_IDLE_SECS if started else grace
                            if idle >= limit:
                                if started:
                                    st = state or {}
                                    raise Interrupted("the model stopped sending mid-reply",
                                                      text=st.get("text", ""),
                                                      calls=st.get("calls", []))
                                break
                            continue
                try:
                    raw = _readline_capped(r)
                except (TimeoutError, socket.timeout):
                    idle = time.monotonic() - last
                    limit = STREAM_IDLE_SECS if started else grace
                    if idle >= limit:
                        if started:
                            st = state or {}
                            raise Interrupted("the model stopped sending mid-reply",
                                              text=st.get("text", ""),
                                              calls=st.get("calls", []))
                        break
                    continue
                if not raw:
                    if pending:
                        ev = _parse_sse_data(pending)
                        if ev is not None:
                            yield ev
                    return
                last = time.monotonic()
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line == "":
                    if pending:
                        ev = _parse_sse_data(pending)
                        pending = []
                        if ev is not None:
                            started = True
                            yield ev
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    pending.append(line[5:].lstrip(" ") if line[5:6] == " " else line[5:])
                    # Providers that send one data line per event without a
                    # blank separator still work: a complete JSON object or
                    # [DONE] is flushed immediately.
                    joined = "\n".join(pending).strip()
                    if joined == "[DONE]":
                        pending = []
                        continue
                    try:
                        ev = json.loads(joined)
                    except ValueError:
                        continue
                    pending = []
                    if isinstance(ev, dict):
                        started = True
                        yield ev
                # event:/id:/retry: lines carry nothing the adapters need
            continue
        except (Stopped, Woken, Interrupted, GeneratorExit):
            raise
        except Exception as e:
            if started:
                st = state or {}
                raise Interrupted(_redact_detail(str(e) or e.__class__.__name__),
                                  text=st.get("text", ""),
                                  calls=st.get("calls", [])) from e
            raise
        finally:
            try:
                r.close()
            except Exception:
                pass
    raise RuntimeError(f"no response from the model after {grace:g} seconds, {MODEL_RETRIES + 1} tries")


def _parse_sse_data(lines):
    joined = "\n".join(lines).strip()
    if not joined or joined == "[DONE]":
        return None
    try:
        ev = json.loads(joined)
    except ValueError:
        return None
    return ev if isinstance(ev, dict) else None


_IMG_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".gif": "image/gif", ".webp": "image/webp"}


def _img_parts(msgs, be):
    """Collect image attachments into API content parts.

    Processes both user messages and tool messages (for desktop_screenshot etc).
    The mime type comes from the stored extension, never from client metadata."""
    out = []
    for x in msgs or []:
        if not isinstance(x, dict) or x.get("role") not in ("user", "tool"):
            continue
        for a in (x.get("attachments") or [])[:8]:
            if not isinstance(a, dict) or a.get("kind") != "image" or not a.get("id"):
                continue
            ext = str(a.get("ext") or "").lower()
            mime = _IMG_MIME.get(ext)
            if not mime:
                continue
            # the chat id can sit on the message, on the attachment (how att_blocks writes it),
            # or on _TL for messages saved before any of that existed
            sid = x.get("sid") or a.get("sid") or getattr(_TL, "sid", "") or ""
            b64 = W.attachment_b64(sid, a["id"], ext)
            if not b64:
                continue
            if be == "anthropic":
                out.append((a, {"type": "image", "source": {"type": "base64",
                                                             "media_type": mime, "data": b64}}))
            elif be == "gemini":
                out.append((a, {"inline_data": {"mime_type": mime, "data": b64}}))
            else:
                out.append((a, {"type": "image_url",
                                "image_url": {"url": f"data:{mime};base64,{b64}"}}))
    return out


_NOTE_RE = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)')


def _live_note(emit, name, raw, last):
    """Forward set_status text while its arguments are still streaming in.

    Each time the text grows, the partial line goes to the harness as a
    plan_note event, so the user sees the model's plan as it is typed.
    Returns the last note sent."""
    if name != "set_status":
        return last
    m = _NOTE_RE.search(str(raw or "")[:4000])
    if not m:
        return last
    text = m.group(1)
    try:
        text = json.loads('"' + text + '"')
    except ValueError:
        text = text.replace("\\n", " ").replace('\\"', '"')
    text = " ".join(str(text).split())[:160]
    if text and text != last:
        try:
            emit({"t": "plan_note", "text": text})
        except Exception:
            pass
        return text
    return last


def _msg_list(msgs):
    return [x for x in (msgs or []) if isinstance(x, dict)]


def _content_str(x):
    c = x.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(str(p.get("text") or "") for p in c if isinstance(p, dict))
    return "" if c is None else str(c)


def _calls_of(x):
    out = []
    for k in x.get("calls") or []:
        if not isinstance(k, dict) or not k.get("name"):
            continue
        args = k.get("args") if isinstance(k.get("args"), dict) else {}
        out.append({"id": str(k.get("id") or uuid.uuid4().hex[:8]),
                    "name": str(k["name"])[:64], "args": args})
    return out


def _request_settings():
    rs = getattr(_TL, "request_settings", None)
    return rs if isinstance(rs, dict) else {}


def _temp_setting(rs, hi):
    v = _num(rs.get("temperature"))
    return None if v is None else max(0.0, min(hi, v))


def _max_tokens_setting(rs):
    v = _num(rs.get("max_tokens"))
    return max(1, min(int(v), 1000000)) if v and v > 0 else None


def openai_call(b, system, msgs, emit, use_tools=True):
    msgs = _msg_list(msgs)
    m = [{"role": "system", "content": str(system or "")}]
    # Desktop control is latency-sensitive.  The current screenshot is the
    # useful visual state; resending every earlier screenshot makes each next
    # action pay for stale image tokens as well.
    control_loop = bool(getattr(_TL, "control_loop", False))
    latest_image_msg = None
    if control_loop:
        latest_image_msg = next((x for x in reversed(msgs)
                                 if any(isinstance(a, dict) and a.get("kind") == "image"
                                        for a in (x.get("attachments") or []))), None)
    for x in msgs:
        role = x.get("role")
        if role == "tool":
            imgs = ([p for a, p in _img_parts([x], "openai")]
                    if not control_loop or x is latest_image_msg else [])
            content = _content_str(x)
            if imgs:
                m.append({"role": "tool", "tool_call_id": str(x.get("id") or ""),
                          "content": [{"type": "text", "text": content}] + imgs})
            else:
                m.append({"role": "tool", "tool_call_id": str(x.get("id") or ""),
                          "content": content})
        elif role == "assistant" and _calls_of(x):
            m.append({"role": "assistant", "content": _content_str(x) or None,
                      "tool_calls": [{"id": k["id"], "type": "function",
                                      "function": {"name": k["name"],
                                                   "arguments": json.dumps(k["args"])}}
                                     for k in _calls_of(x)]})
        elif role in ("user", "assistant", "system"):
            txt = _content_str(x)
            imgs = ([p for a, p in _img_parts([x], "openai")]
                    if role == "user" and (not control_loop or x is latest_image_msg) else [])
            if imgs:
                m.append({"role": "user",
                          "content": ([{"type": "text", "text": txt}] if txt else []) + imgs})
            elif txt or role == "user":
                m.append({"role": role, "content": txt})
    body = {"model": b["model"], "messages": m, "stream": True}
    if _host_of(b.get("url")) == "api.openai.com":
        body["stream_options"] = {"include_usage": True}
    rs = _request_settings()
    temp = _temp_setting(rs, 2)
    if temp is not None:
        body["temperature"] = temp
    max_tok = _max_tokens_setting(rs)
    tok_key = "max_completion_tokens" if _host_of(b.get("url")) == "api.openai.com" else "max_tokens"
    if max_tok:
        body[tok_key] = max_tok
    if control_loop:
        # Tool decisions should be short.  Cap only this internal loop, never
        # the user's ordinary chat response; an explicit lower user cap wins.
        body[tok_key] = min(int(body.get(tok_key, 512)), 512)
        body["reasoning_effort"] = "min"
    else:
        eff = getattr(_TL, "native_effort", None)
        if eff in ("minimal", "low", "medium", "high", "max"):
            body["reasoning_effort"] = "high" if eff == "max" else eff
    if use_tools:
        tools = [{k: v for k, v in t.items() if k != "write"} for t in _tools()]
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
    txt = ""
    tc = {}
    state = {"text": "", "calls": []}
    for ev in sse(str(b["url"]).rstrip("/") + "/chat/completions", body,
                  {"Authorization": "Bearer " + b["key"]} if b.get("key") else {}, state):
        if isinstance(ev.get("error"), dict) and ev["error"].get("message"):
            raise RuntimeError(_redact_detail(ev["error"]["message"]))
        usage = ev.get("usage")
        if isinstance(usage, dict):
            _use(usage.get("prompt_tokens"), usage.get("completion_tokens"))
        choices = ev.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        d = choices[0].get("delta")
        if not isinstance(d, dict):
            d = choices[0].get("message") if isinstance(choices[0].get("message"), dict) else {}
        rsn = d.get("reasoning_content") or d.get("reasoning")
        if isinstance(rsn, str) and rsn:
            emit({"t": "reasoning", "text": rsn})
        content = d.get("content")
        if isinstance(content, list):
            content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
        if isinstance(content, str) and content:
            txt += content
            emit({"t": "delta", "text": content})
        for q in d.get("tool_calls") or []:
            if not isinstance(q, dict):
                continue
            idx = q.get("index")
            idx = idx if isinstance(idx, int) and 0 <= idx < 64 else len(tc)
            k = tc.setdefault(idx, {"id": "", "name": "", "a": ""})
            f = q.get("function") if isinstance(q.get("function"), dict) else {}
            if isinstance(q.get("id"), str) and q["id"]:
                k["id"] = q["id"][:128]
            if isinstance(f.get("name"), str) and f["name"]:
                # some providers stream the name in pieces, others repeat it whole
                k["name"] = f["name"] if f["name"].startswith(k["name"]) else k["name"] + f["name"]
                k["name"] = k["name"][:64]
            if isinstance(f.get("arguments"), str) and len(k["a"]) < 1024 * 1024:
                k["a"] += f["arguments"]
            k["note"] = _live_note(emit, k["name"], k["a"], k.get("note", ""))
        state["text"] = txt
        state["calls"] = _openai_calls(tc)
    return txt, _openai_calls(tc)


def _openai_calls(tc):
    """Turn the accumulated tool-call deltas into call dicts."""
    calls = []
    seen = set()
    for _, k in sorted(tc.items()):
        if not k.get("name"):
            continue
        try:
            args = json.loads(k["a"] or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments are not an object")
        except ValueError:
            args = {"_invalid_json": str(k["a"])[:2000]}
        cid = k["id"] or uuid.uuid4().hex[:8]
        while cid in seen:
            cid = uuid.uuid4().hex[:8]
        seen.add(cid)
        calls.append({"id": cid, "name": k["name"], "args": args})
    return calls


def _strict_schema(node, depth=0):
    """Copy a JSON schema with additionalProperties: false on every object, as strict tool use requires."""
    if depth > 12:
        return {"type": "string"}
    if isinstance(node, dict):
        out = {k: _strict_schema(v, depth + 1) for k, v in node.items()}
        if out.get("type") == "object":
            out["properties"] = out.get("properties") or {}
            out["additionalProperties"] = False
        return out
    if isinstance(node, list):
        return [_strict_schema(v, depth + 1) for v in node]
    return node


STRICT_TOOLS = _as_bool(C.E("ANTHROPIC_STRICT_TOOLS", "1"), True)


def anthropic_call(b, system, msgs, emit, use_tools=True):
    msgs = _msg_list(msgs)
    m = []

    def push(role, content):
        if m and m[-1]["role"] == role:
            prev = m[-1]["content"]
            if isinstance(prev, str) and isinstance(content, str):
                m[-1]["content"] = (prev + "\n\n" + content) if prev and content else prev or content
                return
            if isinstance(prev, str):
                prev = [{"type": "text", "text": prev}] if prev else []
            if isinstance(content, str):
                content = [{"type": "text", "text": content}] if content else []
            m[-1]["content"] = prev + content
            return
        m.append({"role": role, "content": content})

    for x in msgs:
        role = x.get("role")
        if role == "tool":
            imgs = [p for a, p in _img_parts([x], "anthropic")]
            content = _content_str(x)
            blk = {"type": "tool_result", "tool_use_id": str(x.get("id") or ""),
                   "content": ([{"type": "text", "text": content}] + imgs) if imgs else content}
            push("user", [blk])
        elif role == "assistant" and _calls_of(x):
            blocks = ([{"type": "text", "text": _content_str(x)}] if _content_str(x) else [])
            blocks += [{"type": "tool_use", "id": k["id"], "name": k["name"],
                        "input": k["args"]} for k in _calls_of(x)]
            push("assistant", blocks)
        elif role in ("user", "assistant"):
            txt = _content_str(x)
            imgs = [p for a, p in _img_parts([x], "anthropic")] if role == "user" else []
            if imgs:
                push("user", imgs + ([{"type": "text", "text": txt}] if txt else []))
            elif txt:
                push(role, txt)
    if not m:
        m = [{"role": "user", "content": " "}]
    if m[0]["role"] == "assistant":
        m.insert(0, {"role": "user", "content": " "})
    rs = _request_settings()
    budget = _max_tokens_setting(rs) or _env_num("MAX_TOKENS", 8192, 1, 128000, integer=True)
    body = {"model": b["model"], "max_tokens": budget, "stream": True, "messages": m}
    if str(system or "").strip():
        body["system"] = [{"type": "text", "text": str(system),
                           "cache_control": {"type": "ephemeral"}}]
    eff = getattr(_TL, "native_effort", None)
    temp = _temp_setting(rs, 1)
    if temp is not None and not eff:
        body["temperature"] = temp
    if eff in ("low", "medium", "high", "max") and "claude" in str(b.get("model", "")).lower():
        think_budget = {"low": 1024, "medium": 5000, "high": 10000, "max": 20000}[eff]
        body["thinking"] = {"type": "enabled", "budget_tokens": think_budget}
        body["max_tokens"] = max(body["max_tokens"], think_budget + 2048)
    if use_tools:
        tools = [{"name": t["name"], "description": t["description"],
                  "input_schema": _strict_schema(t["parameters"]),
                  **({"strict": True} if STRICT_TOOLS else {})} for t in _tools()]
        if tools:
            tools[-1] = {**tools[-1], "cache_control": {"type": "ephemeral"}}
            body["tools"] = tools
    txt = ""
    bl = {}
    state = {"text": "", "calls": []}
    for ev in sse(str(b["url"]).rstrip("/") + "/v1/messages", body,
                  {"x-api-key": b.get("key") or os.environ.get("ANTHROPIC_API_KEY", ""),
                   "anthropic-version": "2023-06-01"}, state):
        t = ev.get("type")
        if t == "message_start":
            u = (ev.get("message") or {}).get("usage") if isinstance(ev.get("message"), dict) else {}
            u = u if isinstance(u, dict) else {}
            _use(_usage_int(u.get("input_tokens")) + _usage_int(u.get("cache_read_input_tokens"))
                 + _usage_int(u.get("cache_creation_input_tokens")), u.get("output_tokens"))
        elif t == "message_delta":
            u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
            _use(None, u.get("output_tokens"))
        elif t == "content_block_start":
            idx, block = ev.get("index"), ev.get("content_block")
            if isinstance(idx, int) and isinstance(block, dict):
                bl[idx] = dict(block, a="")
                if block.get("type") in ("thinking", "redacted_thinking"):
                    emit({"t": "reasoning", "text": ""})
        elif t == "content_block_delta":
            d = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
            if d.get("type") == "text_delta" and isinstance(d.get("text"), str):
                txt += d["text"]
                emit({"t": "delta", "text": d["text"]})
            elif d.get("type") == "thinking_delta":
                emit({"t": "reasoning", "text": d.get("thinking") or ""})
            elif d.get("type") == "input_json_delta":
                blk = bl.get(ev.get("index"))
                if blk is not None and isinstance(d.get("partial_json"), str) \
                        and len(blk["a"]) < 1024 * 1024:
                    blk["a"] += d["partial_json"]
                    blk["note"] = _live_note(emit, blk.get("name"), blk["a"],
                                             blk.get("note", ""))
        elif t == "error":
            err = ev.get("error") if isinstance(ev.get("error"), dict) else {}
            raise RuntimeError(_redact_detail(err.get("message") or "anthropic error"))
        state["text"] = txt
        state["calls"] = _anthropic_calls(bl)
    return txt, _anthropic_calls(bl)


def _anthropic_calls(bl):
    """Turn the accumulated tool_use blocks into call dicts."""
    calls = []
    seen = set()
    for _, x in sorted(bl.items()):
        if x.get("type") != "tool_use" or not x.get("name"):
            continue
        raw = x.get("a") or ""
        if raw.strip():
            try:
                args = json.loads(raw)
                if not isinstance(args, dict):
                    raise ValueError("arguments are not an object")
            except ValueError:
                args = {"_invalid_json": str(raw)[:2000]}
        elif isinstance(x.get("input"), dict):
            args = x["input"]
        else:
            args = {}
        cid = str(x.get("id") or uuid.uuid4().hex[:8])
        while cid in seen:
            cid = uuid.uuid4().hex[:8]
        seen.add(cid)
        calls.append({"id": cid, "name": str(x["name"])[:64], "args": args})
    return calls


def _gem_schema(sch, depth=0):
    """Gemini wants upper-case types and a restricted schema."""
    if not isinstance(sch, dict) or depth > 8:
        return {"type": "STRING"}
    typ = str(sch.get("type") or "string").upper()
    if typ not in ("STRING", "NUMBER", "INTEGER", "BOOLEAN", "ARRAY", "OBJECT"):
        typ = "STRING"
    out = {"type": typ}
    if isinstance(sch.get("description"), str):
        out["description"] = sch["description"][:500]
    if typ == "OBJECT":
        props = sch.get("properties") if isinstance(sch.get("properties"), dict) else {}
        out["properties"] = {str(k)[:64]: _gem_schema(v, depth + 1)
                             for k, v in list(props.items())[:64]}
        req = sch.get("required") if isinstance(sch.get("required"), list) else []
        req = [r for r in req if isinstance(r, str) and r in out["properties"]]
        if req:
            out["required"] = list(dict.fromkeys(req))
    if typ == "ARRAY":
        out["items"] = _gem_schema(sch.get("items"), depth + 1)
    if isinstance(sch.get("enum"), list) and sch["enum"]:
        out["enum"] = [str(x)[:100] for x in sch["enum"][:100]]
    return out


def gemini_call(b, system, msgs, emit, use_tools=True):
    msgs = _msg_list(msgs)
    base = str(b["url"]).rstrip("/")
    key = b.get("key") or os.environ.get("GEMINI_API_KEY", "")
    model = str(b["model"]).removeprefix("models/")
    contents = []
    for x in msgs:
        role = x.get("role")
        if role == "tool":
            nm = str(x.get("name") or "tool")[:64]
            tparts = [{"functionResponse": {"name": nm,
                                            "response": {"result": _content_str(x)}}}]
            tparts += [p for a, p in _img_parts([x], "gemini")]
            contents.append({"role": "user", "parts": tparts})
        elif role == "assistant":
            parts = []
            if _content_str(x):
                parts.append({"text": _content_str(x)})
            for k in _calls_of(x):
                parts.append({"functionCall": {"name": k["name"], "args": k["args"]}})
            if parts:
                contents.append({"role": "model", "parts": parts})
        elif role == "user":
            parts = [p for a, p in _img_parts([x], "gemini")]
            if _content_str(x):
                parts.append({"text": _content_str(x)})
            contents.append({"role": "user", "parts": parts or [{"text": " "}]})
    if not contents:
        contents = [{"role": "user", "parts": [{"text": " "}]}]
    body = {"contents": contents}
    if str(system or "").strip():
        body["systemInstruction"] = {"parts": [{"text": str(system)}]}
    rs = _request_settings()
    gen = {}
    temp = _temp_setting(rs, 2)
    if temp is not None:
        gen["temperature"] = temp
    max_tok = _max_tokens_setting(rs)
    if max_tok:
        gen["maxOutputTokens"] = max_tok
    eff = getattr(_TL, "native_effort", None)
    if rs.get("fast") and ("gemini-2.5" in model or "gemini-3" in model):
        gen["thinkingConfig"] = {"includeThoughts": False, "thinkingBudget": 0} \
            if "gemini-2.5" in model else {"includeThoughts": False, "thinkingLevel": "MINIMAL"}
    elif "gemini-2.5" in model or "gemini-3" in model:
        tc = {"includeThoughts": True}
        if eff in ("low", "medium", "high", "max"):
            if "gemini-2.5" in model:
                tc["thinkingBudget"] = {"low": 1024, "medium": 8192,
                                        "high": 24576, "max": 24576}[eff]
            else:
                tc["thinkingLevel"] = "HIGH" if eff == "max" else eff.upper()
        gen["thinkingConfig"] = tc
    if gen:
        body["generationConfig"] = gen
    if use_tools:
        decls = [{"name": t["name"], "description": t["description"],
                  "parameters": _gem_schema(t["parameters"])} for t in _tools()]
        if decls:
            body["tools"] = [{"functionDeclarations": decls}]
    # the key travels in a header only, never in the URL (URLs end up in logs)
    url = f"{base}/v1beta/models/{quote(model, safe='')}:streamGenerateContent?alt=sse"
    txt = ""
    calls = []
    state = {"text": "", "calls": []}
    for ev in sse(url, body, {"x-goog-api-key": key} if key else {}, state):
        if isinstance(ev.get("error"), dict) and ev["error"].get("message"):
            raise RuntimeError(_redact_detail(ev["error"]["message"]))
        feedback = ev.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            raise RuntimeError(f"gemini blocked the prompt: {feedback['blockReason']}")
        um = ev.get("usageMetadata")
        if isinstance(um, dict):
            _use(um.get("promptTokenCount"),
                 _usage_int(um.get("candidatesTokenCount")) + _usage_int(um.get("thoughtsTokenCount")))
        for cand in ev.get("candidates") or []:
            if not isinstance(cand, dict):
                continue
            content = cand.get("content") if isinstance(cand.get("content"), dict) else {}
            for part in content.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("thought"):
                    if isinstance(part.get("text"), str) and part["text"]:
                        emit({"t": "reasoning", "text": part["text"]})
                    continue
                if isinstance(part.get("text"), str) and part["text"]:
                    txt += part["text"]
                    emit({"t": "delta", "text": part["text"]})
                fc = part.get("functionCall")
                if isinstance(fc, dict) and fc.get("name"):
                    args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                    calls.append({"id": uuid.uuid4().hex[:8],
                                  "name": str(fc["name"])[:64], "args": args})
                    _live_note(emit, fc["name"], json.dumps(args), "")
            reason = cand.get("finishReason")
            if reason in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT") and not txt and not calls:
                raise RuntimeError(f"gemini stopped: {reason}")
        state["text"] = txt
        state["calls"] = list(calls)
    return txt, calls


ADAPTERS = {"openai": openai_call, "anthropic": anthropic_call, "gemini": gemini_call}


PLAN_PROMPT = ("Before each reply, inside <think>...</think> tags, write at most 2 short sentences: "
               "what is already done, and what remains. Then, in THAT SAME reply, emit ALL the independent "
               "tool calls that fulfil what remains - every file to read, every search to run, every check - "
               "in one batch, not one call and then another reply. Only a call that depends on an earlier "
               "call's result waits for the next reply. After tool results, do not write a final answer until "
               "the plan says nothing remains - if something remains, the reply must contain those calls.")

THINK_PROMPT = {
    "low": "Before answering, think briefly. Put your reasoning inside <think>...</think> tags, then give the answer after the closing tag.",
    "medium": "Before answering, reason through the problem step by step inside <think>...</think> tags, then give the answer after the closing tag.",
    "high": "Before answering, reason carefully inside <think>...</think> tags: check your work and consider alternatives and edge cases. Then give the answer after the closing tag.",
    "max": "Before answering, reason exhaustively inside <think>...</think> tags: consider several approaches, verify each step and critique your own draft. Then give the answer after the closing tag.",
}


class _ThinkSplit:
    """Splits streamed text into answer deltas and <think> reasoning, holding back any partial tag."""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self, emit):
        self.emit, self.buf, self.inside = emit, "", False

    def _out(self, s):
        if s:
            self.emit({"t": "reasoning", "text": s} if self.inside else {"t": "delta", "text": s})

    def feed(self, s):
        self.buf += s
        while True:
            tag = self.CLOSE if self.inside else self.OPEN
            i = self.buf.find(tag)
            if i >= 0:
                self._out(self.buf[:i])
                self.buf = self.buf[i + len(tag):]
                self.inside = not self.inside
                continue
            keep = 0
            for k in range(min(len(tag) - 1, len(self.buf)), 0, -1):
                if tag.startswith(self.buf[-k:]):
                    keep = k
                    break
            self._out(self.buf[:len(self.buf) - keep])
            self.buf = self.buf[len(self.buf) - keep:]
            return

    def flush(self):
        self._out(self.buf)
        self.buf = ""


def call(be, b, system, msgs, emit, use_tools=True):
    if be not in BACKENDS:
        be = "openai"
    b = dict(b) if isinstance(b, dict) else {}
    if not str(b.get("model") or "").strip():
        raise RuntimeError(f"no model configured for the {BE_LABEL[be]} backend; "
                           "pick one in Settings")
    if not _clean_url(b.get("url")):
        raise RuntimeError(f"no valid endpoint URL configured for the {BE_LABEL[be]} backend")
    b["url"] = _clean_url(b["url"])
    b["model"] = str(b["model"]).strip()
    _TL.usage = {}
    rs = _request_settings()
    level = rs.get("reasoning_effort")
    if level not in THINK_PROMPT:
        level = None
    mname = b["model"].lower()
    reasons = model_capabilities(b["model"], be, b)["reasoning_effort"]
    hidden = be == "openai" and reasons and _host_of(b["url"]) == "api.openai.com"
    if hidden:
        level = level or "low"
    native = level in THINK_PROMPT and not hidden and (reasons
                                                       or (be == "anthropic" and "claude" in mname)
                                                       or (be == "gemini" and "gemini" in mname))
    _TL.native_effort = level if native else None
    if hidden:
        _TL.native_effort = "minimal" if "gpt-5" in mname else "low"
    fast = bool(rs.get("fast"))
    system = str(system or "")
    if level in THINK_PROMPT and not native:
        system = system + "\n\n" + THINK_PROMPT[level]
    elif not native and not fast:
        # fast mode skips the planning preamble: it is extra text the model has to write first
        system = system + "\n\n" + PLAN_PROMPT
    # bolt means no visible reasoning. every reasoning event (reasoning_content, Claude thinking
    # blocks, and <think> text split out below) is dropped before it reaches the client;
    # the answer text still streams as before
    bolt = str(rs.get("bolt") or "off")
    quiet = bolt != "off"

    def out(o):
        if quiet and isinstance(o, dict) and o.get("t") == "reasoning":
            return
        emit(o)

    split = _ThinkSplit(out)

    def emit2(o):
        if isinstance(o, dict) and o.get("t") == "delta":
            split.feed(str(o.get("text") or ""))
        else:
            out(o)

    try:
        txt, calls = ADAPTERS[be](b, system, msgs, emit2, use_tools)
    except BaseException:
        try:
            split.flush()
        except Exception:
            pass
        raise
    finally:
        _TL.native_effort = None
    split.flush()
    txt = txt or ""
    # strip a leading think block only: a literal <think> later in the answer
    # (code, quotes) is content, not reasoning
    txt = re.sub(r"^\s*<think>.*?</think>\s*", "", txt, flags=re.S)
    txt = re.sub(r"^\s*<think>.*$", "", txt, flags=re.S)
    return txt, calls


def model_capabilities(model, backend, model_cfg=None):
    m = str(model or "").lower()
    reasoning = any(x in m for x in ("o1", "o3", "o4", "gpt-5", "claude-3-7", "claude-sonnet-4",
                                     "claude-opus-4", "gemini-2.5", "gemini-3",
                                     "deepseek-r1", "qwen3"))
    if isinstance(model_cfg, dict) and "vision" in model_cfg:
        vision = model_cfg["vision"] is True
    else:
        vision = any(x in m for x in ("vision", "4o", "gpt-4.1", "gpt-5", "claude-3",
                                       "claude-sonnet-4", "claude-opus-4", "gemini",
                                       "llava", "pixtral", "qwen2-vl", "qwen2.5-vl"))
    tools = not any(x in m for x in ("embedding", "whisper", "tts", "moderation"))
    temp = not any(x in m for x in ("o1", "o3", "o4", "gpt-5"))
    return {"reasoning_effort": reasoning, "temperature": temp, "vision": vision,
            "tools": tools, "audio": False,
            "source": "model-name heuristic + config; verify against provider documentation"}


def _fetch_json(u, h):
    req = urllib.request.Request(u, headers=h)
    with urllib.request.urlopen(req, timeout=8) as r:
        raw = r.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("model list too large")
    return json.loads(raw.decode("utf-8", "replace"))


def models(c, be):
    """Model ids the endpoint offers, or [] when it can't be asked."""
    try:
        sec = c.get(be) if isinstance(c, dict) else None
        if not isinstance(sec, dict) or not _clean_url(sec.get("url")):
            return []
        base = _clean_url(sec["url"])
        if be == "openai":
            h = {"Authorization": "Bearer " + sec["key"]} if sec.get("key") else {}
            d = _fetch_json(base + "/models", h)
            rows = d.get("data") if isinstance(d, dict) else None
            return sorted({str(m["id"])[:200] for m in rows or []
                           if isinstance(m, dict) and m.get("id")})
        if be == "gemini":
            k = sec.get("key") or os.environ.get("GEMINI_API_KEY", "")
            if not k:
                return []
            d = _fetch_json(base + "/v1beta/models?pageSize=200", {"x-goog-api-key": k})
            out = []
            for m in (d.get("models") if isinstance(d, dict) else None) or []:
                if not isinstance(m, dict) or not m.get("name"):
                    continue
                methods = m.get("supportedGenerationMethods")
                if isinstance(methods, list) and methods and "generateContent" not in methods:
                    continue
                out.append(str(m["name"]).removeprefix("models/")[:200])
            return sorted(set(out))
        k = sec.get("key") or os.environ.get("ANTHROPIC_API_KEY", "")
        if not k:
            return []
        h = {"x-api-key": k, "anthropic-version": "2023-06-01"}
        out, after = [], ""
        for _ in range(5):
            u = base + "/v1/models?limit=100" + (f"&after_id={quote(after)}" if after else "")
            d = _fetch_json(u, h)
            rows = d.get("data") if isinstance(d, dict) else None
            out += [str(m["id"])[:200] for m in rows or []
                    if isinstance(m, dict) and m.get("id")]
            if not (isinstance(d, dict) and d.get("has_more") and d.get("last_id")):
                break
            after = str(d["last_id"])
        return sorted(set(out))
    except Exception:
        return []


def all_models(c):
    if not isinstance(c, dict):
        c = cfg(False)
    with ThreadPoolExecutor(3) as ex:
        r = list(ex.map(lambda be: models(c, be), BACKENDS))
    out = []
    for be, ids in zip(BACKENDS, r):
        sec = c.get(be) if isinstance(c.get(be), dict) else {}
        cur = str(sec.get("model") or "")
        env_key = {"anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}.get(be, "")
        has = be == c.get("backend") or bool(sec.get("key")) or bool(env_key and os.environ.get(env_key))
        if cur and cur not in ids and (ids or has):
            ids = [cur] + ids
        if ids:
            out.append({"backend": be, "label": BE_LABEL[be], "models": ids})
    backend = c.get("backend") if c.get("backend") in BACKENDS else "openai"
    current = str((c.get(backend) or {}).get("model") or "")
    return {"groups": out, "backend": backend, "current": current}


def _saved_model_ctx(c, mdl, be=None):
    for m in c.get("models", []) if isinstance(c, dict) else []:
        if isinstance(m, dict) and m.get("model") == mdl and (be is None or m.get("backend") == be):
            return int(_num(m.get("ctx"), 0))
    return 0


def resolve_spec(spec, c):
    """Resolve a model spec: 'alias:<id>', a saved id/alias, 'backend::model',
    'backend/model', or a configured model name."""
    s = str(spec or "").strip()
    if not s:
        raise ValueError("empty model spec")
    if not isinstance(c, dict):
        c = cfg(False)
    saved = [m for m in c.get("models", []) if isinstance(m, dict)]
    if s.startswith("alias:"):
        wanted = s[6:]
        m = next((x for x in saved if x.get("id") == wanted or x.get("alias") == wanted), None)
        if not m:
            raise ValueError("unknown model alias: " + wanted)
        return _resolve_saved(m, c)
    m = next((x for x in saved if x.get("id") == s or x.get("alias") == s), None)
    if m:
        return _resolve_saved(m, c)
    for sep in ("::", "/"):
        if sep in s:
            be, mdl = s.split(sep, 1)
            if be in BACKENDS and mdl.strip():
                mdl = mdl.strip()
                sec = c.get(be) if isinstance(c.get(be), dict) else {}
                return {"backend": be, "model": mdl, "url": sec.get("url", ""),
                        "key": sec.get("key", ""), "ctx": _saved_model_ctx(c, mdl, be)}
            if sep == "::":
                break
    for be in BACKENDS:
        sec = c.get(be) if isinstance(c.get(be), dict) else {}
        if sec.get("model") == s:
            return {"backend": be, "model": s, "url": sec.get("url", ""),
                    "key": sec.get("key", ""), "ctx": _saved_model_ctx(c, s, be)}
    raise ValueError("unknown model: " + s)


def _resolve_saved(m, c):
    be = m["backend"]
    sec = c.get(be) if isinstance(c.get(be), dict) else {}
    out = {"backend": be, "model": m["model"],
           "url": m.get("url") or sec.get("url", ""),
           "key": _alias_key(m, sec.get("url", ""), sec.get("key", "")),
           "ctx": int(_num(m.get("ctx"), 0))}
    if m.get("vision"):
        out["vision"] = True
    return out


def vision_route(c):
    """Return the first explicitly vision-capable configured model with a usable key."""
    if not isinstance(c, dict):
        return None
    for m in c.get("models", []):
        if not isinstance(m, dict) or not m.get("vision"):
            continue
        be = m.get("backend")
        if be not in BACKENDS:
            continue
        sec = c.get(be) if isinstance(c.get(be), dict) else {}
        if m.get("key_env"):
            key = os.environ.get(m["key_env"], "")
            if not key:
                continue
        else:
            key = _alias_key(m, sec.get("url", ""), sec.get("key", ""))
            if m.get("url") and _clean_url(m["url"]) != _clean_url(sec.get("url")) and not key:
                continue
        return be, {"model": m["model"], "url": m.get("url") or sec.get("url", ""),
                    "key": key, "ctx": int(_num(m.get("ctx"), 0)), "vision": True}
    return None
