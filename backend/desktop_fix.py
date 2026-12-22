import re
p = 'backend/desktop.py'
s = open(p).read()

new_helper = '''_UINPUT_HELPER = r"""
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
    ui.write(e.EV_KEY, k, 1); ui.syn(); time.sleep(0.012)
    ui.write(e.EV_KEY, k, 0); ui.syn(); time.sleep(0.012)

if plan.get("op") == "click":
    b = {"left": e.BTN_LEFT, "right": e.BTN_RIGHT, "middle": e.BTN_MIDDLE}.get(plan.get("button", "left"), e.BTN_LEFT)
    ui.write(e.EV_KEY, b, 1); ui.syn(); time.sleep(0.05)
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
              "_": ("-", 1), "+": ("=", 1), "{": ("[", 1), "}": ("]", 1), "|": ("\\\\", 1),
              ":": (";", 1), "\"": ("'", 1), "<": (",", 1), ">": (".", 1), "?": ("/", 1),
              "~": ("`", 1) }
    KEYMAP = {"1":"1","-":"MINUS","=":"EQUAL","[":"LEFTBRACE","]":"RIGHTBRACE",
              "\\\\":"BACKSLASH",";":"SEMICOLON","'":"APOSTROPHE",",":"COMMA",
              ".":"DOT","/":"SLASH","`":"GRAVE"}
    for ch in plan.get("text", ""):
        shift = False
        if ch == "\\n": k = e.KEY_ENTER
        elif ch == "\\t": k = e.KEY_TAB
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
'''

s = re.sub(r'_UINPUT_HELPER\s*=\s*r?\'\'\'.*?\'\'\'', new_helper, s, flags=re.DOTALL)
open(p, 'w').write(s)
print("Replaced helper")
