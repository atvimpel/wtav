"""Headless browser rendering for the agent and the user.

``render_page_playwright`` drives a headless Chromium instance, captures a
screenshot, collects console messages and page errors, and returns a text
report.  The screenshot is saved as a JPEG where the caller asks (the
tools layer confines that to the chat's workspace) so the user can view
it in the side panel.

Local files are only rendered when the caller passes ``allow_local=True``
(the tools layer does that only for paths inside the workspace); remote
URLs must be public http/https unless FETCH_ALLOW_PRIVATE=1.
"""
import base64
import os
import threading

from backend import search as _search

# One Chromium per thread, reused across renders. Playwright's sync API is bound to the thread
# that started it, so a shared module-level browser would break under the server's threads.
_LOCAL = threading.local()


def _get_browser():
    state = getattr(_LOCAL, "state", None)
    if state and state.get("browser") is not None:
        return state["browser"]
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch(headless=True)
    except Exception:
        try:
            pw.stop()
        except Exception:
            pass
        raise
    _LOCAL.state = {"pw": pw, "browser": browser}
    return browser


def _drop_browser():
    """Forget the thread's browser after a crash, closing whatever is still open."""
    state = getattr(_LOCAL, "state", None)
    _LOCAL.state = None
    if not state:
        return
    try:
        state["browser"].close()
    except Exception:
        pass
    try:
        state["pw"].stop()
    except Exception:
        pass


def _clamp_int(value, default, lo, hi):
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


def _new_context(width, height):
    try:
        return _get_browser().new_context(viewport={"width": width, "height": height})
    except Exception:
        # the reused browser died (crash, or launch failed): start over once
        _drop_browser()
        return _get_browser().new_context(viewport={"width": width, "height": height})


def render_page_playwright(url=None, html=None, width=1280, height=800,
                           full_page=False, wait_ms=300, screenshot_path=None,
                           limit=20000, allow_local=False):
    u = (url or "").strip() if isinstance(url, str) else None
    if html is not None and not str(html).strip():
        html = None                     # html="" must not shadow a real url
    if html is None and not u:
        raise ValueError("render_page needs a url or html")
    width = _clamp_int(width, 1280, 200, 3840)
    height = _clamp_int(height, 800, 200, 2160)
    wait_ms = _clamp_int(wait_ms, 300, 0, 10000)
    limit = _clamp_int(limit, 20000, 0, 200000)
    console = []
    errors = []
    title = ""
    text = ""
    final_url = "about:blank"
    shot_ok = False
    if screenshot_path and os.path.exists(screenshot_path):
        try:
            os.unlink(screenshot_path)  # never report a stale screenshot as fresh
        except OSError:
            pass
    context = _new_context(width, height)
    try:
        page = context.new_page()

        def on_console(msg):
            if len(console) >= 100:
                return
            try:
                console.append({"type": msg.type, "text": str(msg.text)[:500]})
            except Exception:
                pass

        def on_pageerror(err):
            if len(errors) < 100:
                errors.append(str(err)[:500])

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        if html is not None:
            page.set_content(str(html), wait_until="domcontentloaded", timeout=25000)
            final_url = "inline-html"
        else:
            target = u
            scheme = target.split(":", 1)[0].lower() if ":" in target else ""
            if scheme in ("http", "https"):
                _search.validate_public_url(target)
                _search._playwright_guard(page, allow_file=allow_local)
            elif allow_local:
                if "://" not in target:
                    target = "file://" + os.path.abspath(os.path.expanduser(target))
                elif scheme != "file":
                    raise ValueError("url must start with http:// or https://")
                _search._playwright_guard(page, allow_file=True)
            else:
                raise ValueError(
                    "url must start with http:// or https:// "
                    "(local files can only be rendered from inside the workspace)")
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=25000)
            except Exception as e:
                if "target closed" in str(e).lower() or "browser has been closed" in str(e).lower():
                    _drop_browser()
                raise
            try:
                final_url = page.url or target
            except Exception:
                final_url = target
        try:
            page.wait_for_timeout(wait_ms)
        except Exception:
            pass
        try:
            title = (page.title() or "").strip()
        except Exception:
            title = ""
        try:
            text = page.inner_text("body") or ""
        except Exception:
            text = ""
        if not text.strip():
            try:
                text = _search.html_to_text(page.content() or "")
            except Exception:
                text = ""
        if screenshot_path:
            try:
                os.makedirs(os.path.dirname(screenshot_path) or ".", exist_ok=True)
                page.screenshot(path=screenshot_path, full_page=bool(full_page),
                                type="jpeg", quality=72)
                shot_ok = os.path.exists(screenshot_path)
            except Exception:
                shot_ok = False
    finally:
        # close this render's context only; the browser stays up for the next render
        try:
            context.close()
        except Exception:
            pass

    b64 = ""
    if shot_ok:
        try:
            with open(screenshot_path, "rb") as f:
                b64 = base64.b64encode(f.read(10 * 1024 * 1024)).decode("ascii")
        except Exception:
            b64 = ""
    return {"url": final_url, "title": title, "text": (text or "")[:limit],
            "console": console, "errors": errors,
            "screenshot_path": screenshot_path if shot_ok else "",
            "screenshot_b64": b64,
            "screenshot_ok": shot_ok,
            "viewport": {"width": width, "height": height},
            "backend": "playwright"}
