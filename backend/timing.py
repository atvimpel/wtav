"""Per-reply timing, printed to the backend's terminal (stderr), one line per reply.

first output = the first streamed token (or reasoning token) from the model.

For each reply it records:
  first_event_s  seconds from the prompt until the first thing reached the client
                 (status pings are skipped, so this is the first real output)
  total_s        seconds from the prompt until the reply finished
  steps          one entry per model call: how long the model took (model_s) and how long
                 the tools and bookkeeping took before the next model call (tools_s)
  model_total_s  sum of model_s;  tools_total_s  sum of tools_s

Reading the numbers: if model_total_s is most of total_s, the model is the bottleneck
(fewer tokens, a faster model, less reasoning). If tools_total_s is large, the tools
or the harness around them are. If first_event_s is large, the wait is before the model
starts (prompt building, context compaction, connecting).
"""
import sys, threading, time


def _key(sid):
    return str(sid or "")


class Trace:
    def __init__(self, sid):
        self.sid = _key(sid)
        self.t0 = time.monotonic()
        self.first = None
        self.steps = []
        self._last_end = None
        self._done = False
        self._in_model = 0
        self._pending_finish = False
        self._lock = threading.Lock()

    def on_event(self, o):
        """Call from the reply's emit(). Marks the first output and finishes on 'done'."""
        t = o.get("t") if isinstance(o, dict) else None
        if t is None:
            return
        with self._lock:
            if self._done:
                return
            if self.first is None and t in ("delta", "reasoning"):
                self.first = time.monotonic() - self.t0
        if t == "done":
            self.finish()

    def model(self, fn, *a, **k):
        """Run one model call and record how long it took and what came before it."""
        with self._lock:
            if self._done:
                recording = False
            else:
                recording = True
                self._in_model += 1
        if not recording:
            return fn(*a, **k)
        start = time.monotonic()
        with self._lock:
            tools_s = round(start - self._last_end, 3) if self._last_end is not None else 0.0
        try:
            return fn(*a, **k)
        finally:
            end = time.monotonic()
            finish_now = False
            with self._lock:
                if len(self.steps) < 200:
                    self.steps.append({"model_s": round(end - start, 3), "tools_s": tools_s})
                self._last_end = end
                self._in_model -= 1
                if self._pending_finish and self._in_model == 0:
                    self._pending_finish = False
                    finish_now = True
            if finish_now:
                self.finish()

    def finish(self):
        with self._lock:
            if self._done:
                return
            if self._in_model:
                # a 'done' event inside the model call: print after the
                # step is recorded, not before
                self._pending_finish = True
                return
            self._done = True
            steps = list(self.steps)
            first = self.first
            total = round(time.monotonic() - self.t0, 3)
        with _ACTIVE_LOCK:
            if _ACTIVE.get(self.sid) is self:
                _ACTIVE.pop(self.sid, None)
        model_total = round(sum(s["model_s"] for s in steps), 3)
        tools_total = round(sum(s["tools_s"] for s in steps), 3)
        desc = " | ".join(f"model {x['model_s']}s, tools {x['tools_s']}s" for x in steps) or "no model calls"
        try:
            print(f"[timing] first output {first or 0.0:.2f}s \u00b7 total {total}s \u00b7 model {model_total}s \u00b7 "
                  f"tools {tools_total}s \u00b7 {len(steps)} step(s): {desc}", file=sys.stderr, flush=True)
        except Exception:
            pass


_ACTIVE = {}
_ACTIVE_LOCK = threading.Lock()


def start(sid):
    """Begin timing a reply. The trace is also kept by conversation id so end() can finish it."""
    tr = Trace(sid)
    with _ACTIVE_LOCK:
        if len(_ACTIVE) > 1024:
            _ACTIVE.clear()
        _ACTIVE[tr.sid] = tr
    return tr


def end(sid):
    """Finish the conversation's reply trace, if it has not already finished on its own.
    Called when the reply's run ends, so every reply is written even when no 'done' event fired."""
    with _ACTIVE_LOCK:
        tr = _ACTIVE.pop(_key(sid), None)
    if tr is not None:
        tr.finish()
