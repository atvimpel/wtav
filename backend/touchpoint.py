"""Touchpoint: scoped, time-limited control of the user's desktop.

Desktop tools are off until the user runs /tpt on in a chat. A grant covers
only the scopes and minutes the user chose, and it lives in memory, so a
restart clears it. Input actions (click, type, key press) and app launches
ask every time: they are never auto-approved and never remembered with
"always allow". Every decision is written to touchpoint.log. Typed text is
logged as a character count only.
"""
import json
import os
import threading
import time

from backend import config as C
from backend import desktop as DT

SCOPE_TOOLS = {
    "observe": {"desktop_state", "desktop_screenshot"},
    "navigate": {"desktop_focus", "desktop_open", "desktop_place_chat",
                 "desktop_move_cursor", "desktop_scroll"},
    "input": {"desktop_click", "desktop_type", "desktop_key"},
}
ALL_TOOLS = set().union(*SCOPE_TOOLS.values())
INPUT_TOOLS = SCOPE_TOOLS["input"]
# these always ask, even inside a grant
ALWAYS_ASK = INPUT_TOOLS | {"desktop_open"}
DEFAULT_SCOPES = ("observe", "navigate")
DEFAULT_MINUTES = 15
MAX_MINUTES = 60
INPUT_RATE_PER_MIN = 20

# password managers and auth prompts: no screenshots, no input
BLOCKED_CLASSES = {
    "keepassxc", "bitwarden", "1password", "seahorse",
    "polkit-gnome-authentication-agent-1", "org.kde.polkit-kde-authentication-agent-1",
}
TERMINAL_CLASSES = {
    "kitty", "alacritty", "foot", "wezterm", "org.wezfurlong.wezterm",
    "ghostty", "xterm", "konsole", "gnome-terminal",
}
# typing into a terminal is shell access by another name, so it is off unless set
TERMINAL_INPUT = C.E("TP_TERMINAL_INPUT", "0").strip() == "1"

# while a grant is live, the chat is locked to this vision model. it must be a
# saved model in the user's config: resolve_spec() matches the entry's id.
MODEL_SPEC = "alias:nim-nemotron-vl"
MODEL_NAME = "NVIDIA Nemotron 3.5 Super VL 120B A12B"

LOG_PATH = os.path.join(C.DATA, "touchpoint.log")

_LOCK = threading.Lock()
# sid -> {"scopes": set, "until": float, "lock": (addr, cls) | None, "inputs": [ts]}
_GRANTS = {}


def _now():
    return time.time()


def audit(sid, event, tool="", detail=""):
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "sid": str(sid)[:64],
            "event": event, "tool": tool, "detail": str(detail)[:300]}
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _live(sid):
    """A copy of this chat's grant, or None. Expired grants are dropped here."""
    sid = str(sid)
    expired = False
    with _LOCK:
        g = _GRANTS.get(sid)
        if g and _now() >= g["until"]:
            _GRANTS.pop(sid, None)
            g, expired = None, True
        out = None if g is None else {"scopes": set(g["scopes"]), "until": g["until"],
                                      "lock": g["lock"], "inputs": list(g["inputs"])}
    if expired:
        audit(sid, "expired")
    return out


def grant(sid, scopes=DEFAULT_SCOPES, minutes=DEFAULT_MINUTES):
    scopes = {s for s in scopes if s in SCOPE_TOOLS}
    if not scopes:
        raise ValueError("no valid scope")
    minutes = max(1, min(int(minutes), MAX_MINUTES))
    with _LOCK:
        _GRANTS[str(sid)] = {"scopes": scopes, "until": _now() + minutes * 60,
                             "lock": None, "inputs": []}
    audit(sid, "grant", detail="scopes=%s minutes=%d" % (",".join(sorted(scopes)), minutes))


def revoke(sid, why="off"):
    with _LOCK:
        g = _GRANTS.pop(str(sid), None)
    if g is not None:
        audit(sid, "revoke", detail=why)


def locked(sid):
    """True while this chat's grant is live: its model is locked to MODEL_SPEC."""
    return _live(sid) is not None


def allowed_tools(sid):
    """Desktop tool names this chat may offer to the model right now."""
    g = _live(sid)
    if g is None:
        return set()
    out = set()
    for s in g["scopes"]:
        out |= SCOPE_TOOLS[s]
    return out


def needs_ask(name):
    """True when this call must go to the user, whatever auto mode says."""
    return name in ALWAYS_ASK


def _active_window():
    try:
        w = DT._hypr_json("activewindow") or {}
    except Exception:
        return None
    if not isinstance(w, dict) or not w.get("address"):
        return None
    return {"addr": str(w.get("address")), "cls": str(w.get("class") or "").lower()}


def snapshot(sid):
    """Record the focused window when an action is put to the user.

    check() refuses the action if focus has moved by the time it runs.
    """
    w = _active_window()
    with _LOCK:
        g = _GRANTS.get(str(sid))
        if g is not None:
            g["lock"] = (w["addr"], w["cls"]) if w else None


def describe(name, args):
    """One line for the approval prompt, naming the window it would act on."""
    w = _active_window()
    where = ("in %s" % w["cls"]) if w else "(focused window unknown)"
    args = args if isinstance(args, dict) else {}
    if name == "desktop_type":
        what = "type %d characters" % len(str(args.get("text") or ""))
    elif name == "desktop_key":
        what = "press %s" % str(args.get("keys") or "")[:60]
    elif name == "desktop_click":
        what = "click at %s,%s" % (args.get("x"), args.get("y"))
    elif name == "desktop_open":
        what = "open %s" % str(args.get("app") or "")[:60]
    else:
        what = name
    return "Touchpoint: %s %s" % (what, where)


def _detail(name, args):
    args = args if isinstance(args, dict) else {}
    if name == "desktop_type":
        return "chars=%d" % len(str(args.get("text") or ""))
    if name in ("desktop_key", "desktop_open", "desktop_focus"):
        return str(args.get("keys") or args.get("app") or args.get("target") or "")[:120]
    if name in ("desktop_click", "desktop_move_cursor"):
        return "x=%s y=%s" % (args.get("x"), args.get("y"))
    return ""


def _deny(sid, name, reason, args):
    audit(sid, "deny", name, "%s; %s" % (reason, _detail(name, args)))
    return False, reason


def check(sid, name, args=None):
    """(allowed, reason). Called right before a desktop tool runs."""
    if name not in ALL_TOOLS:
        return True, ""
    g = _live(sid)
    if g is None:
        return _deny(sid, name, "touchpoint is off for this chat (use /tpt on)", args)
    scope = next(s for s, tools in SCOPE_TOOLS.items() if name in tools)
    if scope not in g["scopes"]:
        return _deny(sid, name, "the %s scope is not granted (/tpt on ... %s)" % (scope, scope), args)

    if name in INPUT_TOOLS or name == "desktop_screenshot":
        w = _active_window()
        if w is None:
            return _deny(sid, name, "cannot read the focused window, so this is refused", args)
        if w["cls"] in BLOCKED_CLASSES:
            return _deny(sid, name, "the focused app (%s) is on the block list" % w["cls"], args)

    if name in INPUT_TOOLS:
        if name in ("desktop_type", "desktop_key") and w["cls"] in TERMINAL_CLASSES and not TERMINAL_INPUT:
            return _deny(sid, name, "typing into a terminal is off (set TP_TERMINAL_INPUT=1 to allow)", args)
        if g["lock"] != (w["addr"], w["cls"]):
            return _deny(sid, name, "focus changed since you approved this action", args)
        now = _now()
        with _LOCK:
            live = _GRANTS.get(str(sid))
            if live is not None:
                live["inputs"] = [t for t in live["inputs"] if now - t < 60]
                if len(live["inputs"]) >= INPUT_RATE_PER_MIN:
                    return _deny(sid, name, "rate limit: %d input actions a minute" % INPUT_RATE_PER_MIN, args)
                live["inputs"].append(now)

    audit(sid, "allow", name, _detail(name, args))
    return True, ""


def handle_command(sid, arg):
    """Text for the /tpt command: on [minutes] [observe|navigate|input], off, status."""
    parts = (arg or "").lower().split()
    cmd = parts[0] if parts else "status"
    if cmd in ("on", "grant", "start"):
        minutes, scopes, bad = DEFAULT_MINUTES, [], []
        for p in parts[1:]:
            if p.isdigit():
                minutes = int(p)
            elif p in SCOPE_TOOLS:
                scopes.append(p)
            else:
                bad.append(p)
        if bad:
            return "unknown: %s. use /tpt on [minutes] [observe|navigate|input]" % " ".join(bad)
        if minutes > MAX_MINUTES:
            minutes = MAX_MINUTES
        scopes = scopes or list(DEFAULT_SCOPES)
        grant(sid, scopes, minutes)
        note = " clicks, typing and key presses ask every time." if "input" in scopes else ""
        return "touchpoint on for %d min: %s. model locked to %s until it ends.%s" % (
            max(1, min(minutes, MAX_MINUTES)), ", ".join(sorted(set(scopes))), MODEL_NAME, note)
    if cmd in ("off", "stop"):
        revoke(sid, "user")
        return "touchpoint off."
    g = _live(sid)
    if g is None:
        return "touchpoint is off. /tpt on [minutes] [observe|navigate|input]"
    left = max(1, int((g["until"] - _now()) // 60))
    return "touchpoint on: %s, about %d min left." % (", ".join(sorted(g["scopes"])), left)
