"""Per-chat workspaces — one folder per chat, everything on disk in one place.

A chat's folder is ``~/.pcchat/workspaces/<session_id>/`` and holds:

    session.json        transcript, notebook cells, chat metadata
    attachments/        uploads that belong to this chat
    library/            files this chat saved to the Library
    <everything else>   files a python script wrote while running here

The old flat layout (``sessions/``, ``artifacts/``, ``attachments/``,
``library/``) is migrated once, on first run, so existing installs keep
their history.  Migration is idempotent: it never overwrites a file that
already exists in a workspace.
"""
import json, os, shutil, uuid

from backend import config as C
from backend import pdf as PDF
from backend import agents as AG


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _move(src, dst):
    """Move a file, keeping the newer copy when both exist. Returns True if moved."""
    if not os.path.exists(src):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst):
        try:
            if os.path.getmtime(src) > os.path.getmtime(dst):
                shutil.copy2(src, dst)
        except OSError:
            pass
        try:
            os.remove(src)
        except OSError:
            pass
        return False
    try:
        shutil.move(src, dst)
        return True
    except OSError:
        return False


def migrate_legacy():
    """Move pre-workspace files into workspaces. Safe to call on every start."""
    moved = 0

    if os.path.isdir(C.SD):
        for fn in os.listdir(C.SD):
            if not fn.endswith(".json"):
                continue
            sid = fn[:-5]
            moved += _move(os.path.join(C.SD, fn), C.ws_session_path(sid))

    att_owner = {}
    if os.path.isdir(C.ATD):
        # only read chats' transcripts when there are legacy attachments to place
        for sid in list_workspace_ids():
            s = load_session(sid) or {}
            for m in s.get("msgs", []):
                for a in m.get("attachments") or []:
                    if isinstance(a, dict) and a.get("id"):
                        att_owner[a["id"]] = sid

    if os.path.isdir(C.ATD):
        for fn in os.listdir(C.ATD):
            aid = os.path.splitext(fn)[0]
            sid = att_owner.get(aid, C.SHARED_WS)
            moved += _move(os.path.join(C.ATD, fn), os.path.join(C.ws_attachments_dir(sid), fn))

    if os.path.isdir(C.AD):
        for fn in os.listdir(C.AD):
            if not fn.endswith(".json"):
                continue
            src = os.path.join(C.AD, fn)
            try:
                with open(src) as f:
                    meta = json.load(f)
            except Exception:
                meta = {}
            sid = str(meta.get("session") or C.SHARED_WS)
            moved += _move(src, os.path.join(C.ws_artifacts_dir(sid), fn))

    if os.path.isdir(C.LD):
        for fn in os.listdir(C.LD):
            if fn.endswith(".json"):
                moved += _move(os.path.join(C.LD, fn), os.path.join(C.shared_library_dir(), fn))

    moved += _rename_pieces_folders()

    return moved


def _rename_pieces_folders():
    """Rename each chat's old artifacts/ folder to pieces/. Keeps both copies if both exist."""
    moved = 0
    for sid in list_workspace_ids() + [C.SHARED_WS]:
        root = C.workspace_dir(sid)
        old, new = os.path.join(root, "artifacts"), os.path.join(root, "pieces")
        if not os.path.isdir(old):
            continue
        if not os.path.exists(new):
            try:
                os.rename(old, new)
                moved += 1
                continue
            except OSError:
                pass
        os.makedirs(new, exist_ok=True)
        for fn in os.listdir(old):
            moved += _move(os.path.join(old, fn), os.path.join(new, fn))
        try:
            os.rmdir(old)
        except OSError:
            pass
    return moved


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def list_workspace_ids():
    """Every conversation on disk: the data folder's own, plus those in agents' .sessions folders."""
    ids = set()
    try:
        ids.update(d for d in os.listdir(C.WS_ROOT)
                   if os.path.isdir(os.path.join(C.WS_ROOT, d)) and d != C.SHARED_WS)
    except OSError:
        pass
    ids.update(AG.bound_session_ids())
    return sorted(ids)


def load_session(sid):
    """The chat record, or None when there is no such chat."""
    if not sid:
        return None
    p = C.ws_session_path(sid)
    if not os.path.exists(p):
        return None
    return C.load(p, None)


def _meta_path(sid):
    return os.path.join(C.workspace_dir(sid), "meta.json")


def _summary(sid, s):
    return {"id": sid, "title": s.get("title", ""), "project": s.get("project"), "folder": s.get("folder"),
            "pinned": s.get("pinned", False), "archived": s.get("archived", False),
            "temporary": bool(s.get("temporary")),
            "model": (s.get("settings") or {}).get("model") or ""}


def save_session(sid, obj):
    C.ensure_workspace(sid)
    C.save(C.ws_session_path(sid), obj)
    # the sidebar reads this small file, not the whole transcript
    C.save(_meta_path(sid), _summary(sid, obj))
    return obj


def list_sessions():
    """Sidebar summary of every chat, newest first.

    Reads each chat's small meta.json. A chat saved before meta.json existed is
    read in full once, and its meta.json is written so the next listing is fast.
    """
    out = []
    for sid in list_workspace_ids():
        meta = C.load(_meta_path(sid), None)
        if meta is None:
            s = load_session(sid)
            if not s:
                continue
            meta = _summary(sid, s)
            try:
                C.save(_meta_path(sid), meta)
            except OSError:
                pass
        if meta.get("temporary"):
            continue
        s = meta
        p = C.ws_session_path(sid)
        try:
            updated = int(os.path.getmtime(p) * 1000)
        except OSError:
            updated = 0
        wd = C.workspace_dir(sid)
        home = os.path.expanduser("~")
        if wd == home or wd.startswith(home + os.sep):
            wd = "~" + wd[len(home):]
        out.append({"id": sid, "title": s.get("title", ""), "updated": updated,
                    "project": s.get("project"), "folder": s.get("folder"),
                    "pinned": s.get("pinned", False), "archived": s.get("archived", False),
                    "model": s.get("model") or "",
                    "workdir": wd})
    out.sort(key=lambda x: -x["updated"])
    return out


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _library_dirs(sid):
    """Workspace library first, then the shared library every chat can see."""
    dirs = []
    if sid:
        dirs.append(C.ws_library_dir(sid))
    elif True:
        for s in list_workspace_ids():
            dirs.append(C.ws_library_dir(s))
    shared = C.shared_library_dir()
    if shared not in dirs:
        dirs.append(shared)
    return dirs


def library_list(sid=None):
    out = []
    for d in _library_dirs(sid):
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not fn.endswith(".json"):
                continue
            x = C.load(os.path.join(d, fn), {})
            if not x:
                continue
            scope = "shared" if d == C.shared_library_dir() else "chat"
            out.append({"id": x["id"], "name": x.get("name", "untitled"),
                        "size": len(str(x.get("text", "")).encode()),
                        "updated": x.get("updated", 0), "scope": scope})
    out.sort(key=lambda x: -(x.get("updated") or 0))
    return out


def library_load(sid, lid):
    for d in _library_dirs(sid):
        p = os.path.join(d, os.path.basename(lid) + ".json")
        if os.path.exists(p):
            return C.load(p, None)
    return None


def library_save(sid, name, text):
    """Save a library file. With a chat id it lands in that chat's workspace
    library; without one it lands in the shared library every chat sees."""
    if len(str(text).encode()) > int(C.E("LIBRARY_MAX_KB", "1024")) * 1024:
        raise ValueError("file too large (LIBRARY_MAX_KB)")
    i = uuid.uuid4().hex[:8]
    if sid:
        C.ensure_workspace(sid)
        d = C.ws_library_dir(sid)
    else:
        d = C.shared_library_dir()
    C.save(os.path.join(d, i + ".json"),
           {"id": i, "name": (name or "untitled")[:120], "text": text, "updated": C.ms()})
    return i


def library_delete(sid, lid):
    for d in _library_dirs(sid):
        p = os.path.join(d, os.path.basename(lid) + ".json")
        if os.path.exists(p):
            try:
                os.remove(p)
                return True
            except OSError:
                return False
    return False


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def attachment_path(sid, aid, ext):
    return os.path.join(C.ws_attachments_dir(sid), os.path.basename(aid) + (ext or ""))


def attachment_find(aid):
    """Locate an attachment id in any workspace -> (sid, path) or (None, None)."""
    for s in list_workspace_ids() + [C.SHARED_WS]:
        d = C.ws_attachments_dir(s)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if os.path.splitext(fn)[0] == aid:
                return s, os.path.join(d, fn)
    return None, None


def attachment_b64(sid, aid, ext):
    import base64
    try:
        with open(attachment_path(sid, aid, ext), "rb") as f:
            return base64.b64encode(f.read()).decode()
    except OSError:
        s, p = attachment_find(aid)
        if p:
            try:
                with open(p, "rb") as f:
                    return base64.b64encode(f.read()).decode()
            except OSError:
                pass
    return ""


def store_attachment(sid, name, raw, mime):
    """Save an uploaded file into the chat's workspace; return its metadata.

    Without a chat id the file waits in the shared area — the chat claims it
    as soon as it exists (see claim_attachments).
    """
    import base64
    mime = mime or PDF.magic(raw)
    aid = uuid.uuid4().hex[:12]
    if mime == "application/pdf":
        if len(raw) > C.MAX_PDF:
            raise ValueError(f"PDF too large (max {C.MAX_PDF // 1048576} MB)")
        ext, txt, pages = ".pdf", "", 0
        meta = {"id": aid, "name": name, "mime": mime, "ext": ext, "kind": "pdf",
                "size": len(raw), "pages": pages, "chars": len(txt)}
    elif mime in C.IMG_TYPES:
        if len(raw) > C.MAX_IMG:
            raise ValueError(f"image too large (max {C.MAX_IMG // 1048576} MB)")
        ext = C.IMG_TYPES[mime]
        meta = {"id": aid, "name": name, "mime": mime, "ext": ext, "kind": "image", "size": len(raw)}
    else:
        raise ValueError("unsupported file type — PDF, PNG, JPEG, GIF or WebP")
    if sid:
        C.ensure_workspace(sid)
        d = C.ws_attachments_dir(sid)
    else:
        d = os.path.join(C.WS_ROOT, C.SHARED_WS, "attachments")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, os.path.basename(aid) + ext), "wb") as f:
        f.write(raw)
    return meta


def claim_attachments(sid, files):
    """Move attachments that were uploaded before the chat existed into it."""
    moved = []
    for f in files or []:
        a = f.get("att") if isinstance(f, dict) else None
        if not a or not a.get("id"):
            continue
        aid = a["id"]
        dst = attachment_path(sid, aid, a.get("ext") or "")
        if os.path.exists(dst):
            continue
        s2, src = attachment_find(aid)
        if not src:
            continue
        C.ensure_workspace(sid)
        try:
            shutil.move(src, dst)
            moved.append(aid)
        except OSError:
            pass
    return moved


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
INTERNAL = {"pieces", "artifacts", "attachments", "library", "session.json", "meta.json", ".sessions", ".soul"}

def workspace_files(sid):
    """Plain files sitting in the workspace root — the script's output."""
    root = C.workspace_dir(sid)
    out = []
    if not os.path.isdir(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir == ".":
            rel_dir = ""
            dirnames[:] = [x for x in dirnames if x not in INTERNAL]
        for fn in filenames:
            rel = os.path.join(rel_dir, fn) if rel_dir else fn
            if rel in INTERNAL:
                continue
            p = os.path.join(dirpath, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append({"path": rel.replace(os.sep, "/"), "name": fn,
                        "size": st.st_size, "updated": int(st.st_mtime * 1000)})
    out.sort(key=lambda x: x["path"])
    return out

