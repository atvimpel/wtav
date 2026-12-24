"""Run python scripts and shell commands inside the chat's workspace.

The model writes one script (and optionally a list of shell commands), the
harness runs them one after another with the chat's workspace folder as the
working directory, and gives back a single readable report:

    [1/2] python · analyze.py · exit 0 · 0.31s
    14 rows, 3 columns, no empty cells
    [2/2] shell · wc -l data.csv · exit 0 · 0.02s
    14 data.csv
    Files changed: summary.md

One section per step, with its exit code, how long it took and its output —
then the files that changed.  The model reads exactly this text, and the UI
draws exactly the same run, so the user and the model see one result and
never two different stories.

Because the workspace is the working directory, everything a script writes
lands next to the chat's files and shows up in the sidebar.

Before a script runs it is scanned for filesystem paths.  A script that only
touches paths inside the workspace runs straight away; one that mentions a
path outside it is paused and waits for the user to approve it in the UI.
With auto mode on nothing waits: the run happens and the report says so.

IMPORTANT — this is a guardrail, not a sandbox.  The scan is static: it
looks at the source, not at what the process actually does.  A script can
build a path at runtime (``os.path.join(base, name)``), read it from the
environment, download it, or escape with ``os.chdir``/symlinks, and the scan
will not see that.  Treat "auto-run" as "looks safe", not "is safe".  A real
boundary means running the script as an unprivileged user or inside a
container — that is deliberately out of scope here.
"""
import ast, json, os, re, signal, subprocess, sys, threading, time, uuid

from backend import config as C


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
PATH_CALLS = {
    "open", "io.open", "os.open", "os.remove", "os.unlink", "os.rmdir", "os.removedirs",
    "os.rename", "os.replace", "os.makedirs", "os.mkdir", "os.chdir", "os.stat",
    "os.listdir", "os.scandir", "os.walk", "os.remove", "os.truncate", "os.symlink",
    "os.link", "os.chmod", "os.chown", "os.utime", "os.mkdirs",
    "shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.copytree", "shutil.move",
    "shutil.rmtree", "shutil.unpack_archive", "shutil.make_archive",
    "glob.glob", "glob.iglob", "pathlib.Path", "Path",
    "zipfile.ZipFile", "tarfile.open", "tempfile.mkstemp", "tempfile.mkdtemp",
    "os.path.join", "os.path.abspath", "os.path.realpath", "os.path.expanduser",
    "os.path.exists", "os.path.isfile", "os.path.isdir", "os.path.getsize",
    "pandas.read_csv", "pandas.read_excel", "pandas.read_json", "pandas.read_parquet",
    "csv.reader", "csv.DictReader", "json.load",
}
ENV_CALLS = {"getenv", "environ", "environb", "putenv"}

MAX_COMMANDS = 20

STREAM_MAX_LINES = 5000


def _is_url(text):
    return "://" in text


def _strip_urls(text):
    out, i = [], 0
    while i < len(text):
        j = text.find("://", i)
        if j < 0:
            out.append(text[i:])
            break
        k = text.find(" ", j)
        if k < 0:
            k = len(text)
        out.append(text[i:j])
        i = k
    return "".join(out)


def _looks_like_path(token):
    """Absolute, home-relative or explicitly relative path token."""
    if not token or len(token) < 2:
        return False
    if token.startswith("~"):
        return True
    if token.startswith("./") or token.startswith("../"):
        return True
    if token.startswith("/") and not token.startswith("//"):
        return True
    if len(token) > 2 and token[1] == ":" and token[2] in "\\/":
        return True
    return False


def _resolve(token, workspace):
    """Absolute, normalised path for a path token."""
    p = os.path.expanduser(token)
    if not os.path.isabs(p):
        p = os.path.join(workspace, p)
    p = os.path.normpath(p)
    return p


def _inside(path, workspace):
    """True when path is the workspace itself or lives under it."""
    try:
        rp = os.path.realpath(path)
        rw = os.path.realpath(workspace)
    except OSError:
        return False
    return rp == rw or rp.startswith(rw + os.sep)


def _call_name(node):
    """Dotted name of a call target, e.g. 'os.path.join'."""
    f = node.func
    parts = []
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if isinstance(f, ast.Name):
        parts.append(f.id)
    return ".".join(reversed(parts))


def _literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _blank():
    """A fresh scan result."""
    return {"verdict": "auto", "inside": [], "outside": [], "env": False,
            "dynamic": [], "error": None}


def _note(res, token, workspace):
    """Sort one path token into "inside" or "outside" the workspace."""
    if not _looks_like_path(token):
        return
    p = _resolve(token, workspace)
    entry = f"{token}  →  {p}"
    if _inside(p, workspace):
        if entry not in res["inside"]:
            res["inside"].append(entry)
    else:
        if entry not in res["outside"]:
            res["outside"].append(entry)


def scan(code, workspace):
    """Look for filesystem paths a script would touch.

    Returns a dict:
        verdict   "auto" | "approve"
        inside    paths that stay in the workspace
        outside   paths that point somewhere else
        env       the script reads the process environment
        dynamic   path built at runtime (cannot be checked statically)
        error     syntax error message, when the code does not parse
    """
    res = _blank()
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        res["error"] = f"SyntaxError: {e.msg} (line {e.lineno})"
        res["verdict"] = "approve"
        return res

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _call_name(node)
            leaf = name.split(".")[-1]
            if leaf in ENV_CALLS or name in ENV_CALLS:
                res["env"] = True
            if name in PATH_CALLS or leaf in PATH_CALLS:
                for arg in list(node.args)[:1] + [k.value for k in node.keywords
                                                   if k.arg in ("file", "path", "name")]:
                    lit = _literal(arg)
                    if lit is not None:
                        _note(res, lit, workspace)
                    elif isinstance(arg, (ast.JoinedStr, ast.BinOp, ast.Call, ast.Name,
                                          ast.Attribute, ast.Subscript)):
                        res["dynamic"].append(name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = _strip_urls(node.value)
            for raw in text.split():
                raw = raw.strip("\"'`,;()[]{}")
                _note(res, raw, workspace)
        elif isinstance(node, ast.Attribute):
            if node.attr in ENV_CALLS and isinstance(node.value, ast.Name) and node.value.id == "os":
                res["env"] = True
        elif isinstance(node, ast.JoinedStr):
            res["dynamic"].append("f-string")

    res["dynamic"] = sorted(set(res["dynamic"]))
    if res["outside"] or res["env"]:
        res["verdict"] = "approve"
    return res


def scan_text(text, workspace):
    """Scan a line of text — a shell command — for filesystem paths."""
    res = _blank()
    for raw in _strip_urls(str(text or "")).split():
        _note(res, raw.strip("\"'`,;()[]{}"), workspace)
    if res["outside"]:
        res["verdict"] = "approve"
    return res


def scan_batch(code, commands, workspace):
    """Scan everything one call would run: the python source and the commands."""
    res = scan(code, workspace) if str(code or "").strip() else _blank()
    for cmd in parse_commands(commands):
        sub = scan_text(cmd, workspace)
        for key in ("inside", "outside"):
            for entry in sub[key]:
                if entry not in res[key]:
                    res[key].append(entry)
        res["env"] = res["env"] or sub["env"]
        if sub["error"] and not res["error"]:
            res["error"] = sub["error"]
    if res["outside"] or res["env"]:
        res["verdict"] = "approve"
    return res


def guard_summary(res):
    """Short human-readable reason for asking the user."""
    if res.get("error"):
        return f"the script could not be parsed ({res['error']})"
    bits = []
    if res.get("outside"):
        bits.append("touches paths outside the workspace: " + ", ".join(res["outside"][:4]))
    if res.get("env"):
        bits.append("reads the process environment (API keys and secrets live there)")
    return "; ".join(bits) or "the scan found nothing outside the workspace"


# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
def snapshot(root):
    """relpath -> (mtime_ns, size) for every file under root."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        if len(out) > 20000:
            break
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", ".ipynb_checkpoints")]
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out[os.path.relpath(p, root)] = (st.st_mtime_ns, st.st_size)
    return out


def diff(before, after):
    """Files that are new or changed between two snapshots."""
    out = []
    for rel, sig in after.items():
        if before.get(rel) != sig:
            out.append(rel.replace(os.sep, "/"))
    return sorted(out)


def safe_script_name(name):
    """Turn a requested file name into a plain file name inside the workspace."""
    name = os.path.basename(str(name or "").strip())
    name = "".join(ch for ch in name if ch.isalnum() or ch in "._-")
    if not name or name in (".py", ".", ".."):
        name = "script.py"
    if not name.endswith(".py"):
        name += ".py"
    return name[:80]


def parse_commands(raw):
    """The shell commands of one call.

    Accepts a JSON array or a newline separated list.  Blank lines and
    comments are dropped, and a line ending in a backslash is joined with
    the next one so a wrapped command still works.
    """
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()][:MAX_COMMANDS]
    s = str(raw or "").strip()
    if not s:
        return []
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                return [str(x).strip() for x in arr if str(x).strip()][:MAX_COMMANDS]
        except ValueError:
            pass
    out = []
    pending = ""
    for line in s.splitlines():
        line = line.strip()
        if not pending and (not line or line.startswith("#")):
            continue
        if line.endswith("\\"):
            pending += line[:-1].strip() + " "
            continue
        out.append((pending + line).strip())
        pending = ""
    if pending:
        out.append(pending.strip())
    return [x for x in out if x][:MAX_COMMANDS]


def _text(v):
    """Process output as text — a killed process gives bytes back."""
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return str(v)


def _clip(stream, limit):
    """Keep the tail of a stream when a limit is set."""
    if limit > 0 and len(stream) > limit:
        return stream[-limit:], True
    return stream, False


def _kill_tree(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


class Stopped(Exception):
    """A run step was stopped by the user pressing stop."""

def _emit(emit, event):
    """Pass one event to the caller's callback; a broken callback never breaks the run."""
    if emit is None:
        return
    try:
        emit(event)
    except Exception:
        pass


def _pump(stream, sink, emit, event, n):
    """Read one pipe line by line, keeping only the tail (a runaway print
    loop must not eat the server's memory); lines are emitted as they arrive."""
    kept = 0
    cap = max(65536, int(C.PY_OUTPUT_MAX or 0) * 2)
    try:
        for line in iter(stream.readline, ""):
            sink.append(line)
            kept += len(line)
            while kept > cap and len(sink) > 1:
                kept -= len(sink.pop(0))
            if emit is not None and len(sink) <= STREAM_MAX_LINES:
                _emit(emit, {"t": event, "n": n, "text": line})
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _run_step(kind, label, target, workspace, timeout, env, emit=None, n=0, stop_event=None,
              stdin_data=None):
    """Run one step, streaming its output line by line through emit as it arrives.
    Raises Stopped when the user pressed stop: the child is killed first,
    so stop does not wait for the step to finish. Was: proc.wait(timeout)
    blocked with no stop check, and StopRequested raised in a _pump thread
    was swallowed by _pump's except-pass, so stop during run_python did nothing.

    stdin_data, when given, is piped into ``python3 -`` — the source never touches
    disk, so a burner script cannot pile up in the workspace or anywhere else.
    """
    t0 = time.monotonic()
    _emit(emit, {"t": "py_step", "n": n, "kind": kind, "label": label, "status": "start"})
    out_lines, err_lines = [], []
    code_out = 0
    timed_out = False
    failed = ""
    try:
        if kind == "python" and stdin_data is not None:
            argv, shell = [sys.executable, "-u", "-"], False
        elif kind == "python":
            argv, shell = [sys.executable, "-u", target], False
        else:
            argv, shell = target, True
        proc = subprocess.Popen(argv, shell=shell, cwd=workspace, env=env,
                                stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", bufsize=1,
                                start_new_session=(os.name == "posix"))
        if stdin_data is not None and proc.stdin is not None:
            # written from its own thread: a big script would otherwise block the caller
            # before it starts reading output. closing stdin lets python run.
            def _feed(pipe=proc.stdin, data=stdin_data):
                try:
                    pipe.write(data)
                    pipe.flush()
                except Exception:
                    pass
                finally:
                    try:
                        pipe.close()
                    except Exception:
                        pass
            threading.Thread(target=_feed, daemon=True).start()
        readers = [
            threading.Thread(target=_pump, args=(proc.stdout, out_lines, emit, "py_stdout", n), daemon=True),
            threading.Thread(target=_pump, args=(proc.stderr, err_lines, emit, "py_stderr", n), daemon=True),
        ]
        for t in readers:
            t.start()
        try:
            deadline = time.monotonic() + max(1, timeout)
            while True:
                try:
                    code_out = proc.wait(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if stop_event is not None and stop_event.is_set():
                        _kill_tree(proc)
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            pass
                        raise Stopped("stopped by user")
                    if time.monotonic() >= deadline:
                        timed_out = True
                        code_out = 124
                        _kill_tree(proc)
                        proc.wait()
                        break
        except Stopped:
            raise
        for t in readers:
            t.join(timeout=2)
    except Stopped:
        raise
    except Exception as e:
        failed = f"[{kind} failed] {e}"
        code_out = 1
    secs = round(time.monotonic() - t0, 3)
    if failed:
        stdout, stderr = "".join(out_lines), failed
    else:
        stdout = "".join(out_lines)
        stderr = "".join(err_lines)
        if timed_out:
            stderr += f"\n[step timed out after {timeout}s]"
    stdout, cut_out = _clip(stdout, C.PY_OUTPUT_MAX)
    stderr, cut_err = _clip(stderr, C.PY_OUTPUT_MAX)
    step = {"kind": kind, "label": label, "exit_code": code_out, "secs": secs,
            "stdout": stdout, "stderr": stderr, "timed_out": timed_out,
            "truncated": cut_out or cut_err}
    _emit(emit, {"t": "py_step", "n": n, "kind": kind, "label": label, "status": "done",
                 "exit_code": code_out, "secs": secs, "timed_out": timed_out})
    return step


def format_report(res):
    """The readable result of a run: one section per step, then the files."""
    steps = res.get("steps") or []
    n = len(steps)
    files = res.get("files") or []
    head = f"Ran {n} step{'' if n == 1 else 's'} in the workspace {res.get('workspace') or ''}"
    if res.get("auto_approved"):
        head += " — auto mode, ran without asking"
    head += f". {len(files)} file{'' if len(files) == 1 else 's'} changed."
    lines = [head]
    for st in steps:
        lines.append("")
        lines.append(f"[{st.get('n')}/{n}] {st.get('kind')} · {st.get('label')} · "
                     f"exit {st.get('exit_code')} · {st.get('secs')}s")
        if st.get("timed_out"):
            lines.append("(timed out — the step was killed)")
        body = []
        out = (st.get("stdout") or "").rstrip("\n")
        err = (st.get("stderr") or "").rstrip("\n")
        if out:
            body.append(out)
        if err:
            body.append("[stderr]\n" + err)
        if st.get("truncated"):
            body.append("[output truncated to the last bytes]")
        if not body:
            body.append("(no output)")
        lines.extend(body)
    if files:
        lines.append("")
        lines.append("Files changed: " + ", ".join(files))
    report = "\n".join(lines)
    limit = C.PY_REPORT_MAX
    if limit > 0 and len(report) > limit:
        head_len = limit // 3
        tail_len = limit - head_len - 40
        report = (report[:head_len] + "\n\n[... report truncated ...]\n\n"
                  + report[-tail_len:])
    return report


def run_batch(workspace, code=None, filename=None, commands=None, timeout=None, on_event=None, stop_event=None):
    """Run a python script and/or shell commands in the workspace.

    The script runs first, then the commands, each as its own step.  Returns
    a dict with one entry per step, the files that changed and the readable
    report.

    on_event, when given, is called with one dict per live event while the
    run goes on:
        {"t": "py_step", "n", "kind", "label", "status": "start"}
        {"t": "py_stdout" | "py_stderr", "n", "text"}      one line of output
        {"t": "py_step", "n", ..., "status": "done", "exit_code", "secs", "timed_out"}
    It may be called from several threads at once, so it must be thread-safe.
    The returned result is the same with or without it.
    """
    try:
        timeout = int(float(timeout)) if timeout else int(C.PY_TIMEOUT)
    except (TypeError, ValueError, OverflowError):
        timeout = int(C.PY_TIMEOUT)
    timeout = max(1, min(timeout, 3600))
    os.makedirs(workspace, exist_ok=True)
    before = snapshot(workspace)
    cmds = parse_commands(commands)
    steps = []

    try:
        budget = int(float(C.E("PYTHON_BATCH_TIMEOUT", str(C.PY_TIMEOUT * 3))))
    except (TypeError, ValueError, OverflowError):
        budget = int(C.PY_TIMEOUT) * 3
    deadline = time.monotonic() + max(1, min(budget, 7200))

    # Model-run code gets the user's environment minus credentials: provider
    # keys live in the backend's env and a script has no business reading them.
    _secret = re.compile(r"(?i)(api[_-]?key|access[_-]?token|secret|password|passwd|"
                         r"private[_-]?key|auth[_-]?token|bearer)")
    env = {k: v for k, v in os.environ.items() if not _secret.search(k)}
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")

    def remaining():
        return deadline - time.monotonic()

    script_rel = ""
    code = str(code or "")
    if code.strip():
        if filename:
            script_rel = safe_script_name(filename)
        # the source goes straight into `python3 -` on stdin: no file is written anywhere,
        # so an agent's folder never fills with throwaway .py scripts. a script that asks
        # for __file__ is the one exception and gets a real file in scratch (outside the
        # workspace, in the data folder) that is removed again right after the run.
        script_path = None
        if "__file__" in code:
            scratch = None
            try:
                scratch = C.scratch_for(os.path.basename(os.path.normpath(workspace)))
                os.makedirs(scratch, exist_ok=True)
            except OSError:
                scratch = None
            if scratch:
                script_path = os.path.join(scratch, script_rel or ("run_%s.py" % uuid.uuid4().hex[:8]))
                try:
                    with open(script_path, "w", encoding="utf-8") as f:
                        f.write(code)
                except OSError:
                    script_path = None
        try:
            if stop_event is not None and stop_event.is_set():
                raise Stopped("stopped by user")
            steps.append(_run_step("python", script_rel or "inline script",
                                   script_path or "-", workspace, min(timeout, max(1, int(remaining()))),
                                   env, emit=on_event, n=len(steps) + 1, stop_event=stop_event,
                                   stdin_data=None if script_path else code))
        finally:
            if script_path:
                try:
                    os.remove(script_path)
                except OSError:
                    pass

    for cmd in cmds:
        left = int(remaining())
        if left <= 0:
            steps.append({"kind": "shell", "label": cmd, "exit_code": 124, "secs": 0.0,
                          "stdout": "", "stderr": "[the batch ran out of time — this step was skipped]",
                          "timed_out": True, "truncated": False})
            continue
        if stop_event is not None and stop_event.is_set():
            raise Stopped("stopped by user")
        steps.append(_run_step("shell", cmd, cmd, workspace, min(timeout, left), env,
                               emit=on_event, n=len(steps) + 1, stop_event=stop_event))

    after = snapshot(workspace)
    changed = diff(before, after)

    for i, st in enumerate(steps, 1):
        st["n"] = i
    res = {
        "workspace": workspace,
        "steps": steps,
        "files": changed,
        "script": script_rel,
        "exit_code": next((s["exit_code"] for s in steps if s["exit_code"] != 0), 0),
        "ok": all(s["exit_code"] == 0 for s in steps) if steps else True,
        "timed_out": any(s["timed_out"] for s in steps),
        "truncated": any(s["truncated"] for s in steps),
        "total_secs": round(sum(s["secs"] for s in steps), 3),
        "commands": cmds,
    }
    res["report"] = format_report(res)
    return res


def run_script(workspace, code, filename=None, timeout=None):
    """Run one python script and return the flat result.

    Kept for the notebook, which runs a single cell at a time.
    """
    res = run_batch(workspace, code=code, filename=filename, timeout=timeout)
    st = (res.get("steps") or [{}])[0]
    return {"stdout": st.get("stdout", ""), "stderr": st.get("stderr", ""),
            "exit_code": res.get("exit_code", 0), "timed_out": res.get("timed_out", False),
            "truncated": res.get("truncated", False), "files": res.get("files", []),
            "script": res.get("script", ""), "workspace": workspace,
            "steps": res.get("steps", []), "report": res.get("report", "")}

