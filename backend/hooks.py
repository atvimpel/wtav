"""Lifecycle hooks.

Drop an executable script into <data>/hooks/<event>/ and it runs on that event.
The payload arrives on stdin as JSON, the event and chat id are in the
environment, and cwd is the chat workspace.

Events:
  turn_start   before a reply is generated
  pre_tool     before a tool runs; exit 2 blocks the call (stdout is the reason)
  post_tool    after a tool ran; stdout is appended to the tool result
  turn_end     after a reply finished

The whole thing is best-effort: a broken hook can block its own tool call but
never crashes the agent.
"""
import json
import os
import subprocess

from backend import config as C

EVENTS = ("turn_start", "pre_tool", "post_tool", "turn_end")
TIMEOUT = 10


def hooks_dir(event):
    return os.path.join(C.DATA, "hooks", event)


def scripts(event):
    d = hooks_dir(event)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    out = []
    for n in names:
        p = os.path.join(d, n)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            out.append(p)
    return out


def run(event, payload, sid="", timeout=TIMEOUT):
    """Run every hook for this event. Returns (blocked_reason_or_None, output_text)."""
    parts = []
    blocked = None
    for p in scripts(event):
        env = dict(os.environ, VIMPEL_EVENT=event, VIMPEL_SID=str(sid or ""),
                   VIMPEL_HOOK=os.path.basename(p))
        cwd = payload.get("cwd") if isinstance(payload, dict) else None
        if not isinstance(cwd, str) or not os.path.isdir(cwd):
            cwd = None
        try:
            r = subprocess.run([p], input=json.dumps(payload, default=str), capture_output=True,
                               text=True, timeout=timeout, env=env, cwd=cwd)
        except subprocess.TimeoutExpired:
            parts.append(f"{os.path.basename(p)}: timed out after {timeout}s")
            continue
        except OSError as e:
            parts.append(f"{os.path.basename(p)}: {e}")
            continue
        txt = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        if txt:
            parts.append(txt)
        if r.returncode == 2 and blocked is None:
            blocked = txt or err or f"blocked by hook {os.path.basename(p)}"
        elif r.returncode != 0:
            parts.append(f"{os.path.basename(p)} exited {r.returncode}" + (f": {err}" if err else ""))
    return blocked, "\n".join(parts)[:4000]


def summary():
    """What is installed, for /hooks or the config page."""
    out = []
    for ev in EVENTS:
        for p in scripts(ev):
            out.append({"event": ev, "name": os.path.basename(p)})
    return out
