#!/usr/bin/env python3
"""vimpel headless: one prompt in, the answer on stdout, no TUI.

    vimpel -p "fix the failing test"
    vimpel -p "list the files" --json       # every stream event as a JSON line
    echo "summarise this" | vimpel -p -     # prompt from stdin
    vimpel -p "..." --yolo                  # auto-approve tools that need it
    vimpel -p "..." --sid <id>              # continue an existing chat

The server is started by the launcher if it is not up. Exit code is 0 when the
turn finished, 1 when it errored or a tool was denied, 2 on bad arguments.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

PORT = os.environ.get("PORT") or os.environ.get("VIMPEL_PORT") or "8800"
BASE = (os.environ.get("VIMPEL_URL") or f"http://127.0.0.1:{PORT}").rstrip("/")


def post(path, body, timeout=30):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def stream_chat(payload, on_event):
    req = urllib.request.Request(BASE + "/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=3600) as r:
            for raw in r:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    ev = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                on_event(ev)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        raise SystemExit(f"vimpel: server said HTTP {e.code}: {body}")
    except urllib.error.URLError as e:
        raise SystemExit(f"vimpel: cannot reach the server at {BASE}: {e.reason}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vimpel", description="vimpel without the TUI")
    ap.add_argument("-p", "--print", dest="prompt", metavar="PROMPT",
                    help="the prompt; '-' reads it from stdin")
    ap.add_argument("prompt_words", nargs="*", help="prompt as plain words (same as -p)")
    ap.add_argument("--json", action="store_true", help="print every event as JSON lines on stdout")
    ap.add_argument("--yolo", action="store_true", help="auto-approve tools that ask")
    ap.add_argument("--sid", default=None, help="continue this chat id instead of a new one")
    ap.add_argument("--mode", default=None, help="reply mode, e.g. plan")
    ap.add_argument("--cwd", default=None, help="folder the chat works in (default: current dir)")
    a = ap.parse_args(argv)

    text = a.prompt if a.prompt is not None else " ".join(a.prompt_words)
    if text == "-":
        text = sys.stdin.read()
    if not text or not text.strip():
        ap.error("give a prompt: vimpel -p \"what should i do?\"")
    text = text.strip()

    sid = a.sid or str(uuid.uuid4())
    payload = {"sid": sid, "text": text, "files": [], "mode": a.mode,
               "folder": os.path.abspath(a.cwd or os.getcwd()), "retry": False}
    if a.yolo:
        payload["settings"] = {"auto": True}

    final = ""
    failed = ""
    denied = []

    def on_event(ev):
        nonlocal final, failed
        t = ev.get("t")
        if a.json:
            print(json.dumps(ev), flush=True)
        if t == "approve":
            ok = bool(a.yolo)
            if not ok:
                denied.append(ev.get("name"))
            post("/api/approve", {"id": ev.get("id"), "ok": ok, "always": ok})
            if not a.json:
                print(f"{'approve' if ok else 'DENIED '} {ev.get('name')} "
                      f"{json.dumps(ev.get('args') or {})[:160]}", file=sys.stderr, flush=True)
        elif t in ("tool", "calls") and not a.json:
            for c in (ev.get("calls") or [ev]):
                if isinstance(c, dict) and c.get("name"):
                    print(f"· {c['name']} {json.dumps(c.get('args') or {})[:140]}", file=sys.stderr, flush=True)
        elif t == "phase" and not a.json and ev.get("text"):
            print(f"… {ev['text'][:200]}", file=sys.stderr, flush=True)
        elif t == "final":
            final = str(ev.get("content") or "")
            if not a.json:
                print(final, flush=True)
        elif t == "error":
            failed = str(ev.get("text") or ev.get("error") or "something went wrong")
            if not a.json:
                print(f"vimpel: {failed}", file=sys.stderr, flush=True)

    stream_chat(payload, on_event)
    if a.json:
        print(json.dumps({"sid": sid, "final": final, "error": failed or None, "denied": denied}), flush=True)
    elif not final and not failed:
        print("vimpel: the turn ended without an answer", file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
