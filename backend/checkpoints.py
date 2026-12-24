"""Workspace checkpoints for /rewind.

A snapshot of the chat workspace is taken before each turn. Files are stored
content-addressed under <workspace>/.checkpoints/blobs, so an unchanged file is
never copied twice and a run of turns costs only what actually changed.
"""
import hashlib
import json
import os
import shutil
import time

from backend import config as C

DIR = ".checkpoints"
SKIP_TOP = {DIR, "attachments", "library", "artifacts", "session.json", "__pycache__"}
KEEP = 30


def _root(sid):
    return os.path.join(C.workspace_dir(sid), DIR)


def _manifest_path(sid):
    return os.path.join(_root(sid), "manifest.json")


def _load(sid):
    try:
        with open(_manifest_path(sid), encoding="utf-8") as f:
            m = json.load(f)
        if isinstance(m, dict) and isinstance(m.get("cps"), list):
            return m
    except (OSError, ValueError):
        pass
    return {"cps": []}


def _save(sid, m):
    os.makedirs(_root(sid), exist_ok=True)
    tmp = _manifest_path(sid) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f)
    os.replace(tmp, _manifest_path(sid))


def _walk(sid):
    """Every regular file in the workspace, minus our own bookkeeping."""
    ws = C.workspace_dir(sid)
    out = {}
    if not os.path.isdir(ws):
        return out
    for dp, dn, fn in os.walk(ws):
        if dp == ws:
            dn[:] = [d for d in dn if d not in SKIP_TOP]
        dn[:] = [d for d in dn if d != "__pycache__"]
        for f in fn:
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, ws)
            if rel.split(os.sep)[0] in SKIP_TOP:
                continue
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            out[rel] = p
    return out


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _current(sid):
    out = {}
    for rel, p in _walk(sid).items():
        try:
            out[rel] = _sha(p)
        except OSError:
            pass
    return out


def snapshot(sid, label=""):
    """Record the workspace before a turn. Returns the checkpoint index, or None."""
    try:
        if not os.path.isdir(C.workspace_dir(sid)):
            return None
        blobs = os.path.join(_root(sid), "blobs")
        os.makedirs(blobs, exist_ok=True)
        files = {}
        for rel, p in _walk(sid).items():
            try:
                sha = _sha(p)
            except OSError:
                continue
            files[rel] = sha
            b = os.path.join(blobs, sha)
            if not os.path.exists(b):
                try:
                    shutil.copyfile(p, b + ".part")
                    os.replace(b + ".part", b)
                except OSError:
                    pass
        m = _load(sid)
        cps = m["cps"]
        if cps and cps[-1].get("files") == files:
            # nothing changed since the last turn: fold this turn into that checkpoint
            cps[-1]["t"] = int(time.time())
            cps[-1]["turns"] = int(cps[-1].get("turns") or 0) + 1
            if label:
                cps[-1]["label"] = label
        else:
            cps.append({"i": (cps[-1]["i"] + 1) if cps else 1, "t": int(time.time()),
                        "label": label, "turns": 1, "files": files})
            del cps[:-KEEP]
        _gc(sid, cps)
        _save(sid, m)
        return cps[-1]["i"]
    except Exception:
        # a checkpoint must never cost a turn
        return None


def _gc(sid, cps):
    used = {sha for c in cps for sha in c["files"].values()}
    blobs = os.path.join(_root(sid), "blobs")
    try:
        for f in os.listdir(blobs):
            if f not in used and not f.endswith(".part"):
                try:
                    os.remove(os.path.join(blobs, f))
                except OSError:
                    pass
    except OSError:
        pass


def list_cps(sid):
    """Checkpoints newest-last, each with the paths that differ from the workspace now."""
    m = _load(sid)
    cur = _current(sid)
    out = []
    for c in m["cps"]:
        changed = sorted(k for k, v in (c.get("files") or {}).items() if cur.get(k) != v)
        added = sorted(k for k in cur if k not in (c.get("files") or {}))
        out.append({"i": c["i"], "t": c.get("t") or 0, "label": c.get("label") or "",
                    "turns": int(c.get("turns") or 1), "files": len(c.get("files") or {}),
                    "changed": changed[:40], "nchanged": len(changed),
                    "added": added[:40], "nadded": len(added)})
    return out


def restore(sid, i):
    """Put the workspace back to checkpoint i. Files edited since are rewritten from the blob store;
    files that did not exist at that checkpoint are removed. Returns a summary."""
    m = _load(sid)
    cps = m["cps"]
    if not cps:
        raise ValueError("no checkpoints for this chat yet")
    cp = next((c for c in cps if c["i"] == i), None)
    if cp is None:
        raise ValueError(f"no checkpoint {i}")
    ws = C.workspace_dir(sid)
    blobs = os.path.join(_root(sid), "blobs")
    cur = _current(sid)
    restored, removed, missing = [], [], []
    for rel, sha in (cp.get("files") or {}).items():
        if cur.get(rel) == sha:
            continue
        b = os.path.join(blobs, sha)
        if not os.path.exists(b):
            missing.append(rel)
            continue
        p = os.path.join(ws, rel)
        os.makedirs(os.path.dirname(p) or ws, exist_ok=True)
        shutil.copyfile(b, p)
        restored.append(rel)
    for rel, p in _walk(sid).items():
        if rel not in (cp.get("files") or {}):
            try:
                os.remove(p)
                removed.append(rel)
            except OSError:
                pass
    return {"i": cp["i"], "t": cp.get("t") or 0, "label": cp.get("label") or "",
            "restored": restored, "removed": removed, "missing": missing}


def clear(sid):
    shutil.rmtree(_root(sid), ignore_errors=True)
