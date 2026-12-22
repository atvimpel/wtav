"""Desktop awareness and control (Hyprland / Wayland, plus small X11 fallbacks).

Reads window/workspace state from the compositor and drives the desktop:
focus windows, switch workspaces, launch apps, take screenshots, and inject
mouse/keyboard input.

Hyprland >= 0.5x exposes its dispatchers through Lua: every call is an
expression passed to `hyprctl dispatch`, e.g.

    hl.dsp.focus({window="class:helium"})
    hl.dsp.focus({workspace="3"})
    hl.dsp.exec_cmd("kitty")
    hl.dsp.cursor.move({x=400,y=300})

Older Hyprland builds use the classic dispatcher syntax; `_lua_or_classic`
tries Lua first and falls back, so both work.

Input injection (clicks, wheel, keyboard) goes through a virtual uinput
device created by a tiny helper run with the system python (python-evdev),
because the app venv does not ship evdev. `wtype` is used for text when
installed.
"""

import json
import os
import shutil
import subprocess
import time

TIMEOUT = 6.0


class DesktopError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Compositor detection / plumbing
# ---------------------------------------------------------------------------

def _is_hyprland() -> bool:
    return bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")) and bool(shutil.which("hyprctl"))


def _is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY"))


def _is_x11() -> bool:
    return bool(os.environ.get("DISPLAY")) and not _is_wayland()


def compositor() -> str:
    if _is_hyprland():
        return "hyprland"
    if _is_wayland():
        return (os.environ.get("XDG_CURRENT_DESKTOP") or "wayland").lower()
    if _is_x11():
        return (os.environ.get("XDG_CURRENT_DESKTOP") or "x11").lower()
    return "unknown"


def _run(cmd, timeout=TIMEOUT, binary=False):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if binary:
        return r
    return r.returncode, r.stdout.decode("utf-8", "replace").strip(), r.stderr.decode("utf-8", "replace").strip()


def _hyprctl(*args):
    rc, out, err = _run(["hyprctl", *args])
    if rc != 0:
        raise DesktopError(f"hyprctl {' '.join(args)}: {err or out}")
    return out


def _hypr_json(*args):
    out = _hyprctl("-j", *args)
    try:
        return json.loads(out)
    except ValueError:
        raise DesktopError(f"hyprctl -j {' '.join(args)} returned non-JSON: {out[:200]}")


def _lua(expr: str) -> str:
    """Run one Hyprland Lua dispatcher expression. Returns 'ok' or raises."""
    rc, out, err = _run(["hyprctl", "dispatch", expr])
    msg = (out or err or "").strip()
    low = msg.lower()
    if rc != 0 or "error" in low or low.startswith("invalid"):
        raise DesktopError(f"dispatch failed: {msg[:300] or rc}")
    return msg or "ok"


def _shq(s: str) -> str:
    """Quote a string as a Lua literal."""
    return json.dumps(s)


def _lua_or_classic(lua_expr: str, classic: list) -> str:
    """Try the Lua dispatcher; fall back to classic hyprctl dispatch syntax."""
    try:
        return _lua(lua_expr)
    except DesktopError:
        rc, out, err = _run(["hyprctl", "dispatch", *classic])
        if rc != 0:
            raise DesktopError(f"dispatch failed: {(err or out)[:300]}")
        return (out or "ok").strip()


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def _ws_of(win: dict):
    ws = win.get("workspace") or {}
    return ws.get("name") or ws.get("id")


def get_state() -> dict:
    """Compact snapshot: monitors, workspaces, windows, active window, cursor."""
    comp = compositor()
    if comp != "hyprland":
        raise DesktopError(
            f"desktop_state only knows Hyprland right now (session reports '{comp}'). "
            "Wayland compositors other than Hyprland are not supported yet."
        )

    monitors = _hypr_json("monitors")
    workspaces = _hypr_json("workspaces")
    clients = _hypr_json("clients")
    try:
        active = _hypr_json("activewindow") or {}
    except DesktopError:
        active = {}

    mons = [{
        "name": m.get("name", ""),
        "size": [m.get("width", 0), m.get("height", 0)],
        "scale": m.get("scale", 1.0),
        "focused": bool(m.get("focused")),
        "active_ws": (m.get("activeWorkspace") or {}).get("name"),
        "at": [m.get("x", 0), m.get("y", 0)],
    } for m in monitors]

    wss = [{
        "id": w.get("id"),
        "name": w.get("name") or str(w.get("id")),
        "monitor": w.get("monitor", ""),
        "windows": w.get("windows", 0),
        "last_window": (w.get("lastwindow") or "")[:60],
        "focused": bool(w.get("focused", False)),
        "special": (w.get("name") or "").startswith("special"),
    } for w in workspaces]

    wins = [{
        "address": c.get("address", ""),
        "class": c.get("class", ""),
        "title": (c.get("title") or "")[:100],
        "workspace": _ws_of(c),
        "at": c.get("at", [0, 0]),
        "size": c.get("size", [0, 0]),
        "floating": bool(c.get("floating")),
        "focus_history": c.get("focusHistoryID", 999),
    } for c in clients]
    wins.sort(key=lambda w: (w["focus_history"], str(w["workspace"])))

    try:
        pos = _hyprctl("cursorpos")
        cx, cy = [int(float(p)) for p in pos.replace(",", " ").split()[:2]]
    except Exception:
        cx = cy = -1

    return {
        "compositor": "hyprland",
        "monitors": mons,
        "workspaces": wss,
        "windows": wins,
        "active": {
            "address": active.get("address", ""),
            "class": active.get("class", ""),
            "title": (active.get("title") or "")[:100],
            "workspace": _ws_of(active) if active else None,
        } if active else None,
        "cursor": [cx, cy],
        "active_ws": next((m["active_ws"] for m in mons if m["focused"]), None),
    }


def _find_windows(q: str) -> list:
    """Match windows by address, class or title (case-insensitive substring)."""
    ql = q.strip().lower()
    if ql.startswith("address:"):
        addr = q.strip().split(":", 1)[1].lower()
        return [w for w in get_state()["windows"] if w["address"].lower().startswith(addr)]
    if ql.startswith("class:"):
        ql = ql.split(":", 1)[1]
    if ql.startswith("title:"):
        ql = ql.split(":", 1)[1]
    out = []
    for w in get_state()["windows"]:
        if ql in (w["class"] or "").lower() or ql in (w["title"] or "").lower():
            out.append(w)
    return out


# ---------------------------------------------------------------------------
# Focus / workspace
# ---------------------------------------------------------------------------

def focus(target: str) -> str:
    """Focus a window ('class:helium', 'title:...', 'address:0x...', or plain 'helium')
    or switch workspace ('workspace:3' / 'workspace:name')."""
    t = (target or "").strip()
    if not t:
        raise DesktopError("empty target")
    if compositor() != "hyprland":
        raise DesktopError(f"desktop_focus not supported on {compositor()}")

    low = t.lower()
    if low.startswith("workspace:"):
        ws = t.split(":", 1)[1].strip()
        _lua_or_classic("hl.dsp.focus({workspace=%s})" % _shq(ws), ["workspace", ws])
        time.sleep(0.05)
        st = get_state()
        return f"switched to workspace {st.get('active_ws')!r} (active window: {st['active']['class'] if st.get('active') else 'none'})"

    # window selector
    hw = _find_windows(t)
    if not hw:
        raise DesktopError(f"no window matches {t!r}. Open windows: " +
                           ", ".join(sorted({w['class'] for w in get_state()['windows'] if w['class']})))
    w = hw[0]
    sel = "address:" + w["address"]
    _lua_or_classic("hl.dsp.focus({window=%s})" % _shq(sel), ["focuswindow", sel])
    time.sleep(0.05)
    st = get_state()
    return (f"focused {w['class']!r} (address {w['address']}, workspace {w['workspace']}); "
            f"active now: {st['active']['class'] if st.get('active') else 'none'}")


def place_active_chat(width: int = 620, height: int = 780, margin: int = 24) -> str:
    """Float, pin, and place the active terminal in the top-right corner."""
    if compositor() != "hyprland":
        raise DesktopError(f"chat placement not supported on {compositor()}")
    st = get_state()
    win = st.get("active")
    if not win:
        raise DesktopError("no active window to place")
    if (win.get("class") or "").lower() not in {"kitty", "alacritty", "foot", "wezterm", "ghostty"}:
        raise DesktopError(f"active window is {win.get('class')!r}, not a supported terminal")
    raw_win = _hypr_json("activewindow") or {}
    raw_monitors = _hypr_json("monitors")
    mon = next((m for m in raw_monitors if m.get("id") == raw_win.get("monitor")), None)
    if not mon:
        raise DesktopError("could not find the active window's monitor")
    scale = float(mon.get("scale") or 1.0)
    mon_w = int(round(int(mon["width"]) / scale))
    mon_h = int(round(int(mon["height"]) / scale))
    res = mon.get("reserved") or [0, 0, 0, 0]
    res_l, res_t, res_r, res_b = (int(res[i]) if i < len(res) else 0 for i in range(4))
    avail_w = max(360, mon_w - res_l - res_r)
    avail_h = max(280, mon_h - res_t - res_b)
    margin = max(0, int(margin))
    width = max(360, min(int(width), avail_w - 2 * margin))
    height = max(280, min(int(height), avail_h - 2 * margin))
    x = int(mon["x"]) + mon_w - res_r - width - margin
    y = int(mon["y"]) + res_t + margin
    addr = win["address"]
    sel = f"address:{addr}"
    lua_sel = _shq(sel)
    if not raw_win.get("floating"):
        _lua_or_classic(
            f'hl.dsp.window.float({{window={lua_sel}, action="on"}})',
            ["togglefloating", sel],
        )
    _lua_or_classic(
        f"hl.dsp.window.resize({{window={lua_sel}, exact=true, x={width}, y={height}}})",
        ["resizewindowpixel", f"exact {width} {height},{sel}"],
    )
    _lua_or_classic(
        f"hl.dsp.window.move({{window={lua_sel}, exact=true, x={x}, y={y}}})",
        ["movewindowpixel", f"exact {x} {y},{sel}"],
    )
    if not raw_win.get("pinned"):
        _lua_or_classic(
            f'hl.dsp.window.pin({{window={lua_sel}, action="on"}})',
            ["pin", sel],
        )
    time.sleep(0.08)
    clients = _hypr_json("clients") or []
    after = next((c for c in clients if c.get("address") == addr), None)
    if not after:
        raise DesktopError("window disappeared while placing it")
    return (f"placed {after['class']!r} top-right at {after['at'][0]},{after['at'][1]} "
            f"({after['size'][0]}x{after['size'][1]}); floating={after['floating']}, pinned={after['pinned']}")


# ---------------------------------------------------------------------------
# Launching apps
# ---------------------------------------------------------------------------

def _desktop_files_for(name: str):
    name_l = name.lower()
    dirs = [os.path.expanduser("~/.local/share/applications"), "/usr/share/applications",
            "/var/lib/flatpak/exports/share/applications",
            os.path.expanduser("~/.local/share/flatpak/exports/share/applications")]
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".desktop"):
                continue
            p = os.path.join(d, fn)
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    txt = f.read()
            except OSError:
                continue
            stem = fn[:-8].lower()
            fields = {}
            for line in txt.splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    if k in ("Name", "Exec", "NoDisplay", "Terminal") and k not in fields:
                        fields[k] = v.strip()
            if "Exec" not in fields or fields.get("NoDisplay") == "true":
                continue
            if name_l in stem or name_l in (fields.get("Name") or "").lower():
                import re as _re
                cmd = _re.sub(r"\s*%[a-zA-Z]", "", fields["Exec"]).strip()
                if cmd:
                    yield p, cmd
                break


def resolve_app_command(name: str):
    for p, cmd in _desktop_files_for(name):
        return cmd
    if shutil.which(name):
        return name
    return None


def open_app(app: str) -> str:
    """Open an app, or focus it if a window of that class is already open."""
    name = (app or "").strip()
    if not name:
        raise DesktopError("empty app name")
    comp = compositor()

    # 1) already running?  focus it instead of spawning a second instance
    try:
        hits = [w for w in get_state()["windows"]
                if name.lower() in (w["class"] or "").lower()]
    except DesktopError:
        hits = []
    if hits:
        w = hits[0]
        return f"already open - " + focus("address:" + w["address"])

    # 2) resolve a command: .desktop Exec, or the binary itself
    cmd = resolve_app_command(name)
    if not cmd:
        raise DesktopError(f"no application matches {name!r} (no .desktop entry, not on PATH)")

    if comp == "hyprland":
        _lua_or_classic("hl.dsp.exec_cmd(%s)" % _shq(cmd), ["exec", cmd])
    else:
        subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.2)

    # 3) report what appeared (best effort)
    try:
        st = get_state()
        hits = [w for w in st["windows"] if name.lower() in (w["class"] or "").lower()]
        if hits:
            return f"launched {cmd!r}; window {hits[0]['class']!r} is on workspace {hits[0]['workspace']}"
    except DesktopError:
        pass
    return f"launched {cmd!r} (no matching window seen yet)"


# ---------------------------------------------------------------------------
# Screenshot
# ---------------------------------------------------------------------------

def _screen_max_width() -> int:
    try:
        return max(int(m["width"]) for m in _hypr_json("monitors"))
    except Exception:
        return 1920


def screenshot(max_width: int = 800, monitor: str = None) -> bytes:
    """Capture the screen as PNG bytes, downscaled to <= max_width.

    grim is preferred (it can target one monitor and downscale). Without it,
    fall back to backend.screen, which uses whatever the OS provides
    (screencapture, PowerShell, scrot, spectacle, ...); that path captures
    the primary screen at full size, so it is only used with no monitor."""
    try:
        max_width = max(64, int(float(max_width or 1280)))
    except (TypeError, ValueError, OverflowError):
        max_width = 1280
    if not shutil.which("grim"):
        if monitor:
            raise DesktopError("grim is not installed (needed to screenshot one monitor)")
        try:
            from backend import screen
            return screen.capture_png()
        except Exception as e:
            raise DesktopError(str(e))
    full_w = _screen_max_width()
    if monitor:
        for m in _hypr_json("monitors"):
            if m.get("name") == monitor:
                full_w = int(m.get("width") or full_w)
                break
    factor = min(1.0, max_width / full_w) if full_w else 1.0
    cmd = ["grim"]
    if monitor:
        cmd += ["-o", monitor]
    if factor < 0.999:
        cmd += ["-s", f"{factor:.3f}"]
    cmd += ["-"]
    r = _run(cmd, timeout=10, binary=True)
    if r.returncode != 0 or not r.stdout:
        raise DesktopError("grim failed: " + r.stderr.decode("utf-8", "replace")[:200])
    if r.stdout[:8] != b"\x89PNG\r\n\x1a\n":
        raise DesktopError("grim returned non-PNG data")
    return r.stdout


# ---------------------------------------------------------------------------
# Input injection (uinput helper via system python + python-evdev)
# ---------------------------------------------------------------------------

_UINPUT_HELPER = r"""
import json, sys, time
try:
    from evdev import UInput, ecodes as e
except Exception as ex:
    print(json.dumps({"ok": False, "error": "python-evdev missing: %s" % ex})); sys.exit(0)

plan = json.loads(sys.stdin.read() or "{}")

def keycode(name):
    n = name.strip()
    if not n:
        return None
    if n.lower() in ("enter", "return"): return e.KEY_ENTER
    if n.lower() == "space": return e.KEY_SPACE
    special = {"esc": "ESC", "escape": "ESC", "tab": "TAB", "backspace": "BACKSPACE",
               "delete": "DELETE", "del": "DELETE", "home": "HOME", "end": "END",
               "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT",
               "pageup": "PAGEUP", "pagedown": "PAGEDOWN", "insert": "INSERT"}
    low = n.lower()
    if low in special:
        return getattr(e, "KEY_" + special[low], None)
    if low.startswith("f") and low[1:].isdigit():
        return getattr(e, "KEY_F%s" % low[1:], None)
    c = getattr(e, "KEY_" + n.upper().replace("-", ""), None)
    return c

all_keys = []
for op in ("keys", "chords"):
    for chord in plan.get(op, []):
        for k in (chord if isinstance(chord, list) else [chord]):
            c = keycode(k)
            if c is not None:
                all_keys.append(c)

rows = [e.KEY_F1 + i for i in range(8)]
base_keys = [e.KEY_LEFTCTRL, e.KEY_RIGHTCTRL, e.KEY_LEFTSHIFT, e.KEY_RIGHTSHIFT,
             e.KEY_LEFTALT, e.KEY_RIGHTALT, e.KEY_LEFTMETA, e.KEY_RIGHTMETA,
             e.KEY_ENTER, e.KEY_TAB, e.KEY_ESC, e.KEY_BACKSPACE, e.KEY_DELETE,
             e.KEY_SPACE]
caps = {e.EV_KEY: sorted(set(base_keys + rows + all_keys + [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE])),
        e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL]}

ui = UInput(caps, name="vimpel-input", bustype=3)

def tap(k):
    ui.write(e.EV_KEY, k, 1); ui.syn(); time.sleep(0.004)
    ui.write(e.EV_KEY, k, 0); ui.syn(); time.sleep(0.004)

if plan.get("op") == "click":
    b = {"left": e.BTN_LEFT, "right": e.BTN_RIGHT, "middle": e.BTN_MIDDLE}.get(plan.get("button", "left"), e.BTN_LEFT)
    ui.write(e.EV_KEY, b, 1); ui.syn(); time.sleep(0.012)
    ui.write(e.EV_KEY, b, 0); ui.syn()
elif plan.get("op") == "scroll":
    n = int(plan.get("amount", 1))
    d = -1 if plan.get("direction") == "down" else 1
    for _ in range(max(1, n)): ui.write(e.EV_REL, e.REL_WHEEL, d); ui.syn(); time.sleep(0.02)
elif plan.get("op") == "keys":
    for k in plan.get("keys", []):
        c = keycode(k)
        if c is not None: tap(c)
elif plan.get("op") == "chords":
    for chord in plan.get("chords", []):
        chord_codes = [keycode(k) for k in chord if keycode(k) is not None]
        if not chord_codes:
            continue
        mods, main = chord_codes[:-1], chord_codes[-1]
        for m in mods:
            ui.write(e.EV_KEY, m, 1); ui.syn()
        time.sleep(0.02)
        tap(main)
        for m in reversed(mods):
            ui.write(e.EV_KEY, m, 0); ui.syn()
        time.sleep(0.03)
elif plan.get("op") == "text":
    SHIFT = { "!": ("1", 1), "@": ("2", 1), "#": ("3", 1), "$": ("4", 1), "%": ("5", 1),
              "^": ("6", 1), "&": ("7", 1), "*": ("8", 1), "(": ("9", 1), ")": ("0", 1),
              "_": ("-", 1), "+": ("=", 1), "{": ("[", 1), "}": ("]", 1), "|": ("\\", 1),
              ":": (";", 1), '"': ("'", 1), "<": (",", 1), ">": (".", 1), "?": ("/", 1),
              "~": ("`", 1) }
    KEYMAP = {"1":"1","-":"MINUS","=":"EQUAL","[":"LEFTBRACE","]":"RIGHTBRACE",
              "\\":"BACKSLASH",";":"SEMICOLON","'":"APOSTROPHE",",":"COMMA",
              ".":"DOT","/":"SLASH","`":"GRAVE"}
    for ch in plan.get("text", ""):
        shift = False
        if ch == "\n": k = e.KEY_ENTER
        elif ch == "\t": k = e.KEY_TAB
        elif ch == " ": k = e.KEY_SPACE
        elif ch in SHIFT:
            name, shift = SHIFT[ch]
            k = getattr(e, "KEY_" + KEYMAP.get(name, name.upper()), None)
        elif ch.isupper():
            k = getattr(e, "KEY_" + ch, None)
            shift = True
        else:
            k = getattr(e, "KEY_" + KEYMAP.get(ch, ch.upper() if ch.isalnum() else ""), None)
        if not k: continue
        if shift:
            ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1); ui.syn()
        tap(k)
        if shift:
            ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0); ui.syn()
ui.close()
print(json.dumps({"ok": True}))
"""


def _inject(plan: dict) -> None:
    py = shutil.which("python3") or shutil.which("python")
    if not py:
        raise DesktopError("no system python3 available for input injection")
    r = subprocess.run([py, "-c", _UINPUT_HELPER], input=json.dumps(plan).encode(),
                       capture_output=True, timeout=30)
    out = (r.stdout or b"").decode("utf-8", "replace").strip()
    try:
        res = json.loads(out) if out else {}
    except ValueError:
        res = {}
    if not res.get("ok"):
        raise DesktopError(f"input helper failed: {res.get('error') or (r.stderr or b'').decode()[:200] or out[:200]}")


_KNAME = {"ctrl": "LEFTCTRL", "control": "LEFTCTRL", "shift": "LEFTSHIFT", "alt": "LEFTALT",
          "super": "LEFTMETA", "meta": "LEFTMETA", "win": "LEFTMETA"}


def _keycode(token: str) -> str:
    return _KNAME.get(token.lower(), token.upper().replace("-", ""))


def _key_tokens(keys: str):
    """'ctrl+c, Return' -> [['LEFTCTRL','C'], ['ENTER']] (list of chord lists)."""
    chords = []
    for combo in str(keys).split(","):
        parts = [p.strip() for p in combo.split("+") if p.strip()]
        if parts:
            chords.append([_keycode(p) for p in parts])
    return chords


def move_cursor(x: int, y: int) -> str:
    if compositor() != "hyprland":
        if _is_x11() and shutil.which("xdotool"):
            _run(["xdotool", "mousemove", str(int(x)), str(int(y))])
            return f"cursor moved to {int(x)},{int(y)}"
        raise DesktopError(f"move_cursor not supported on {compositor()}")
    _lua_or_classic("hl.dsp.cursor.move({x=%d,y=%d})" % (int(x), int(y)), ["movecursor", str(int(x)), str(int(y))])
    return f"cursor moved to {int(x)},{int(y)}"


def click(x: int, y: int, button: str = "left") -> str:
    move_cursor(x, y)
    time.sleep(0.03)
    _inject({"op": "click", "button": button})
    return f"clicked {button} at {int(x)},{int(y)}"


def scroll(direction: str = "down", amount: int = 3) -> str:
    d = "up" if str(direction).lower() in ("up", "u", "1") else "down"
    _inject({"op": "scroll", "direction": d, "amount": int(amount or 3)})
    return f"scrolled {d} x{int(amount or 3)}"


def key(keys: str) -> str:
    chords = _key_tokens(keys)
    if not chords:
        raise DesktopError("no keys given")
    if shutil.which("wtype") and _is_wayland():
        wmod = {"LEFTCTRL": "ctrl", "LEFTSHIFT": "shift", "LEFTALT": "alt", "LEFTMETA": "logo",
                "RIGHTCTRL": "ctrl", "RIGHTSHIFT": "shift", "RIGHTALT": "alt", "RIGHTMETA": "logo"}
        args = []
        for chord in chords:
            mods = chord[:-1]
            for m in mods:
                args += ["-M", wmod.get(m, m.lower())]
            args += ["-k", chord[-1].lower() if len(chord[-1]) > 1 else chord[-1]]
            for m in reversed(mods):
                args += ["-m", wmod.get(m, m.lower())]
        rc, out, err = _run(["wtype", *args])
        if rc != 0:
            raise DesktopError("wtype failed: " + err[:200])
        return f"pressed {keys}"
    _inject({"op": "chords", "chords": chords, "keys": sorted({k for c in chords for k in c})})
    return f"pressed {keys}"


def type_text(text: str) -> str:
    text = str(text)
    if not text:
        raise DesktopError("empty text")
    if _is_wayland() and shutil.which("wtype"):
        rc, out, err = _run(["wtype", "--delay", "2", "--", text], timeout=20)
        if rc != 0:
            raise DesktopError("wtype failed: " + err[:200])
        return f"typed {len(text)} chars via wtype"
    if _is_x11() and shutil.which("xdotool"):
        rc, out, err = _run(["xdotool", "type", "--clearmodifiers", "--delay", "12", text], timeout=30)
        if rc != 0:
            raise DesktopError("xdotool failed: " + err[:200])
        return f"typed {len(text)} chars via xdotool"
    _inject({"op": "text", "text": text})
    return f"typed {len(text)} chars via uinput"
