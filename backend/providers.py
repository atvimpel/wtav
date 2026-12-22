import sys
"""Provider adapters and runtime configuration.

Three backends are supported: any OpenAI-compatible endpoint (OpenAI,
OpenRouter, Groq, Together, Ollama, LM Studio, vLLM…), the Claude API and
the Gemini API.  Each adapter streams text and native tool calls back to
the caller through ``emit``.
"""
import json
import socket, os, re, threading, time, urllib.request, urllib.error, uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from backend import config as C
from backend import workspace as W
from backend.status import SET_STATUS_TOOL

BACKENDS = ("openai", "anthropic", "gemini")
BE_LABEL = {"openai": "OpenAI-compatible", "anthropic": "Claude API", "gemini": "Gemini API"}

_TL = threading.local()


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def envd():
    """Everything defined in .env; config.json only holds runtime choices."""
    return {"backend": {"local": "openai"}.get(C.E("BACKEND", "openai"), C.E("BACKEND", "openai")),
            "auto": C.E("AUTO_MODE").lower() in ("1", "true", "yes", "on"),
            "system": C.system_prompt(),
            "max_steps": int(C.E("MAX_STEPS", "50")),
            "shell_timeout": int(C.E("SHELL_TIMEOUT", "600")),
            "research_depth": C.E("RESEARCH_DEPTH", "standard"),
            "search_provider": C.E("SEARCH_PROVIDER", "auto"),
            "openai": {"url": C.E("OPENAI_BASE_URL") or C.E("LOCAL_URL") or "https://api.openai.com/v1",
                       "model": C.E("OPENAI_MODEL") or C.E("LOCAL_MODEL"),
                       "key": C.E("OPENAI_API_KEY") or C.E("LOCAL_API_KEY")},
            "anthropic": {"url": C.E("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
                          "model": C.E("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
                          "key": C.E("ANTHROPIC_API_KEY")},
            "gemini": {"url": C.E("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com"),
                       "model": C.E("GEMINI_MODEL", "gemini-2.5-flash"),
                       "key": C.E("GEMINI_API_KEY")}}


def clean_models(L):
    out = []
    for x in (L if isinstance(L, list) else [])[:50]:
        if not isinstance(x, dict):
            continue
        alias, model, be = str(x.get("alias", "")).strip()[:40], str(x.get("model", "")).strip()[:120], x.get("backend")
        url, ke = str(x.get("url") or "").strip()[:200], str(x.get("key_env") or "").strip()[:60]
        if not alias or not model or be not in BACKENDS:
            continue
        try:
            ctx = max(0, min(int(x.get("ctx") or 0), 100_000_000))
        except (TypeError, ValueError):
            ctx = 0
        if url and not url.startswith(("http://", "https://")):
            url = ""
        if ke and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", ke):
            ke = ""
        name = str(x.get("name") or "").strip()[:60]
        out.append({"id": str(x.get("id") or uuid.uuid4().hex[:6])[:12], "alias": alias, "name": name,
                    "backend": be, "model": model, "url": url, "key_env": ke, "ctx": ctx})
    return out


def _build_extra_settings(c):
    """Extra-instructions block from config.json settings, capped at ~250 tokens."""
    if not isinstance(c, dict):
        return ""
    parts = []
    if c.get("research_depth"):
        parts.append(f"Research depth: {c['research_depth']}")
    if c.get("search_provider"):
        parts.append(f"Search provider: {c['search_provider']}")
    if c.get("max_steps"):
        parts.append(f"Max steps: {c['max_steps']}")
    if c.get("shell_timeout"):
        parts.append(f"Shell timeout: {c['shell_timeout']}")
    if c.get("use_memory") is not None:
        parts.append(f"Memory enabled: {c['use_memory']}")
    if c.get("web_search") is not None:
        parts.append(f"Web search: {c['web_search']}")
    if not parts:
        return ""
    line = "Custom settings: " + ", ".join(parts) + ". "
    words = line.split()
    if len(words) > 250:
        line = " ".join(words[:250]) + "."
    return line


def cfg(alias=True):
    d = envd()
    c = C.load(C.CFG_P, {})
    d.setdefault("web_search", True)
    d.setdefault("use_memory", True)
    if c.get("backend") == "local":
        c["backend"] = "openai"
    if "local" in c:
        c.setdefault("openai", c.pop("local"))
    for k in ("backend", "auto", "system", "max_steps", "shell_timeout",
              "research_depth", "search_provider", "web_search", "use_memory"):
        if k in c:
            d[k] = c[k]
    if d.get("backend") not in BACKENDS:
        d["backend"] = "openai"
    for be in BACKENDS:
        if c.get(be, {}).get("model"):
            d[be]["model"] = c[be]["model"]
    d["models"] = clean_models(c.get("models", []))
    d["alias_id"] = None
    try:
        d["ctx"] = int(C.E("CONTEXT_WINDOW") or 450000)
    except ValueError:
        d["ctx"] = 450000
    x = next((m for m in d["models"] if m["id"] == c.get("alias")), None) if alias else None
    if x:
        be = x["backend"]
        d["backend"] = be
        d[be]["model"] = x["model"]
        d["alias_id"] = x["id"]
        if x["url"]:
            d[be]["url"] = x["url"]
        if x["ctx"]:
            d["ctx"] = x["ctx"]
        if x["key_env"] and os.environ.get(x["key_env"]):
            d[be]["key"] = os.environ[x["key_env"]]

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
    if i is not None:
        u["in"] = int(i)
    if o is not None:
        u["out"] = int(o)


_UL = threading.Lock()


def record_usage(be, model, tin, tout, est, secs, tools):
    """Leaderboard bookkeeping: one row per backend+model, plus per-tool and per-day tallies."""
    with _UL:
        U = C.load(C.USAGE_P, {})
        now = C.ms()
        m = U.setdefault("models", {}).setdefault(be + "::" + model,
             {"model": model, "backend": be, "replies": 0, "in": 0, "out": 0, "est": 0,
              "secs": 0.0, "tools": 0, "first": now, "last": 0, "best_out": 0})
        m["replies"] += 1
        m["in"] += int(tin or 0)
        m["out"] += int(tout or 0)
        m["est"] += 1 if est else 0
        m["secs"] = round(m["secs"] + max(0.0, secs), 2)
        m["tools"] += len(tools)
        m["last"] = now
        m["best_out"] = max(m["best_out"], int(tout or 0))
        T = U.setdefault("tools", {})
        for n in tools:
            T[n] = T.get(n, 0) + 1
        d = U.setdefault("days", {}).setdefault(time.strftime("%Y-%m-%d"), {"replies": 0, "out": 0})
        d["replies"] += 1
        d["out"] += int(tout or 0)
        U.setdefault("since", now)
        C.save(C.USAGE_P, U)


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
_TOOLS_CACHE = {"ts": 0, "val": None}
_TOOLS_TTL = 60.0

def _tools():
    """Tools offered to the model: the chat's live tools plus set_status.

    Tier-aware: _TL.model_tier (set by the agent loop from the model's ctx)
    selects the small (21 tools) or large (44 tools) list. Cache is keyed
    by tier, so a small-ctx list is never served to a large-ctx model.
    """
    now = time.monotonic()
    tier = getattr(_TL, "model_tier", None) or "small"
    cache = _TOOLS_CACHE.setdefault("by_tier", {})
    ent = cache.get(tier)
    if ent is not None and now - ent[0] < _TOOLS_TTL:
        return [dict(t) for t in ent[1]]
    from backend import tools as T
    live = [_sanitize_tool(t) for t in T.live_tools(tier=tier) if not t["name"].startswith("nb_")]
    val = [_with_call_title(t) for t in live if t is not None] + [SET_STATUS_TOOL]
    cache[tier] = (now, val)
    _TOOLS_CACHE["ts"] = now
    _TOOLS_CACHE["val"] = val
    return [dict(t) for t in val]


_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _clean_schema(node, depth=0):
    """Rewrite a JSON schema into the subset strict providers accept.

    Arrays always get an "items" schema, nested objects get "properties", and every
    "required" entry is unique and names a real property. MCP servers send their own
    schemas, so this is what stops one odd tool from failing the whole request.
    """
    if not isinstance(node, dict):
        return {"type": "string"}
    if depth > 8:
        return {"type": "string"}
    out = dict(node)
    if out.get("type") == "array" and not isinstance(out.get("items"), dict):
        out["items"] = {"type": "string"}
    elif isinstance(out.get("items"), dict):
        out["items"] = _clean_schema(out["items"], depth + 1)
    if isinstance(out.get("properties"), dict):
        out["properties"] = {k: _clean_schema(v, depth + 1) for k, v in out["properties"].items()}
    if "required" in out:
        props = out.get("properties") or {}
        req = [r for r in (out["required"] if isinstance(out["required"], list) else [])
               if isinstance(r, str) and r in props]
        req = list(dict.fromkeys(req))
        if req:
            out["required"] = req
        else:
            out.pop("required", None)
    return out


def _sanitize_tool(t):
    """One tool as the provider should see it, or None when its name can't be sent."""
    name = str(t.get("name", ""))
    if not _TOOL_NAME.fullmatch(name):
        print(f"[tools] left out {name[:40]!r}: its name has characters providers reject", file=sys.stderr, flush=True)
        return None
    params = t.get("parameters") if isinstance(t.get("parameters"), dict) else {}
    params = _clean_schema(dict(params, type="object"))
    params.setdefault("properties", {})
    return {**t, "name": name, "description": str(t.get("description") or name)[:1024], "parameters": params}


_CALL_TITLE = {"type": "string", "description": "5 to 13 plain words saying what this call does for the user, e.g. \"Check monitor layout\". Optional."}


def _with_call_title(tool):
    """Every real tool call carries its own title argument: the label the UI shows for that call.

    A tool that already takes its own "title" (rename_chat) keeps it, and "title" is never listed
    twice in "required": providers such as Bedrock reject a schema whose required list repeats a name.
    """
    t = dict(tool)
    params = dict(t.get("parameters") or {"type": "object", "properties": {}})
    props = dict(params.get("properties") or {})
    required = list(params.get("required") or [])
    if "title" not in props:
        # optional: the harness labels each call itself (server.fallback_title), so a missing
        # title must never reject the call
        props["title"] = _CALL_TITLE
    params["properties"] = props
    params["required"] = list(dict.fromkeys(required))
    t["parameters"] = params
    return t


STREAM_IDLE_SECS = int(C.E("STREAM_IDLE_SECS", "300"))
FIRST_EVENT_SECS = float(C.E("FIRST_EVENT_SECS", "60"))
CONNECT_TIMEOUT = float(C.E("CONNECT_TIMEOUT", "300"))
IMAGE_FIRST_EVENT_SECS = float(C.E("IMAGE_FIRST_EVENT_SECS", "120"))
_IMAGE_MARK = re.compile(rb'data:image/|"(?:media_type|mime_type)"\s*:\s*"image/')


def _first_event_secs(data):
    """The first-event grace for this request body: longer when it carries images."""
    return IMAGE_FIRST_EVENT_SECS if _IMAGE_MARK.search(data) else FIRST_EVENT_SECS
CONNECT_RETRIES = 1
MODEL_RETRIES = 1


def _urlopen_stoppable(req, timeout):
    """urlopen() that gives up as soon as the user presses stop.

    urlopen() blocks until the response headers arrive, which can take up to
    CONNECT_TIMEOUT. It runs in a helper thread here, and this thread checks the
    stop event every 50 ms. On stop, Stopped is raised right away. If the headers
    arrive after that, the helper closes the response itself.
    """
    ev = getattr(_TL, "stop_event", None)
    if ev is None:
        return urllib.request.urlopen(req, timeout=timeout)
    box = {}
    abandoned = threading.Event()

    def run():
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
        except BaseException as e:
            box["err"] = e
            return
        if abandoned.is_set():
            try:
                r.close()
            except Exception:
                pass
            return
        box["r"] = r

    t = threading.Thread(target=run, daemon=True)
    t.start()
    while t.is_alive():
        if ev.is_set():
            abandoned.set()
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


def _connect(url, data, h, timeout=None):
    """Open the request, retrying connection failures and 429/5xx. Returns the response."""
    timeout = timeout or CONNECT_TIMEOUT
    attempt = 0
    while True:
        req = urllib.request.Request(url, data, {"Content-Type": "application/json", **h})
        try:
            return _urlopen_stoppable(req, timeout)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            if e.code in (429, 500, 502, 503, 504) and attempt < CONNECT_RETRIES:
                attempt += 1
                _sleep_stoppable(min(2 ** attempt, 4))
                continue
            raise RuntimeError(f"HTTP {e.code}: {detail}")
        except OSError as e:
            if attempt < CONNECT_RETRIES:
                attempt += 1
                _sleep_stoppable(min(2 ** attempt, 4))
                continue
            raise RuntimeError(f"connection failed: {getattr(e, 'reason', e)}")


def _relax_timeout(r, secs):
    """After the first event, allow the normal mid-stream silence instead of the short first-event limit."""
    try:
        r.fp.raw._sock.settimeout(secs)
    except AttributeError:
        pass


class Stopped(Exception):
    """The model call was stopped by the user pressing stop."""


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


def sse(url, body, h, state=None):
    """Stream server-sent events.

    If the model sends nothing for the first-event grace (FIRST_EVENT_SECS, or IMAGE_FIRST_EVENT_SECS when
    the request carries images), the request is dropped and sent again, silently,
    up to MODEL_RETRIES times. Retries only happen before the first event, so nothing shown is repeated.
    Once a reply has started, a silence longer than STREAM_IDLE_SECS fails the turn."""
    data = json.dumps(body).encode()
    grace = _first_event_secs(data)
    for attempt in range(MODEL_RETRIES + 1):
        r = _connect(url, data, h)
        started = False
        last = time.monotonic()
        try:
            import select as _select
            _relax_timeout(r, STREAM_IDLE_SECS)
            _sock = None
            try:
                _sock = r.fp.raw._sock
            except AttributeError:
                _sock = None
            while True:
                if _sock is not None:
                    try:
                        _buffered = bool(getattr(r, "fp", None) is not None and r.fp.peek(1))
                    except Exception:
                        _buffered = False
                    if _buffered:
                        _ready = [_sock]
                    else:
                        try:
                            _ready, _, _ = _select.select([_sock], [], [], 0.02)
                        except (OSError, ValueError):
                            _ready = [_sock]
                    if not _ready:
                        ev_stop = getattr(_TL, "stop_event", None)
                        if ev_stop is not None and ev_stop.is_set():
                            raise Stopped("stopped by user")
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
                    raw = r.readline()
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
                    return
                last = time.monotonic()
                line = raw.decode().strip()
                if not line.startswith("data:"):
                    continue
                p = line[5:].strip()
                if not p or p == "[DONE]":
                    continue
                try:
                    ev = json.loads(p)
                except ValueError:
                    continue
                if not started:
                    started = True
                yield ev
            continue
        except (Stopped, Interrupted):
            raise
        except Exception as e:
            if started:
                st = state or {}
                raise Interrupted(str(e) or e.__class__.__name__,
                                 text=st.get("text", ""),
                                 calls=st.get("calls", [])) from e
            raise
        finally:
            try:
                r.close()
            except Exception:
                pass
    raise RuntimeError(f"no response from the model after {grace:g} seconds, {MODEL_RETRIES + 1} tries")


def _img_parts(msgs, be):
    """Collect image attachments into API content parts."""
    out = []
    for x in msgs:
        if x.get("role") != "user":
            continue
        for a in x.get("attachments") or []:
            if a.get("kind") != "image":
                continue
            sid = x.get("sid") or ""
            b64 = W.attachment_b64(sid, a["id"], a.get("ext") or "")
            if not b64:
                continue
            if be == "anthropic":
                out.append((a, {"type": "source", "source": {"type": "base64",
                                                             "media_type": a["mime"], "data": b64}}))
            elif be == "gemini":
                out.append((a, {"inline_data": {"mime_type": a["mime"], "data": b64}}))
            else:
                out.append((a, {"type": "image_url",
                                "image_url": {"url": f"data:{a['mime']};base64,{b64}"}}))
    return out


_NOTE_RE = re.compile(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)')


def _live_note(emit, name, raw, last):
    """Forward set_status text while its arguments are still streaming in.

    The model writes {"text": "..."} as JSON deltas. Each time the text grows,
    the new partial line goes to the harness, so the user sees the model's
    plan as it is typed, not after the whole turn ends. Returns the last note sent.
    """
    if name != "set_status":
        return last
    m = _NOTE_RE.search(raw or "")
    if not m:
        return last
    text = m.group(1)
    try:
        text = json.loads('"' + text + '"')
    except ValueError:
        pass
    text = text.strip()
    if text and text != last:
        return text
    return last


def openai_call(b, system, msgs, emit, use_tools=True):
    m = [{"role": "system", "content": system}]
    for x in msgs:
        if x["role"] == "tool":
            m.append({"role": "tool", "tool_call_id": x["id"], "content": x["content"]})
        elif x.get("calls"):
            m.append({"role": "assistant", "content": x["content"] or None,
                      "tool_calls": [{"id": k["id"], "type": "function",
                                      "function": {"name": k["name"],
                                                   "arguments": json.dumps(k["args"])}} for k in x["calls"]]})
        else:
            txt = x.get("content") or ""
            imgs = [p for a, p in _img_parts([x], "openai") if a.get("kind") == "image"]
            if imgs:
                m.append({"role": "user", "content": ([{"type": "text", "text": txt}] if txt else []) + imgs})
            else:
                m.append({"role": x["role"], "content": txt})
    body = {"model": b["model"], "messages": m, "stream": True}
    rs = getattr(_TL, "request_settings", {})
    if rs.get("temperature") is not None:
        body["temperature"] = max(0, min(2, float(rs["temperature"])))
    if rs.get("max_tokens"):
        key = "max_completion_tokens" if "openai.com" in str(b.get("url") or "") else "max_tokens"
        body[key] = int(rs["max_tokens"])
    eff = getattr(_TL, "native_effort", None)
    if eff:
        body["reasoning_effort"] = "high" if eff == "max" else eff
    if use_tools:
        from backend import tools as T
        body["tools"] = [{"type": "function", "function": {k: v for k, v in t.items() if k != "write"}}
                         for t in _tools()]
    txt = ""
    tc = {}
    state = {"text": "", "calls": []}
    if True:
        for ev in sse(b["url"].rstrip("/") + "/chat/completions", body,
                      {"Authorization": "Bearer " + b["key"]} if b.get("key") else {}, state):
            if ev.get("usage"):
                _use(ev["usage"].get("prompt_tokens"), ev["usage"].get("completion_tokens"))
            d = (ev.get("choices") or [{}])[0].get("delta") or {}
            rsn = d.get("reasoning_content") or d.get("reasoning")
            if isinstance(rsn, str) and rsn:
                emit({"t": "reasoning", "text": rsn})
            if d.get("content"):
                txt += d["content"]
                emit({"t": "delta", "text": d["content"]})
            for q in d.get("tool_calls") or []:
                k = tc.setdefault(q.get("index", 0), {"id": "", "name": "", "a": ""})
                f = q.get("function") or {}
                k["id"] = q.get("id") or k["id"]
                k["name"] = f.get("name") or k["name"]
                k["a"] += f.get("arguments") or ""
                k["note"] = _live_note(emit, k["name"], k["a"], k.get("note", ""))
            state["text"] = txt
            state["calls"] = _openai_calls(tc)
    return txt, _openai_calls(tc)


def _openai_calls(tc):
    """Turn the accumulated tool-call deltas into call dicts."""
    calls = []
    seen = set()
    for _, k in sorted(tc.items()):
        try:
            args = json.loads(k["a"] or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments are not an object")
        except ValueError:
            args = {"_invalid_json": str(k["a"])[:2000]}
        cid = k["id"] or uuid.uuid4().hex[:8]
        if cid in seen:
            cid = uuid.uuid4().hex[:8]
        seen.add(cid)
        calls.append({"id": cid, "name": k["name"], "args": args})
    return calls


def _strict_schema(node):
    """Copy a JSON schema with additionalProperties: false on every object, as strict tool use requires."""
    if isinstance(node, dict):
        out = {k: _strict_schema(v) for k, v in node.items()}
        if out.get("type") == "object":
            out.setdefault("additionalProperties", False)
        return out
    if isinstance(node, list):
        return [_strict_schema(v) for v in node]
    return node


STRICT_TOOLS = C.E("ANTHROPIC_STRICT_TOOLS", "1") == "1"


def anthropic_call(b, system, msgs, emit, use_tools=True):
    m = []
    for x in msgs:
        if x["role"] == "tool":
            blk = {"type": "tool_result", "tool_use_id": x["id"], "content": x["content"]}
            if m and m[-1]["role"] == "user" and isinstance(m[-1]["content"], list):
                m[-1]["content"].append(blk)
            else:
                m.append({"role": "user", "content": [blk]})
        elif x.get("calls"):
            m.append({"role": "assistant", "content": ([{"type": "text", "text": x["content"]}] if x["content"] else [])
                      + [{"type": "tool_use", "id": k["id"], "name": k["name"], "input": k["args"]} for k in x["calls"]]})
        else:
            txt = x.get("content") or ""
            imgs = [p for a, p in _img_parts([x], "anthropic") if a.get("kind") == "image"]
            if imgs:
                m.append({"role": "user", "content": imgs + ([{"type": "text", "text": txt}] if txt else [])})
            else:
                m.append({"role": x["role"], "content": txt})
    _budget = (getattr(_TL, "request_settings", None) or {}).get("max_tokens")
    body = {"model": b["model"], "max_tokens": int(_budget or C.E("MAX_TOKENS", "8192")), "stream": True,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}], "messages": m}
    rs = getattr(_TL, "request_settings", {})
    if rs.get("temperature") is not None and not getattr(_TL, "native_effort", None):
        body["temperature"] = max(0, min(1, float(rs["temperature"])))
    eff = getattr(_TL, "native_effort", None)
    if eff and "claude" in str(b.get("model", "")).lower():
        budget = {"low": 1024, "medium": 5000, "high": 10000, "max": 20000}[eff]
        body["thinking"] = {"type": "enabled", "budget_tokens": budget}
        body["max_tokens"] = max(body["max_tokens"], budget + 2048)
    if use_tools:
        from backend import tools as T
        _tl = _tools()
        # strict: true makes the model's tool input follow the schema (required args present, right types).
        # it is what stops a call going out with its path missing or a placeholder in place of a value.
        body["tools"] = [({"name": t["name"], "description": t["description"], "input_schema": _strict_schema(t["parameters"]),
                           **({"strict": True} if STRICT_TOOLS else {})})
                         for t in _tl]
        if body["tools"]:
            body["tools"][-1] = {**body["tools"][-1], "cache_control": {"type": "ephemeral"}}
    txt = ""
    bl = {}
    state = {"text": "", "calls": []}
    for ev in sse(b["url"].rstrip("/") + "/v1/messages", body,
                  {"x-api-key": b["key"] or os.environ.get("ANTHROPIC_API_KEY", ""),
                   "anthropic-version": "2023-06-01"}, state):
        t = ev.get("type")
        if t == "message_start":
            _u = (ev.get("message") or {}).get("usage") or {}
            _use((_u.get("input_tokens") or 0) + (_u.get("cache_read_input_tokens") or 0)
                 + (_u.get("cache_creation_input_tokens") or 0), _u.get("output_tokens"))
        elif t == "message_delta":
            _use(None, (ev.get("usage") or {}).get("output_tokens"))
        if t == "content_block_start":
            bl[ev["index"]] = dict(ev["content_block"], a="")
            if ev["content_block"].get("type") in ("thinking", "redacted_thinking"):
                emit({"t": "reasoning", "text": ""})
        elif t == "content_block_delta":
            d = ev["delta"]
            if d.get("type") == "text_delta":
                txt += d["text"]
                emit({"t": "delta", "text": d["text"]})
            elif d.get("type") == "thinking_delta":
                emit({"t": "reasoning", "text": d.get("thinking") or ""})
            elif d.get("type") == "input_json_delta":
                blk = bl[ev["index"]]
                blk["a"] += d.get("partial_json") or ""
                blk["note"] = _live_note(emit, blk.get("name"), blk["a"], blk.get("note", ""))
        elif t == "error":
            raise RuntimeError((ev.get("error") or {}).get("message", "anthropic error"))
        state["text"] = txt
        state["calls"] = _anthropic_calls(bl)
    return txt, _anthropic_calls(bl)


def _anthropic_calls(bl):
    """Turn the accumulated tool_use blocks into call dicts."""
    calls = []
    for _, x in sorted(bl.items()):
        if x.get("type") != "tool_use":
            continue
        try:
            args = json.loads(x.get("a") or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments are not an object")
        except ValueError:
            args = {"_invalid_json": str(x.get("a"))[:2000]}
        calls.append({"id": x["id"], "name": x["name"], "args": args})
    return calls


def _gem_schema(sch):
    """Gemini wants upper-case types and a restricted schema."""
    def conv(node):
        if not isinstance(node, dict):
            return {}
        out = {"type": str(node.get("type", "string")).upper()}
        if "description" in node:
            out["description"] = node["description"]
        if node.get("properties"):
            out["properties"] = {k: conv(v) for k, v in node["properties"].items()}
        if node.get("required"):
            out["required"] = list(node["required"])
        if "items" in node:
            out["items"] = conv(node["items"])
        if isinstance(node.get("enum"), list):
            out["enum"] = [str(x) for x in node["enum"]]
        return out
    return conv(sch)


def gemini_call(b, system, msgs, emit, use_tools=True):
    base = b["url"].rstrip("/")
    key = b.get("key") or os.environ.get("GEMINI_API_KEY", "")
    model = b["model"].removeprefix("models/")
    contents = []
    for x in msgs:
        role = x["role"]
        if role == "tool":
            nm = x.get("name") or ""
            contents.append({"role": "user", "parts": [{"functionResponse": {"name": nm,
                             "response": {"result": x["content"]}}}]})
            continue
        if role == "assistant":
            parts = []
            if x.get("content"):
                parts.append({"text": x["content"]})
            for k in x.get("calls") or []:
                parts.append({"functionCall": {"name": k["name"], "args": k["args"]}})
            contents.append({"role": "model", "parts": parts})
            continue
        parts = []
        for a, p in _img_parts([x], "gemini"):
            if a.get("kind") == "image":
                parts.append(p)
        if x.get("content"):
            parts.append({"text": x["content"]})
        contents.append({"role": "user", "parts": parts})
    body = {"contents": contents, "systemInstruction": {"parts": [{"text": system}]}}
    rs = getattr(_TL, "request_settings", {})
    gen = {}
    if rs.get("temperature") is not None:
        gen["temperature"] = max(0, min(2, float(rs["temperature"])))
    if rs.get("max_tokens"):
        gen["maxOutputTokens"] = int(rs["max_tokens"])
    eff = getattr(_TL, "native_effort", None)
    if rs.get("fast") and ("gemini-2.5" in model or "gemini-3" in model):
        gen["thinkingConfig"] = {"includeThoughts": False, "thinkingBudget": 0} if "gemini-2.5" in model \
            else {"includeThoughts": False, "thinkingLevel": "MINIMAL"}
    elif "gemini-2.5" in model or "gemini-3" in model:
        tc = {"includeThoughts": True}
        if eff:
            if "gemini-2.5" in model:
                tc["thinkingBudget"] = {"low": 1024, "medium": 8192, "high": 24576, "max": 24576}[eff]
            else:
                tc["thinkingLevel"] = "HIGH" if eff == "max" else eff.upper()
        gen["thinkingConfig"] = tc
    if gen:
        body["generationConfig"] = gen
    if use_tools:
        from backend import tools as T
        body["tools"] = [{"functionDeclarations": [
            {"name": t["name"], "description": t["description"], "parameters": _gem_schema(t["parameters"])}
            for t in _tools()]}]
    url = f"{base}/v1beta/models/{model}:streamGenerateContent?alt=sse&key={quote(key)}"
    txt = ""
    calls = []
    state = {"text": "", "calls": []}
    for ev in sse(url, body, {"x-goog-api-key": key}, state):
        if ev.get("usageMetadata"):
            um = ev["usageMetadata"]
            _use(um.get("promptTokenCount"),
                 (um.get("candidatesTokenCount") or 0) + (um.get("thoughtsTokenCount") or 0))
        for cand in ev.get("candidates") or []:
            for part in (cand.get("content") or {}).get("parts") or []:
                if part.get("thought"):
                    emit({"t": "reasoning", "text": part.get("text") or ""})
                    continue
                if part.get("text"):
                    txt += part["text"]
                    emit({"t": "delta", "text": part["text"]})
                fc = part.get("functionCall")
                if fc:
                    calls.append({"id": uuid.uuid4().hex[:8], "name": fc.get("name", ""),
                                  "args": fc.get("args") or {}})
                    _live_note(emit, fc.get("name", ""), json.dumps(fc.get("args") or {}), "")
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
    _TL.usage = {}
    level = (getattr(_TL, "request_settings", None) or {}).get("reasoning_effort")
    mname = str(b.get("model", "")).lower()
    reasons = model_capabilities(b.get("model"), be)["reasoning_effort"]
    hidden = be == "openai" and reasons and "openai.com" in str(b.get("url") or "")
    if hidden:
        level = level or "low"
    native = level in THINK_PROMPT and not hidden and (reasons
                                                       or (be == "anthropic" and "claude" in mname)
                                                       or (be == "gemini" and "gemini" in mname))
    _TL.native_effort = level if native else None
    if hidden:
        _TL.native_effort = "minimal" if "gpt-5" in mname else "low"
    fast = bool((getattr(_TL, "request_settings", None) or {}).get("fast"))
    if level in THINK_PROMPT and not native:
        system = system + "\n\n" + THINK_PROMPT[level]
    elif not native and not fast:
        # fast mode skips the planning preamble: it is extra text the model has to write first
        system = system + "\n\n" + PLAN_PROMPT
    # bolt means no visible reasoning. every reasoning event (reasoning_content, Claude thinking
    # blocks, and <think> text split out below) is dropped before it reaches the client;
    # the answer text still streams as before
    bolt = str((getattr(_TL, "request_settings", None) or {}).get("bolt") or "off")
    quiet = bolt != "off"

    def out(o):
        if quiet and isinstance(o, dict) and o.get("t") == "reasoning":
            return
        emit(o)

    split = _ThinkSplit(out)

    def emit2(o):
        if isinstance(o, dict) and o.get("t") == "delta":
            split.feed(o.get("text") or "")
        else:
            out(o)

    txt, calls = ADAPTERS.get(be, openai_call)(b, system, msgs, emit2, use_tools)
    split.flush()
    txt = re.sub(r"<think>.*?</think>\s*", "", txt or "", flags=re.S)
    txt = re.sub(r"<think>.*$", "", txt, flags=re.S)
    return txt, calls


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def model_capabilities(model, backend):
    m = str(model or "").lower()
    reasoning = any(x in m for x in ("o1", "o3", "o4", "gpt-5", "claude-3-7", "claude-sonnet-4",
                                     "gemini-2.5", "gemini-3", "deepseek-r1", "qwen3"))
    vision = any(x in m for x in ("vision", "4o", "gpt-4.1", "claude-3", "gemini", "llava", "pixtral"))
    tools = not any(x in m for x in ("embedding", "whisper", "tts", "moderation"))
    temp = not any(x in m for x in ("o1", "o3", "o4", "gpt-5"))
    return {"reasoning_effort": reasoning, "temperature": temp, "vision": vision,
            "tools": tools, "audio": False,
            "source": "model-name heuristic; verify against provider documentation"}


def models(c, be):
    try:
        if be == "openai":
            b = c["openai"]
            h = {"Authorization": "Bearer " + b["key"]} if b.get("key") else {}
            u = b["url"].rstrip("/") + "/models"
        elif be == "gemini":
            b = c["gemini"]
            k = b.get("key") or os.environ.get("GEMINI_API_KEY", "")
            if not k:
                return []
            h = {"x-goog-api-key": k}
            u = b["url"].rstrip("/") + "/v1beta/models?pageSize=100"
        else:
            b = c["anthropic"]
            k = b["key"] or os.environ.get("ANTHROPIC_API_KEY", "")
            if not k:
                return []
            h = {"x-api-key": k, "anthropic-version": "2023-06-01"}
            u = b["url"].rstrip("/") + "/v1/models?limit=100"
        d = json.load(urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=8))
        if be == "gemini":
            return sorted(m["name"].removeprefix("models/") for m in d.get("models", [])
                          if "generateContent" in ",".join(m.get("supportedGenerationMethods", [])) or True)
        return sorted(m["id"] for m in d["data"])
    except Exception:
        return []


def all_models(c):
    with ThreadPoolExecutor(3) as ex:
        r = list(ex.map(lambda be: models(c, be), BACKENDS))
    out = []
    for be, ids in zip(BACKENDS, r):
        cur = c[be]["model"]
        has = (be == c["backend"] or c[be].get("key")
               or os.environ.get({"anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}.get(be, "")))
        if cur and cur not in ids and (ids or has):
            ids = [cur] + ids
        if ids:
            out.append({"backend": be, "label": BE_LABEL[be], "models": ids})
    return {"groups": out, "backend": c["backend"], "current": c[c["backend"]]["model"]}


def resolve_spec(spec, c):
    """Resolve a model spec string like 'openai/gpt-4o' or a saved alias id."""
    s = str(spec or "").strip()
    if not s:
        raise ValueError("empty model spec")
    if s.startswith("alias:"):
        s = s[6:]
    if "::" in s:
        be, mdl = s.split("::", 1)
        if be in BACKENDS and mdl:
            _m = next((x for x in c.get("models", []) if x.get("model") == mdl), None)
            return {"backend": be, "model": mdl, "url": c[be]["url"], "key": c[be]["key"], "ctx": int((_m or {}).get("ctx") or 0)}
    m = next((x for x in c.get("models", []) if x["id"] == s or x["alias"] == s), None)
    if m:
        be = m["backend"]
        out = {"backend": be, "model": m["model"], "url": m["url"] or c[be]["url"], "key": c[be]["key"], "ctx": int(m.get("ctx") or 0)}
        if m["key_env"] and os.environ.get(m["key_env"]):
            out["key"] = os.environ[m["key_env"]]
        return out
    if "/" in s:
        be, mdl = s.split("/", 1)
        if be in BACKENDS:
            _m = next((x for x in c.get("models", []) if x.get("model") == mdl), None)
            return {"backend": be, "model": mdl, "url": c[be]["url"], "key": c[be]["key"], "ctx": int((_m or {}).get("ctx") or 0)}
    for be in BACKENDS:
        if c[be]["model"] == s:
            _m = next((x for x in c.get("models", []) if x.get("model") == s), None)
            return {"backend": be, "model": s, "url": c[be]["url"], "key": c[be]["key"], "ctx": int((_m or {}).get("ctx") or 0)}
    raise ValueError("unknown model: " + s)

