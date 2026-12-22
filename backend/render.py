"""Headless browser rendering for the agent and the user.

``render_page`` drives a headless Chromium instance, captures a screenshot,
collects console messages and page errors, and returns a text report.  The
screenshot is saved as a JPEG in the chat's workspace so the user can view it
in the side panel.
"""
import base64
import os
import threading

from backend import config as C

# One Chromium per thread, reused across renders. Playwright's sync API is bound to the thread
# that started it, so a shared module-level browser would break under the server's threads.
_LOCAL = threading.local()


def _get_browser():
    state = getattr(_LOCAL, "state", None)
    if state and state.get("browser") is not None:
        return state["browser"]
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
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


def _new_context(width, height):
    try:
        return _get_browser().new_context(viewport={"width": int(width), "height": int(height)})
    except Exception:
        # the reused browser died (crash, or launch failed): start over once
        _drop_browser()
        return _get_browser().new_context(viewport={"width": int(width), "height": int(height)})


def render_page_playwright(url=None, html=None, width=1280, height=800,
                          full_page=False, wait_ms=300, screenshot_path=None,
                          limit=20000):
    u = (url or "").strip() if url else None
    console = []
    errors = []
    title = ""
    text = ""
    final_url = "about:blank"
    context = _new_context(width, height)
    try:
        page = context.new_page()

        def on_console(msg):
            try:
                console.append({"type": msg.type, "text": msg.text})
            except Exception:
                pass

        def on_pageerror(err):
            try:
                errors.append(str(err))
            except Exception:
                pass

        page.on("console", on_console)
        page.on("pageerror", on_pageerror)
        if html is not None:
            page.set_content(str(html), wait_until="domcontentloaded", timeout=25000)
            final_url = "inline-html"
        elif u:
            target = u
            if "://" not in target:
                target = "file://" + os.path.abspath(os.path.expanduser(target))
            page.goto(target, wait_until="domcontentloaded", timeout=25000)
            final_url = target
        try:
            page.wait_for_timeout(int(wait_ms))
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
                text = page.content() or ""
            except Exception:
                text = ""
        if screenshot_path:
            try:
                os.makedirs(os.path.dirname(screenshot_path) or ".", exist_ok=True)
                page.screenshot(path=screenshot_path, full_page=bool(full_page),
                                type="jpeg", quality=72)
            except Exception:
                pass
    finally:
        # close this render's context only; the browser stays up for the next render
        try:
            context.close()
        except Exception:
            pass

    b64 = ""
    if screenshot_path and os.path.exists(screenshot_path):
        try:
            with open(screenshot_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
        except Exception:
            b64 = ""
    return {"url": final_url, "title": title, "text": (text or "")[:limit],
            "console": console, "errors": errors,
            "screenshot_path": screenshot_path if (screenshot_path and os.path.exists(screenshot_path)) else "",
            "screenshot_b64": b64,
            "viewport": {"width": int(width), "height": int(height)},
            "backend": "playwright"}
