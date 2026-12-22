"""Web search + page fetching — stdlib only.

Backed by Brave, Tavily, SearXNG, DuckDuckGo or Wikipedia, chosen by
config or by what's available.  ``fetch_page`` returns readable text so
the model can quote what it actually read.

Performance rules (changed 2026-11-30, see CHANGES.md):
- Default fetch is urllib, not Playwright. Playwright only runs when
  FETCH_BACKEND=playwright, when a screenshot is requested, or when the
  urllib text looks like an empty JS shell (see fetch_page).
- HTTP timeouts are 10s by default (SEARCH_TIMEOUT / FETCH_TIMEOUT env),
  not 20-25s, and public-SearXNG fallback tries 3 hosts in parallel.
- fetch_page / web_search results are cached for 5 minutes in-process
  (SEARCH_CACHE_TTL). Same URL / query in one turn costs one fetch.
- fetch_pages(urls) fetches independent pages concurrently.
"""
import html as htmlmod, json, os, re, threading, time, urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from urllib.parse import urlencode, quote, parse_qs, urlparse

from backend import config as C

SEARCH_TIMEOUT = float(C.E("SEARCH_TIMEOUT", "10"))
FETCH_TIMEOUT = float(C.E("FETCH_TIMEOUT", "10"))
SEARCH_CACHE_TTL = float(C.E("SEARCH_CACHE_TTL", "300"))
HTTP_MAX_BYTES = int(float(C.E("HTTP_MAX_MB", "5")) * 1024 * 1024)
_FETCH_CACHE = {}
_FETCH_LOCK = threading.Lock()

def _cache_get(key):
    with _FETCH_LOCK:
        hit = _FETCH_CACHE.get(key)
        if hit and time.monotonic() - hit[0] < SEARCH_CACHE_TTL:
            return hit[1]
        if hit:
            del _FETCH_CACHE[key]
    return None

def _cache_put(key, val):
    with _FETCH_LOCK:
        if len(_FETCH_CACHE) > 200:
            _FETCH_CACHE.clear()
        _FETCH_CACHE[key] = (time.monotonic(), val)



def _http(url, headers=None, data=None, method="GET", timeout=None):
    """One request, verified TLS, no shared connections (safe to call from many threads)."""
    timeout = FETCH_TIMEOUT if timeout is None else timeout
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        # cap the body: an unbounded read of a huge page would sit in memory
        return r.read(HTTP_MAX_BYTES).decode("utf-8", "replace")

def _json(url, headers=None, data=None, method="GET", timeout=None):
    timeout = SEARCH_TIMEOUT if timeout is None else timeout
    body = json.dumps(data).encode() if data is not None else None
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36", "Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, body, h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def search_brave(q, n):
    k = C.E("BRAVE_SEARCH_API_KEY")
    if not k: return []
    u = "https://api.search.brave.com/res/v1/web/search?" + urlencode({"q": q, "count": max(1, min(n, 20))})
    d = _json(u, {"X-Subscription-Token": k, "Accept": "application/json"})
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("description", "")}
            for x in (d.get("web") or {}).get("results", [])]

def search_tavily(q, n):
    k = C.E("TAVILY_API_KEY")
    if not k: return []
    d = _json("https://api.tavily.com/search", data={"api_key": k, "query": q, "max_results": max(1, min(n, 20))}, method="POST")
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")} for x in d.get("results", [])]

def search_searxng(q, n):
    u = C.E("SEARXNG_URL")
    if not u: return []
    d = _json(u.rstrip("/") + "/search?" + urlencode({"q": q, "format": "json", "language": "en"}), timeout=SEARCH_TIMEOUT)
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")} for x in d.get("results", [])][:n]

def search_ddg(q, n):
    body = _http("https://html.duckduckgo.com/html/?q=" + quote(q), timeout=SEARCH_TIMEOUT)
    hits = []
    for m in re.finditer(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        url, title = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
        if url.startswith("//"): url = "https:" + url
        if "uddg=" in url:
            try: url = parse_qs(urlparse(url).query).get("uddg", [url])[0]
            except Exception: pass
        hits.append({"title": htmlmod.unescape(title).strip(), "url": htmlmod.unescape(url), "snippet": ""})
        if len(hits) >= n: break
    snips = [re.sub(r"<[^>]+>", "", s) for s in re.findall(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|td|div|span)>', body, re.S)]
    for i, h in enumerate(hits):
        if i < len(snips): h["snippet"] = htmlmod.unescape(snips[i]).strip()
    return hits

def search_wiki(q, n):
    d = _json("https://en.wikipedia.org/w/api.php?" + urlencode({"action": "query", "list": "search", "srsearch": q, "format": "json", "srlimit": max(1, min(n, 10))}))
    out = []
    for x in (d.get("query") or {}).get("search", []):
        title = x.get("title", "")
        out.append({"title": title, "url": "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_")), "snippet": re.sub(r"<[^>]+>", "", x.get("snippet", ""))})
    return out

PUBLIC_SEARXNG = ["https://searx.be", "https://search.sapti.me", "https://searx.thefloatinglab.world",
                   "https://searx.info", "https://searx.fmac.xyz", "https://ooglester.com"]

def _searxng_one(base, q, n):
    d = _json(base.rstrip("/") + "/search?" + urlencode({"q": q, "format": "json", "language": "en"}), timeout=8)
    out = []
    for x in (d.get("results") or [])[:n]:
        url = x.get("url", "")
        if url and url.startswith("http"):
            out.append({"title": x.get("title", ""), "url": url,
                        "snippet": x.get("content", "") or x.get("snippet", "")})
    return out

def search_searxng_public(q, n):
    ex = ThreadPoolExecutor(max_workers=3)
    try:
        futs = [ex.submit(_searxng_one, base, q, n) for base in PUBLIC_SEARXNG[:3]]
        for fut in as_completed(futs):
            try:
                hits = fut.result()
            except Exception:
                continue
            if hits:
                return hits
    finally:
        # don't wait for slow hosts once an answer is in hand
        ex.shutdown(wait=False, cancel_futures=True)
    return []

SEARCHERS = {"brave": search_brave, "tavily": search_tavily, "searxng": search_searxng, "ddg": search_ddg, "wiki": search_wiki}

def _configured_providers():
    return [k for k in ("brave", "tavily", "searxng", "ddg", "wiki")
            if (k != "brave" or C.E("BRAVE_SEARCH_API_KEY"))
            and (k != "tavily" or C.E("TAVILY_API_KEY"))
            and (k != "searxng" or C.E("SEARXNG_URL"))]


def _run_providers(keys, q, n):
    """Ask providers in parallel; return the first non-empty answer.

    The pool is shut down without waiting, so a slow provider can't hold up an answer
    that already arrived. Its thread finishes in the background and its result is dropped.
    """
    if not keys:
        return []
    ex = ThreadPoolExecutor(max_workers=len(keys))
    try:
        futs = {ex.submit(lambda k=k: [h for h in SEARCHERS[k](q, n) if h.get("url", "").startswith("http")]): k for k in keys}
        results = {}
        try:
            for fut in as_completed(futs, timeout=SEARCH_TIMEOUT + 2):
                k = futs[fut]
                try:
                    results[k] = fut.result()
                except Exception:
                    results[k] = []
                if results[k]:
                    return results[k]
        except TimeoutError:
            pass
        for k in keys:
            if results.get(k):
                return results[k]
        return []
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def web_search(query, n=6, provider=None):
    q = (query or "").strip()
    if not q: return []
    n = max(1, min(int(n or 6), 20))
    prov = (provider or C.E("SEARCH_PROVIDER", "auto")).lower()
    _ck = ("search", q, n, prov)
    _hit = _cache_get(_ck)
    if _hit is not None:
        return [dict(h) for h in _hit]
    if prov in SEARCHERS:
        keys = [prov]
    else:
        keys = _configured_providers()
    hits = _run_providers(keys, q, n)
    if not hits and prov == "auto" and "ddg" not in keys and "wiki" not in keys:
        try:
            hits = search_searxng_public(q, n)
        except Exception:
            hits = []
    if not hits:
        try:
            hits = search_wiki(q, n)
        except Exception:
            hits = []
    hits = hits[:n]
    if hits:
        _cache_put(_ck, hits)
    return hits


def html_to_text(body):
    body = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1>", " ", body)
    body = re.sub(r"(?is)<!--.*?-->", " ", body)
    body = re.sub(r"(?i)</?(p|div|br|li|tr|h[1-6]|section|article|blockquote|pre)[^>]*>", "\n", body)
    body = re.sub(r"<[^>]+>", " ", body)
    body = htmlmod.unescape(body)
    body = re.sub(r"[ \t\xa0]+", " ", body)
    body = re.sub(r"\n\s*\n\s*\n+", "\n\n", body)
    return body.strip()

def fetch_page(url, limit=8000):
    """Urllib first. Playwright only on explicit request, screenshot, or JS shell.

    Was: FETCH_BACKEND=auto tried Playwright first (Chromium launch +
    25s goto per page). Now: auto = urllib, and we only pay for Playwright
    when urllib returns almost nothing but the page claims to be HTML
    (a JS-rendered shell), or when the caller asked for it.
    """
    u = (url or "").strip()
    if not u:
        raise ValueError("url is required")
    if u.lower().startswith("file://") and C.E("FETCH_ALLOW_FILE", "0") != "1":
        raise ValueError("file:// URLs are off; set FETCH_ALLOW_FILE=1 to allow reading local files")
    backend = (os.environ.get("FETCH_BACKEND") or C.E("FETCH_BACKEND", "auto")).lower()
    _ck = ("fetch", u, limit, backend)
    _hit = _cache_get(_ck)
    if _hit is not None:
        return dict(_hit)
    if backend == "playwright":
        doc = fetch_page_playwright(u, limit=limit)
        _cache_put(_ck, doc)
        return doc
    doc = fetch_page_urllib(u, limit=limit)
    text = (doc.get("text") or "").strip()
    if backend == "auto" and len(text) < 200:
        try:
            doc2 = fetch_page_playwright(u, limit=limit)
            if len((doc2.get("text") or "").strip()) > len(text) + 200:
                doc = doc2
        except Exception:
            pass
    _cache_put(_ck, doc)
    return doc


def fetch_pages(urls, limit=8000, max_workers=4):
    """Fetch independent pages concurrently. Returns {url: doc-or-error-dict}."""
    urls = [str(u or "").strip() for u in (urls or []) if str(u or "").strip()]
    out = {}
    if not urls:
        return out
    if len(urls) == 1:
        try:
            out[urls[0]] = fetch_page(urls[0], limit=limit)
        except Exception as e:
            out[urls[0]] = {"url": urls[0], "title": "", "text": "", "backend": "error", "error": str(e)}
        return out
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(urls)))) as ex:
        futs = {ex.submit(fetch_page, u, limit): u for u in urls}
        for fut in as_completed(futs):
            u = futs[fut]
            try:
                out[u] = fut.result()
            except Exception as e:
                out[u] = {"url": u, "title": "", "text": "", "backend": "error", "error": str(e)}
    return out


def fetch_page_urllib(url, limit=8000):
    u = (url or "").strip()
    if u.startswith("file://"):
        path = urllib.request.url2pathname(urlparse(u).path)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            body = f.read()
    elif u.startswith(("http://", "https://")):
        body = _http(u, timeout=FETCH_TIMEOUT)
    else:
        raise ValueError("url must start with http://, https://, or file://")
    title = ""
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    if m: title = htmlmod.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
    if "<" in body[:2000] and ">" in body[:2000]:
        text = html_to_text(body)
    else:
        text = body
    if not title:
        m = re.search(r"(?m)^#\s+(.+)$", text)
        if m: title = m.group(1).strip()
    return {"url": u, "title": title, "text": text[:limit], "backend": "urllib"}


def fetch_page_playwright(url, limit=8000, screenshot_path=None, wait_until="domcontentloaded", timeout_ms=10000):
    u = (url or "").strip()
    if not u: raise ValueError("url is required")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context()
        page = context.new_page()
        try:
            page.goto(u, wait_until=wait_until, timeout=timeout_ms)
            try:
                page.wait_for_timeout(300)
            except Exception:
                pass
            title = (page.title() or "").strip()
            try:
                text = page.inner_text("body") or ""
            except Exception:
                text = ""
            if not text.strip():
                try:
                    text = page.content() or ""
                    text = html_to_text(text)
                except Exception:
                    text = text or ""
            if screenshot_path:
                try:
                    os.makedirs(os.path.dirname(screenshot_path) or ".", exist_ok=True)
                    page.screenshot(path=screenshot_path, full_page=True)
                except Exception:
                    pass
            return {"url": u, "title": title, "text": text[:limit], "backend": "playwright",
                    "screenshot": screenshot_path if screenshot_path and os.path.exists(screenshot_path) else ""}
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

