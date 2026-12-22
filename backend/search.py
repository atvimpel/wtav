"""Web search + page fetching — stdlib only.

Backed by Brave, Tavily, SearXNG, DuckDuckGo or Wikipedia, chosen by
config or by what's available.  ``fetch_page`` returns readable text so
the model can quote what it actually read.

Performance rules:
- Default fetch is urllib, not Playwright. Playwright only runs when
  FETCH_BACKEND=playwright, when a screenshot is requested, or when the
  urllib text looks like an empty JS shell (see fetch_page).
- HTTP timeouts are 10s by default (SEARCH_TIMEOUT / FETCH_TIMEOUT env).
- fetch_page / web_search results are cached for 5 minutes in-process
  (SEARCH_CACHE_TTL). Same URL / query in one turn costs one fetch.
- fetch_pages(urls) fetches independent pages concurrently.

Safety rules:
- Only http/https URLs are fetched. file:// needs FETCH_ALLOW_FILE=1.
- URLs resolving to private, loopback, link-local or reserved addresses
  are refused (including after redirects), so a prompt-injected page or
  tool call cannot reach cloud metadata or LAN services. Set
  FETCH_ALLOW_PRIVATE=1 to fetch your own localhost/LAN servers.
  A user-configured SEARXNG_URL is exempt: you pointed it there yourself.
"""
import copy, html as htmlmod, ipaddress, json, os, re, socket, threading, time
import urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from urllib.parse import urlencode, quote, parse_qs, urlparse

from backend import config as C


def _env_float(name, default, lo, hi):
    try:
        v = float(C.E(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


SEARCH_TIMEOUT = _env_float("SEARCH_TIMEOUT", 10, 1, 120)
FETCH_TIMEOUT = _env_float("FETCH_TIMEOUT", 10, 1, 120)
SEARCH_CACHE_TTL = _env_float("SEARCH_CACHE_TTL", 300, 0, 86400)
HTTP_MAX_BYTES = int(_env_float("HTTP_MAX_MB", 5, 0.1, 100) * 1024 * 1024)
_FETCH_CACHE = {}
_FETCH_LOCK = threading.Lock()
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"


def _cache_get(key):
    with _FETCH_LOCK:
        hit = _FETCH_CACHE.get(key)
        if hit and time.monotonic() - hit[0] < SEARCH_CACHE_TTL:
            return copy.deepcopy(hit[1])
        if hit:
            del _FETCH_CACHE[key]
    return None


def _cache_put(key, val):
    with _FETCH_LOCK:
        while len(_FETCH_CACHE) >= 200:
            _FETCH_CACHE.pop(next(iter(_FETCH_CACHE)))
        _FETCH_CACHE[key] = (time.monotonic(), copy.deepcopy(val))


# ---- URL safety -------------------------------------------------------------
def _host_is_private(host):
    host = (host or "").strip().strip("[]").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return not ip.is_global
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False            # let the fetch itself report DNS failure
    for info in infos:
        try:
            if not ipaddress.ip_address(info[4][0]).is_global:
                return True
        except ValueError:
            continue
    return False


def validate_public_url(url, allow_private=None):
    """Raise ValueError unless url is http/https to a public host."""
    u = (url or "").strip()
    p = urlparse(u)
    if p.scheme.lower() not in ("http", "https"):
        raise ValueError(f"url must start with http:// or https:// (got {p.scheme or 'no scheme'}://)")
    if not p.hostname:
        raise ValueError("url has no host")
    if allow_private is None:
        allow_private = C.E("FETCH_ALLOW_PRIVATE", "0") == "1"
    if not allow_private and _host_is_private(p.hostname):
        raise ValueError(
            f"refusing to fetch {p.hostname}: it resolves to a private/loopback address. "
            "Set FETCH_ALLOW_PRIVATE=1 if this is your own local server.")
    return u


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_private=False):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_public_url(newurl, allow_private=self.allow_private)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            # Never forward credentials to a different host.
            if urlparse(newurl).hostname != urlparse(req.full_url).hostname:
                for h in list(new.headers):
                    if h.lower() in ("authorization", "cookie", "x-subscription-token"):
                        del new.headers[h]
        return new


def _open(url, headers=None, data=None, method="GET", timeout=None, allow_private=False):
    validate_public_url(url, allow_private=allow_private)
    h = {"User-Agent": _UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    opener = urllib.request.build_opener(_SafeRedirect(allow_private))
    return opener.open(req, timeout=timeout)


def _read_capped(r, timeout):
    """Read at most HTTP_MAX_BYTES, with a total deadline (not per-recv)."""
    deadline = time.monotonic() + max(1.0, timeout) * 3
    chunks = []; total = 0
    while total <= HTTP_MAX_BYTES:
        if time.monotonic() > deadline:
            raise TimeoutError("response body took too long to arrive")
        chunk = r.read(min(65536, HTTP_MAX_BYTES + 1 - total))
        if not chunk:
            break
        chunks.append(chunk); total += len(chunk)
    return b"".join(chunks)[:HTTP_MAX_BYTES]


def _decode(body, content_type=""):
    m = re.search(r"charset=([\w.-]+)", content_type or "", re.I)
    if not m:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w.-]+)", body[:4096], re.I)
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    else:
        charset = m.group(1)
    try:
        return body.decode(charset, "replace")
    except (LookupError, ValueError):
        return body.decode("utf-8", "replace")


def _http_full(url, headers=None, data=None, method="GET", timeout=None, allow_private=False):
    timeout = FETCH_TIMEOUT if timeout is None else timeout
    with _open(url, headers, data, method, timeout, allow_private) as r:
        body = _read_capped(r, timeout)
        ctype = r.headers.get("Content-Type", "") if r.headers else ""
        return _decode(body, ctype), r.geturl(), ctype


def _http(url, headers=None, data=None, method="GET", timeout=None, allow_private=False):
    return _http_full(url, headers, data, method, timeout, allow_private)[0]


def _json(url, headers=None, data=None, method="GET", timeout=None, allow_private=False):
    timeout = SEARCH_TIMEOUT if timeout is None else timeout
    body = json.dumps(data).encode() if data is not None else None
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    with _open(url, h, body, method, timeout, allow_private) as r:
        raw = _read_capped(r, timeout)
    return json.loads(raw.decode("utf-8", "replace"))


def _hits(rows, title_k, url_k, snip_k):
    out = []
    for x in rows or []:
        if not isinstance(x, dict):
            continue
        out.append({"title": str(x.get(title_k) or ""), "url": str(x.get(url_k) or ""),
                    "snippet": str(x.get(snip_k) or "")})
    return out


def search_brave(q, n):
    k = C.E("BRAVE_SEARCH_API_KEY")
    if not k: return []
    u = "https://api.search.brave.com/res/v1/web/search?" + urlencode({"q": q, "count": max(1, min(n, 20))})
    d = _json(u, {"X-Subscription-Token": k, "Accept": "application/json"})
    if not isinstance(d, dict):
        return []
    return _hits((d.get("web") or {}).get("results"), "title", "url", "description")


def search_tavily(q, n):
    k = C.E("TAVILY_API_KEY")
    if not k: return []
    d = _json("https://api.tavily.com/search", data={"api_key": k, "query": q, "max_results": max(1, min(n, 20))}, method="POST")
    if not isinstance(d, dict):
        return []
    return _hits(d.get("results"), "title", "url", "content")


def search_searxng(q, n):
    u = C.E("SEARXNG_URL")
    if not u: return []
    # User-configured instance: may legitimately be on localhost/LAN.
    d = _json(u.rstrip("/") + "/search?" + urlencode({"q": q, "format": "json", "language": "en"}),
              timeout=SEARCH_TIMEOUT, allow_private=True)
    if not isinstance(d, dict):
        return []
    return _hits(d.get("results"), "title", "url", "content")[:n]


def search_ddg(q, n):
    body = _http("https://html.duckduckgo.com/html/?q=" + quote(q), timeout=SEARCH_TIMEOUT)
    anchors = []
    for m in re.finditer(r"<a\b([^>]*)>(.*?)</a>", body, re.S | re.I):
        attrs = m.group(1)
        cls = re.search(r'class\s*=\s*"([^"]*)"', attrs) or re.search(r"class\s*=\s*'([^']*)'", attrs)
        href = re.search(r'href\s*=\s*"([^"]*)"', attrs) or re.search(r"href\s*=\s*'([^']*)'", attrs)
        if cls and "result__a" in cls.group(1) and href:
            anchors.append((m.start(), m.end(), href.group(1), m.group(2)))
    hits = []
    for idx, (start, end, url, title) in enumerate(anchors[:n]):
        if url.startswith("//"): url = "https:" + url
        if "uddg=" in url:
            try: url = parse_qs(urlparse(url).query).get("uddg", [url])[0]
            except Exception: pass
        # The snippet belonging to this result is the first one before the
        # next result's anchor; zipping two independent lists misattributes
        # snippets when a result has none.
        seg_end = anchors[idx + 1][0] if idx + 1 < len(anchors) else len(body)
        sm = re.search(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|td|div|span)>',
                       body[end:seg_end], re.S)
        snippet = htmlmod.unescape(re.sub(r"<[^>]+>", "", sm.group(1))).strip() if sm else ""
        hits.append({"title": htmlmod.unescape(re.sub(r"<[^>]+>", "", title)).strip(),
                     "url": htmlmod.unescape(url), "snippet": snippet})
    return hits


def search_wiki(q, n):
    d = _json("https://en.wikipedia.org/w/api.php?" + urlencode(
        {"action": "query", "list": "search", "srsearch": q, "format": "json",
         "srlimit": max(1, min(n, 10))}))
    if not isinstance(d, dict):
        return []
    out = []
    for x in (d.get("query") or {}).get("search", []):
        if not isinstance(x, dict):
            continue
        title = str(x.get("title") or "")
        out.append({"title": title,
                    "url": "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_")),
                    "snippet": re.sub(r"<[^>]+>", "", str(x.get("snippet") or ""))})
    return out


PUBLIC_SEARXNG = ["https://searx.be", "https://search.sapti.me", "https://searx.thefloatinglab.world",
                   "https://searx.info", "https://searx.fmac.xyz", "https://ooglester.com"]


def _searxng_one(base, q, n):
    d = _json(base.rstrip("/") + "/search?" + urlencode({"q": q, "format": "json", "language": "en"}), timeout=8)
    if not isinstance(d, dict):
        return []
    out = []
    for x in (d.get("results") or [])[:n]:
        if not isinstance(x, dict):
            continue
        url = str(x.get("url") or "")
        if url.startswith(("http://", "https://")):
            out.append({"title": str(x.get("title") or ""), "url": url,
                        "snippet": str(x.get("content") or x.get("snippet") or "")})
    return out


def search_searxng_public(q, n):
    ex = ThreadPoolExecutor(max_workers=3)
    try:
        futs = [ex.submit(_searxng_one, base, q, n) for base in PUBLIC_SEARXNG[:3]]
        for fut in as_completed(futs, timeout=SEARCH_TIMEOUT + 2):
            try:
                hits = fut.result()
            except Exception:
                continue
            if hits:
                return hits
    except TimeoutError:
        pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return []


SEARCHERS = {"brave": search_brave, "tavily": search_tavily, "searxng": search_searxng,
             "ddg": search_ddg, "wiki": search_wiki}
# Keyed/configured providers first, free fallbacks after. Racing every
# provider at once meant fast Wikipedia usually beat the paid provider the
# user configured, and leaked the query to all of them.
_TIERS = (("brave", "tavily", "searxng"), ("ddg", "wiki"))


def _configured(keys):
    return [k for k in keys
            if (k != "brave" or C.E("BRAVE_SEARCH_API_KEY"))
            and (k != "tavily" or C.E("TAVILY_API_KEY"))
            and (k != "searxng" or C.E("SEARXNG_URL"))]


def _run_tier(keys, q, n):
    """Race one tier, respecting priority: a hit from a lower-priority
    provider wins only after higher-priority ones have answered empty,
    or after a short grace period so a slow provider cannot stall search."""
    if not keys:
        return []
    from concurrent.futures import wait, FIRST_COMPLETED
    ex = ThreadPoolExecutor(max_workers=len(keys))
    try:
        futs = {ex.submit(lambda k=k: [h for h in SEARCHERS[k](q, n)
                                       if h.get("url", "").startswith(("http://", "https://"))]): k
                for k in keys}
        results = {}
        pending = set(futs)
        deadline = time.monotonic() + SEARCH_TIMEOUT + 2
        first_hit_at = None
        while pending:
            timeout = max(0.0, deadline - time.monotonic())
            if first_hit_at is not None:
                timeout = min(timeout, max(0.0, first_hit_at + 2.0 - time.monotonic()))
            if timeout <= 0:
                break
            done, pending = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
            if not done:
                break
            for fut in done:
                k = futs[fut]
                try:
                    results[k] = fut.result()
                except Exception:
                    results[k] = []
                if results[k] and first_hit_at is None:
                    first_hit_at = time.monotonic()
            for key in keys:
                if key not in results:
                    break
                if results[key]:
                    return results[key]
        for k in keys:
            if results.get(k):
                return results[k]
        return []
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def web_search(query, n=6, provider=None):
    q = (query or "").strip() if isinstance(query, str) else ""
    if not q: return []
    try:
        n = int(n or 6)
    except (TypeError, ValueError):
        n = 6
    n = max(1, min(n, 20))
    prov = str(provider or C.E("SEARCH_PROVIDER", "auto") or "auto").strip().lower()
    if prov != "auto" and prov not in SEARCHERS:
        raise ValueError(f"unknown search provider {prov!r}; use auto, " + ", ".join(SEARCHERS))
    _ck = ("search", q, n, prov)
    _hit = _cache_get(_ck)
    if _hit is not None:
        return _hit
    if prov in SEARCHERS:
        hits = _run_tier([prov], q, n)
    else:
        hits = []
        keyed = _configured(_TIERS[0])
        for tier in _TIERS:
            hits = _run_tier(_configured(tier), q, n)
            if hits:
                break
        if not hits and not keyed:
            # No configured provider and the free ones came up empty:
            # public SearXNG instances are the last resort.
            try:
                hits = search_searxng_public(q, n)
            except Exception:
                hits = []
    hits = hits[:n]
    if hits:
        _cache_put(_ck, hits)
    return copy.deepcopy(hits)


def html_to_text(body):
    body = str(body or "")
    pres = []

    def keep_pre(m):
        pres.append(re.sub(r"<[^>]+>", "", m.group(1)))
        return f"\n\x00PRE{len(pres) - 1}\x00\n"

    body = re.sub(r"(?is)<pre\b[^>]*>(.*?)</pre>", keep_pre, body)
    body = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1>", " ", body)
    body = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*$", " ", body)   # unclosed
    body = re.sub(r"(?is)<!--.*?-->", " ", body)
    body = re.sub(r"(?i)</?(p|div|br|li|tr|h[1-6]|section|article|blockquote)[^>]*>", "\n", body)
    body = re.sub(r"<[^>]+>", " ", body)
    body = htmlmod.unescape(body)
    body = re.sub(r"[ \t\xa0]+", " ", body)
    body = re.sub(r"\n\s*\n\s*\n+", "\n\n", body)
    for i, pre in enumerate(pres):
        body = body.replace(f"\x00PRE{i}\x00", htmlmod.unescape(pre).strip("\n"))
    return body.strip()


def _clamp_limit(limit):
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 8000
    return max(0, min(limit, 200000))


def fetch_page(url, limit=8000):
    """Urllib first. Playwright only on explicit request, screenshot, or JS shell."""
    u = (url or "").strip() if isinstance(url, str) else ""
    if not u:
        raise ValueError("url is required")
    limit = _clamp_limit(limit)
    scheme = urlparse(u).scheme.lower()
    if scheme == "file":
        if C.E("FETCH_ALLOW_FILE", "0") != "1":
            raise ValueError("file:// URLs are off; set FETCH_ALLOW_FILE=1 to allow reading local files")
    elif scheme in ("http", "https"):
        validate_public_url(u)
    else:
        raise ValueError("url must start with http:// or https://")
    backend = (os.environ.get("FETCH_BACKEND") or C.E("FETCH_BACKEND", "auto") or "auto").lower()
    _ck = ("fetch", u, limit, backend)
    _hit = _cache_get(_ck)
    if _hit is not None:
        return _hit
    if backend == "playwright":
        doc = fetch_page_playwright(u, limit=limit)
        if (doc.get("text") or "").strip():
            _cache_put(_ck, doc)
        return doc
    doc = None
    http_error = None
    try:
        doc = fetch_page_urllib(u, limit=limit)
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403, 429, 503) or backend != "auto":
            raise
        http_error = e
        doc = {"url": u, "title": "", "text": "", "backend": "urllib"}
    text = (doc.get("text") or "").strip()
    if backend == "auto" and scheme in ("http", "https") and len(text) < 200:
        try:
            doc2 = fetch_page_playwright(u, limit=limit)
            if len((doc2.get("text") or "").strip()) > len(text) + 200:
                doc = doc2
        except Exception:
            if http_error is not None:
                raise http_error
            if not text:
                raise
    if (doc.get("text") or "").strip():
        _cache_put(_ck, doc)
    return copy.deepcopy(doc)


def fetch_pages(urls, limit=8000, max_workers=4, timeout=60):
    """Fetch independent pages concurrently. Returns {url: doc-or-error-dict},
    in input order. Duplicate URLs are fetched once."""
    if isinstance(urls, (str, bytes)) or urls is None:
        raise ValueError("urls must be a list of URLs, not a single string")
    seen = []
    for u in urls:
        u = str(u or "").strip()
        if u and u not in seen:
            seen.append(u)
    if not seen:
        return {}
    results = {}
    ex = ThreadPoolExecutor(max_workers=max(1, min(int(max_workers or 4), len(seen))))
    try:
        futs = {ex.submit(fetch_page, u, limit): u for u in seen}
        try:
            for fut in as_completed(futs, timeout=timeout):
                u = futs[fut]
                try:
                    results[u] = fut.result()
                except Exception as e:
                    results[u] = {"url": u, "title": "", "text": "", "backend": "error", "error": str(e)}
        except TimeoutError:
            pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    for u in seen:
        results.setdefault(u, {"url": u, "title": "", "text": "", "backend": "error",
                               "error": f"timed out after {timeout}s"})
    return {u: results[u] for u in seen}


_BINARY_TYPES = ("image/", "audio/", "video/", "application/pdf", "application/zip",
                 "application/octet-stream", "application/x-", "font/")


def fetch_page_urllib(url, limit=8000):
    u = (url or "").strip()
    limit = _clamp_limit(limit)
    if urlparse(u).scheme.lower() == "file":
        if C.E("FETCH_ALLOW_FILE", "0") != "1":
            raise ValueError("file:// URLs are off; set FETCH_ALLOW_FILE=1 to allow reading local files")
        path = urllib.request.url2pathname(urlparse(u).path)
        with open(path, "rb") as f:
            body = _decode(f.read(HTTP_MAX_BYTES))
        final = u
    else:
        body, final, ctype = _http_full(u, timeout=FETCH_TIMEOUT)
        if ctype and ctype.lower().startswith(_BINARY_TYPES):
            raise ValueError(f"{u} is {ctype.split(';')[0]}, not a web page; "
                             "download it and read it with the file tools instead")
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
    return {"url": final, "title": title, "text": text[:limit], "backend": "urllib"}


def _playwright_guard(page, allow_private=False, allow_file=False):
    """Block navigation/subresources to private hosts inside the browser."""
    def handler(route):
        try:
            scheme = urlparse(route.request.url).scheme.lower()
            if scheme in ("http", "https"):
                validate_public_url(route.request.url, allow_private=allow_private)
            elif scheme == "file" and not allow_file:
                raise ValueError("file blocked")
            elif scheme not in ("http", "https", "file", "data", "blob", "about"):
                raise ValueError("scheme blocked")
            route.continue_()
        except Exception:
            try:
                route.abort()
            except Exception:
                pass
    try:
        page.route("**/*", handler)
    except Exception:
        pass


def fetch_page_playwright(url, limit=8000, screenshot_path=None, wait_until="domcontentloaded", timeout_ms=10000):
    u = (url or "").strip()
    if not u: raise ValueError("url is required")
    limit = _clamp_limit(limit)
    scheme = urlparse(u).scheme.lower()
    allow_file = scheme == "file" and C.E("FETCH_ALLOW_FILE", "0") == "1"
    if scheme == "file" and not allow_file:
        raise ValueError("file:// URLs are off; set FETCH_ALLOW_FILE=1 to allow reading local files")
    if scheme in ("http", "https"):
        validate_public_url(u)
    elif scheme != "file":
        raise ValueError("url must start with http:// or https://")
    from playwright.sync_api import sync_playwright
    shot_ok = False
    if screenshot_path and os.path.exists(screenshot_path):
        try:
            os.unlink(screenshot_path)      # never report a stale screenshot as fresh
        except OSError:
            pass
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            try:
                page = context.new_page()
                _playwright_guard(page, allow_file=allow_file)
                page.goto(u, wait_until=wait_until, timeout=timeout_ms)
                try:
                    page.wait_for_timeout(300)
                except Exception:
                    pass
                try:
                    title = (page.title() or "").strip()
                except Exception:
                    title = ""
                try:
                    final = page.url or u
                except Exception:
                    final = u
                try:
                    text = page.inner_text("body") or ""
                except Exception:
                    text = ""
                if not text.strip():
                    try:
                        text = html_to_text(page.content() or "")
                    except Exception:
                        text = text or ""
                if screenshot_path:
                    try:
                        os.makedirs(os.path.dirname(screenshot_path) or ".", exist_ok=True)
                        page.screenshot(path=screenshot_path, full_page=True)
                        shot_ok = os.path.exists(screenshot_path)
                    except Exception:
                        shot_ok = False
                return {"url": final, "title": title, "text": text[:limit], "backend": "playwright",
                        "screenshot": screenshot_path if shot_ok else ""}
            finally:
                try:
                    context.close()
                except Exception:
                    pass
        finally:
            try:
                browser.close()
            except Exception:
                pass
