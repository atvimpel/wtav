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
import json, os, re, shutil, threading, time, uuid

from backend import config as C
from backend import pdf as PDF
from backend import agents as AG

_AID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ATT_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
_MIGRATE_LOCK = threading.Lock()
_CLAIM_LOCK = threading.Lock()
_SESSION_LOCKS = {}
_SESSION_LOCKS_GUARD = threading.Lock()


def _session_lock(sid):
    with _SESSION_LOCKS_GUARD:
        if len(_SESSION_LOCKS) > 4096:
            _SESSION_LOCKS.clear()
        return _SESSION_LOCKS.setdefault(str(sid), threading.RLock())


def _shared_attachments_dir():
    return os.path.join(C.WS_ROOT, C.SHARED_WS, "attachments")


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def _install_file(src, dst):
    """Copy src onto dst via a temp file in dst's folder, then replace.
    The source is only removed by the caller after this succeeds."""
    d = os.path.dirname(os.path.abspath(dst))
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".move-{os.getpid()}-{time.monotonic_ns()}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _move(src, dst, keep_both=False):
    """Move a file, keeping the newer copy when both exist. Returns True if moved.

    Never deletes the source unless the destination copy is safely in place,
    and never follows symlinks on either side."""
    try:
        if os.path.islink(src) or not os.path.isfile(src):
            return False
        if os.path.abspath(src) == os.path.abspath(dst):
            return False
        if os.path.islink(dst) or os.path.isdir(dst):
            return False
        os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
        if os.path.exists(dst):
            if keep_both:
                return False
            if os.path.getmtime(src) <= os.path.getmtime(dst):
                os.remove(src)
                return False
            _install_file(src, dst)
            os.remove(src)
            return True
        try:
            os.rename(src, dst)
        except OSError:
            _install_file(src, dst)
            os.remove(src)
        return True
    except OSError:
        return False


def migrate_legacy():
    """Move pre-workspace files into workspaces. Safe to call on every start."""
    with _MIGRATE_LOCK:
        return _migrate_legacy_locked()


def _listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def _migrate_legacy_locked():
    moved = 0
    for fn in _listdir(C.SD):
        if not fn.endswith(".json"):
            continue
        sid = fn[:-5]
        if not C.valid_sid(sid):
            continue
        moved += _move(os.path.join(C.SD, fn), C.ws_session_path(sid))

    att_owner = {}
    ambiguous = set()
    if os.path.isdir(C.ATD):
        for sid in list_workspace_ids():
            s = load_session(sid) or {}
            msgs = s.get("msgs") if isinstance(s.get("msgs"), list) else []
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                for a in m.get("attachments") or []:
                    if isinstance(a, dict) and a.get("id"):
                        aid = str(a["id"])
                        if aid in att_owner and att_owner[aid] != sid:
                            ambiguous.add(aid)
                        att_owner[aid] = sid
    for aid in ambiguous:
        att_owner.pop(aid, None)

    for fn in _listdir(C.ATD):
        aid, ext = os.path.splitext(fn)
        if not _AID_RE.match(aid) or ext.lower() not in _ATT_EXTS:
            continue
        sid = att_owner.get(aid)
        dst_dir = C.ws_attachments_dir(sid) if sid else _shared_attachments_dir()
        moved += _move(os.path.join(C.ATD, fn), os.path.join(dst_dir, fn))

    for fn in _listdir(C.AD):
        if not fn.endswith(".json"):
            continue
        src = os.path.join(C.AD, fn)
        try:
            with open(src, encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            meta = {}
        sid = str(meta.get("session") or "") if isinstance(meta, dict) else ""
        dst_dir = C.ws_artifacts_dir(sid) if C.valid_sid(sid) else os.path.join(
            C.WS_ROOT, C.SHARED_WS, "artifacts")
        moved += _move(src, os.path.join(dst_dir, fn))

    for fn in _listdir(C.LD):
        if fn.endswith(".json"):
            moved += _move(os.path.join(C.LD, fn), os.path.join(C.shared_library_dir(), fn))

    moved += _rename_pieces_folders()
    return moved


def _rename_pieces_folders():
    """Rename each chat's old artifacts/ folder to pieces/. Keeps both copies if both exist."""
    moved = 0
    roots = [C.chat_dir(sid) for sid in list_workspace_ids()]
    roots.append(os.path.join(C.WS_ROOT, C.SHARED_WS))
    for root in roots:
        old, new = os.path.join(root, "artifacts"), os.path.join(root, "pieces")
        if os.path.islink(old) or not os.path.isdir(old):
            continue
        if not os.path.exists(new):
            try:
                os.rename(old, new)
                moved += 1
                continue
            except OSError:
                pass
        if os.path.islink(new) or not os.path.isdir(new):
            continue
        for fn in _listdir(old):
            moved += _move(os.path.join(old, fn), os.path.join(new, fn), keep_both=True)
        try:
            os.rmdir(old)
        except OSError:
            pass
    return moved


def list_workspace_ids():
    """Every conversation on disk: the data folder's own, plus those in agents' .sessions folders."""
    ids = set()
    for d in _listdir(C.WS_ROOT):
        full = os.path.join(C.WS_ROOT, d)
        if C.valid_sid(d) and os.path.isdir(full) and not os.path.islink(full):
            ids.add(d)
    ids.update(sid for sid in AG.bound_session_ids() if C.valid_sid(sid))
    return sorted(ids)


def load_session(sid):
    """The chat record, or None when there is no such chat."""
    if not C.valid_sid(sid):
        return None
    p = C.ws_session_path(sid)
    if not os.path.exists(p):
        return None
    val = C.load(p, None)
    return val if isinstance(val, dict) else None


def _meta_path(sid):
    # meta lives with the transcript, not in the working folder: chats bound
    # to the same agent share a working folder and would overwrite each
    # other's meta.json there.
    return os.path.join(C.chat_dir(sid), "meta.json")


def _summary(sid, s):
    settings = s.get("settings") if isinstance(s.get("settings"), dict) else {}
    return {"id": sid, "title": str(s.get("title") or ""),
            "project": s.get("project"), "folder": s.get("folder"),
            "pinned": bool(s.get("pinned")), "archived": bool(s.get("archived")),
            "temporary": bool(s.get("temporary")), "deleted": bool(s.get("deleted")),
            "model": str(settings.get("model") or "")}


def save_session(sid, obj):
    if not C.valid_sid(sid):
        raise ValueError("bad session id")
    if not isinstance(obj, dict):
        raise ValueError("session must be an object")
    with _session_lock(sid):
        C.ensure_workspace(sid)
        C.save(C.ws_session_path(sid), obj)
        # the sidebar reads this small file, not the whole transcript
        C.save(_meta_path(sid), _summary(sid, obj))
    return obj


def list_sessions():
    """Sidebar summary of every chat, newest first.

    Reads each chat's small meta.json. A chat saved before meta.json existed is
    read in full once, and its meta.json is written so the next listing is fast.
    A leftover meta.json without a session.json (deleted chat) is skipped, as
    is a meta older than the session it summarises."""
    out = []
    home = os.path.expanduser("~")
    for sid in list_workspace_ids():
        try:
            p = C.ws_session_path(sid)
            try:
                updated = int(os.path.getmtime(p) * 1000)
            except OSError:
                continue            # no transcript: deleted or never saved
            meta = C.load(_meta_path(sid), None)
            if not isinstance(meta, dict):
                meta = None
            if meta is not None:
                try:
                    if os.path.getmtime(_meta_path(sid)) * 1000 < updated - 1:
                        meta = None     # stale: session changed since meta was written
                except OSError:
                    meta = None
            if meta is None:
                s = load_session(sid)
                if not s:
                    continue
                meta = _summary(sid, s)
                try:
                    C.save(_meta_path(sid), meta)
                except OSError:
                    pass
            if meta.get("temporary") or meta.get("deleted"):
                continue
            wd = C.workspace_dir(sid)
            if wd == home or wd.startswith(home + os.sep):
                wd = "~" + wd[len(home):]
            out.append({"id": sid, "title": str(meta.get("title") or ""), "updated": updated,
                        "project": meta.get("project"), "folder": meta.get("folder"),
                        "pinned": bool(meta.get("pinned")), "archived": bool(meta.get("archived")),
                        "model": str(meta.get("model") or ""),
                        "workdir": wd})
        except Exception:
            continue                # one broken chat must not empty the sidebar
    out.sort(key=lambda x: -x["updated"])
    return out


def _library_dirs(sid):
    """This chat's library first, then the shared library. No sid means
    shared only — never every chat's library."""
    dirs = []
    if C.valid_sid(sid):
        dirs.append(C.ws_library_dir(sid))
    shared = C.shared_library_dir()
    if shared not in dirs:
        dirs.append(shared)
    return dirs


def _lib_updated(x):
    try:
        return int(float(x.get("updated") or 0))
    except (TypeError, ValueError):
        return 0


def library_list(sid=None):
    out = []
    seen = set()
    shared = C.shared_library_dir()
    for d in _library_dirs(sid):
        for fn in _listdir(d):
            if not fn.endswith(".json"):
                continue
            lid = fn[:-5]
            if not _AID_RE.match(lid) or lid in seen:
                continue
            p = os.path.join(d, fn)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            try:
                if os.path.getsize(p) > 4 * 1024 * 1024:
                    continue
            except OSError:
                continue
            x = C.load(p, {})
            if not isinstance(x, dict) or not x:
                continue
            seen.add(lid)
            out.append({"id": lid, "name": str(x.get("name") or "untitled"),
                        "size": len(str(x.get("text") or "").encode()),
                        "updated": _lib_updated(x),
                        "scope": "shared" if d == shared else "chat"})
    out.sort(key=lambda x: -x["updated"])
    return out


def library_load(sid, lid):
    lid = str(lid or "")
    if not _AID_RE.match(lid):
        return None
    for d in _library_dirs(sid):
        p = os.path.join(d, lid + ".json")
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        x = C.load(p, None)
        if isinstance(x, dict):
            x = dict(x)
            x["id"] = lid
            x["name"] = str(x.get("name") or "untitled")
            x["text"] = str(x.get("text") or "")
            x["updated"] = _lib_updated(x)
            return x
    return None


def library_save(sid, name, text):
    """Save a library file. With a chat id it lands in that chat's workspace
    library; without one it lands in the shared library every chat sees."""
    if sid and not C.valid_sid(sid):
        raise ValueError("bad session id")
    if not isinstance(text, str):
        raise ValueError("library text must be a string")
    try:
        max_kb = int(float(C.E("LIBRARY_MAX_KB", "1024")))
    except (TypeError, ValueError):
        max_kb = 1024
    max_kb = max(1, min(max_kb, 102400))
    if len(text.encode()) > max_kb * 1024:
        raise ValueError("file too large (LIBRARY_MAX_KB)")
    if sid:
        C.ensure_workspace(sid)
        d = C.ws_library_dir(sid)
    else:
        d = C.shared_library_dir()
    os.makedirs(d, exist_ok=True)
    for _ in range(20):
        i = uuid.uuid4().hex[:8]
        if not os.path.exists(os.path.join(d, i + ".json")):
            break
    C.save(os.path.join(d, i + ".json"),
           {"id": i, "name": str(name or "untitled")[:120], "text": text, "updated": C.ms()})
    return i


def library_delete(sid, lid):
    lid = str(lid or "")
    if not _AID_RE.match(lid):
        return False
    for d in _library_dirs(sid):
        p = os.path.join(d, lid + ".json")
        if os.path.lexists(p):
            try:
                os.remove(p)
                return True
            except OSError:
                return False
    return False


def _clean_ext(ext):
    ext = str(ext or "").lower()
    return ext if ext in _ATT_EXTS else ""


def attachment_path(sid, aid, ext):
    aid = str(aid or "")
    if not _AID_RE.match(aid):
        raise ValueError("bad attachment id")
    return os.path.join(C.ws_attachments_dir(sid), aid + _clean_ext(ext))


def _find_in_dir(d, aid):
    for fn in _listdir(d):
        stem, ext = os.path.splitext(fn)
        if stem == aid and ext.lower() in _ATT_EXTS:
            p = os.path.join(d, fn)
            if os.path.isfile(p) and not os.path.islink(p):
                return p
    return None


def attachment_find(aid):
    """Locate an attachment id in any workspace -> (sid, path) or (None, None).

    Global lookup, for serving an image by id. Reading attachment *content*
    for a chat goes through attachment_b64, which is scoped to that chat."""
    aid = str(aid or "")
    if not _AID_RE.match(aid):
        return None, None
    for sid in list_workspace_ids():
        p = _find_in_dir(C.ws_attachments_dir(sid), aid)
        if p:
            return sid, p
    p = _find_in_dir(_shared_attachments_dir(), aid)
    if p:
        return C.SHARED_WS, p
    return None, None


def attachment_b64(sid, aid, ext):
    """Base64 of an attachment belonging to this chat (or shared staging).
    Another chat's attachment is never returned."""
    import base64
    aid = str(aid or "")
    if not _AID_RE.match(aid):
        return ""
    dirs = []
    if C.valid_sid(sid):
        dirs.append(C.ws_attachments_dir(sid))
    dirs.append(_shared_attachments_dir())
    for d in dirs:
        p = _find_in_dir(d, aid)
        if not p:
            continue
        try:
            with open(p, "rb") as f:
                data = f.read(max(C.MAX_IMG, C.MAX_PDF) + 1)
            if len(data) > max(C.MAX_IMG, C.MAX_PDF):
                return ""
            return base64.b64encode(data).decode()
        except OSError:
            return ""
    return ""


def store_attachment(sid, name, raw, mime):
    """Save an uploaded file into the chat's workspace; return its metadata.

    Without a chat id the file waits in the shared area — the chat claims it
    as soon as it exists (see claim_attachments). The type is sniffed from
    the bytes, not trusted from the client."""
    if sid and not C.valid_sid(sid):
        raise ValueError("bad session id")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError("empty file")
    raw = bytes(raw)
    detected = PDF.magic(raw)
    if not detected:
        raise ValueError("unsupported file type — PDF, PNG, JPEG, GIF or WebP")
    mime = detected
    clean_name = os.path.basename(str(name or "file")).strip()[:200] or "file"
    clean_name = "".join(ch for ch in clean_name if ch >= " ")
    if mime == "application/pdf":
        if len(raw) > C.MAX_PDF:
            raise ValueError(f"PDF too large (max {C.MAX_PDF // 1048576} MB)")
        ext = ".pdf"
        try:
            txt, pages = PDF.pdf_text(raw)
        except Exception:
            txt, pages = "", 0
        meta = {"name": clean_name, "mime": mime, "ext": ext, "kind": "pdf",
                "size": len(raw), "pages": pages, "chars": len(txt),
                "text": txt[:500000]}
    else:
        if len(raw) > C.MAX_IMG:
            raise ValueError(f"image too large (max {C.MAX_IMG // 1048576} MB)")
        ext = C.IMG_TYPES[mime]
        meta = {"name": clean_name, "mime": mime, "ext": ext, "kind": "image",
                "size": len(raw)}
    if sid:
        C.ensure_workspace(sid)
        d = C.ws_attachments_dir(sid)
    else:
        d = _shared_attachments_dir()
    os.makedirs(d, exist_ok=True)
    for _ in range(20):
        aid = uuid.uuid4().hex[:12]
        path = os.path.join(d, aid + ext)
        try:
            with open(path, "xb") as f:
                f.write(raw)
            break
        except FileExistsError:
            continue
    else:
        raise ValueError("could not allocate an attachment id")
    meta["id"] = aid
    return meta


def claim_attachments(sid, files):
    """Move attachments that were uploaded before the chat existed into it.
    Only shared-staging files can be claimed; another chat's attachment is
    never moved."""
    if not C.valid_sid(sid):
        return []
    moved = []
    with _CLAIM_LOCK:
        for f in files or []:
            a = f.get("att") if isinstance(f, dict) else None
            if not isinstance(a, dict):
                continue
            aid = str(a.get("id") or "")
            if not _AID_RE.match(aid):
                continue
            src = _find_in_dir(_shared_attachments_dir(), aid)
            if not src:
                continue
            ext = os.path.splitext(src)[1].lower()
            C.ensure_workspace(sid)
            dst = os.path.join(C.ws_attachments_dir(sid), aid + ext)
            if os.path.exists(dst):
                continue
            if _move(src, dst, keep_both=True):
                moved.append(aid)
    return moved


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
INTERNAL = {"pieces", "artifacts", "attachments", "library", "session.json", "meta.json", ".sessions", ".soul"}

def workspace_files(sid):
    """Plain files sitting in the workspace — the script's output."""
    if not C.valid_sid(sid):
        return []
    root = C.workspace_dir(sid)
    out = []
    if not os.path.isdir(root):
        return out
    root_real = os.path.realpath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir == ".":
            rel_dir = ""
            dirnames[:] = [x for x in dirnames if x not in INTERNAL]
        # never descend through a symlinked directory out of the workspace
        dirnames[:] = sorted(
            x for x in dirnames
            if not os.path.islink(os.path.join(dirpath, x)))
        for fn in sorted(filenames):
            if len(out) >= 5000:
                return out
            rel = os.path.join(rel_dir, fn) if rel_dir else fn
            if rel in INTERNAL:
                continue
            p = os.path.join(dirpath, fn)
            try:
                real = os.path.realpath(p)
                if os.path.commonpath([real, root_real]) != root_real:
                    continue
                st = os.stat(p)
            except (OSError, ValueError):
                continue
            if not os.path.isfile(p):
                continue
            out.append({"path": rel.replace(os.sep, "/"), "name": fn,
                        "size": st.st_size, "updated": int(st.st_mtime * 1000)})
    out.sort(key=lambda x: x["path"])
    return out
