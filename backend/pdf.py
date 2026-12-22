"""PDF text extraction — stdlib only, no dependencies.

Ported from the original monolithic server so the split package keeps the
same behaviour: parse a PDF's text streams, including simple ToUnicode
CMaps, and fall back to a built-in extractor for encrypted or odd files.
"""
import base64, binascii, re, zlib

from backend import config as C


# ---- PDF (stdlib parser) ---------------------------------------------------
class Ref:
    __slots__ = ("num",)
    def __init__(self, num): self.num = num
    def __repr__(self): return f"Ref({self.num})"
    def __eq__(self, o): return isinstance(o, Ref) and o.num == self.num
    def __hash__(self): return hash(("pdfref", self.num))

_PWS = b" \t\r\n\x00\x0c"
# compiled once and matched at an offset: slicing s[i:] copied the rest of the stream on every token
_NUM = re.compile(rb"[-+]?[0-9]*\.?[0-9]+")
_REF_TAIL = re.compile(rb"\s+(\d+)\s+R\b")
_KW = re.compile(rb"[A-Za-z'\"*]+")
_PDELIM = b"()<>[]{}/%"

def magic(raw):
    if raw[:8] == b"\x89PNG\r\n\x1a\n": return "image/png"
    if raw[:3] == b"\xff\xd8\xff": return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"): return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP": return "image/webp"
    if raw[:5] == b"%PDF-": return "application/pdf"
    return ""

def _pskip(s, i):
    n = len(s)
    while i < n:
        c = s[i:i+1]
        if c in _PWS: i += 1; continue
        if c == b"%":
            j = s.find(b"\n", i); i = n if j < 0 else j + 1; continue
        break
    return i

def _pparse(s, i=0):
    i = _pskip(s, i)
    if i >= len(s): return None, i
    c = s[i:i+1]
    if c == b"<":
        if s[i:i+2] == b"<<":
            d = {}; i += 2
            while True:
                i = _pskip(s, i)
                if i >= len(s): break
                if s[i:i+2] == b">>": return d, i + 2
                k, i = _pparse(s, i)
                i = _pskip(s, i)
                v, i = _pparse(s, i)
                if isinstance(k, bytes): d[k.decode("latin-1")] = v
            return d, i
        j = s.find(b">", i)
        h = re.sub(rb"[^0-9A-Fa-f]", b"", s[i + 1:j if j > 0 else len(s)])
        if len(h) % 2: h += b"0"
        try: return binascii.unhexlify(h), (j + 1 if j > 0 else len(s))
        except binascii.Error: return b"", i + 1
    if c == b"(":
        out = bytearray(); depth = 1; i += 1
        while i < len(s):
            ch = s[i:i+1]
            if ch == b"\\":
                nx = s[i + 1:i + 2]
                if nx in b"nrtbf": out.append({b"n": 10, b"r": 13, b"t": 9, b"b": 8, b"f": 12}[nx]); i += 2; continue
                if nx and nx.isdigit():
                    m = re.match(rb"[0-7]{1,3}", s[i + 1:i + 4]); out.append(int(m.group(), 8) & 0xFF); i += 1 + len(m.group()); continue
                if nx in (b"\n", b"\r"): i += 2; continue
                out.append(nx[0] if nx else 32); i += 2; continue
            if ch == b"(": depth += 1; out.append(40); i += 1; continue
            if ch == b")":
                depth -= 1; i += 1
                if depth == 0: return bytes(out), i
                out.append(41); continue
            out.append(s[i]); i += 1
        return bytes(out), i
    if c == b"/":
        j = i + 1; out = bytearray()
        while j < len(s) and s[j:j + 1] not in _PWS and s[j:j + 1] not in _PDELIM:
            if s[j:j + 1] == b"#" and j + 2 < len(s):
                try: out.append(int(s[j + 1:j + 3], 16)); j += 3; continue
                except ValueError: pass
            out.append(s[j]); j += 1
        return bytes(out), j
    if c == b"[":
        arr = []; i += 1
        while True:
            i = _pskip(s, i)
            if i >= len(s): break
            if s[i:i + 1] == b"]": return arr, i + 1
            v, i = _pparse(s, i); arr.append(v)
        return arr, i
    m = _NUM.match(s, i)
    if m:
        txt = m.group(); j = i + len(txt)
        m2 = _REF_TAIL.match(s, j)
        if m2: return Ref(int(float(txt))), m2.end()
        try: return int(txt), j
        except ValueError: return float(txt), j
    m = _KW.match(s, i)
    if m:
        kw = m.group()
        if kw == b"true": return True, i + len(kw)
        if kw == b"false": return False, i + len(kw)
        if kw == b"null": return None, i + len(kw)
        return kw, i + len(kw)
    return None, i + 1

def _pobjects(data):
    objs = {}
    for m in re.finditer(rb"(?<![0-9])(\d+)\s+(\d+)\s+obj\b", data):
        num = int(m.group(1)); start = m.end()
        end = data.find(b"endobj", start)
        objs[num] = data[start:end if end > 0 else len(data)]
    return objs

def _psplit(body):
    m = re.search(rb"\bstream[ \t]*\r?\n", body)
    if not m: return body, None
    d = body[:m.start()]; start = m.end()
    end = body.find(b"endstream", start)
    raw = body[start:end if end > 0 else len(body)]
    if raw.endswith(b"\r\n"): raw = raw[:-2]
    elif raw[-1:] in (b"\n", b"\r"): raw = raw[:-1]
    return d, raw

def _pdecode(od, raw):
    f = od.get("Filter")
    if f is None: return raw
    filts = f if isinstance(f, list) else [f]
    parms = od.get("DecodeParms") or od.get("DP")
    if not isinstance(parms, list): parms = [parms] * len(filts)
    data = raw
    for fl, pm in zip(filts, parms):
        if not isinstance(fl, bytes): fl = str(fl).encode()
        name = fl.decode("latin-1").lstrip("/")
        if name in ("FlateDecode", "Fl"):
            try: data = zlib.decompress(data)
            except zlib.error:
                try: data = zlib.decompressobj().decompress(data)
                except Exception: return b""
        elif name in ("ASCIIHexDecode", "AHx"):
            h = re.sub(rb"[^0-9A-Fa-f]", b"", data.split(b">")[0])
            if len(h) % 2: h += b"0"
            data = binascii.unhexlify(h)
        elif name in ("ASCII85Decode", "A85"):
            try: data = base64.a85decode(data, adobe=True)
            except Exception:
                try: data = base64.a85decode(re.sub(rb"\s", b"", data).rstrip(b"~>"), adobe=False)
                except Exception: return b""
        elif name in ("RunLengthDecode", "RL"):
            out = bytearray(); i = 0
            while i < len(data):
                l = data[i]; i += 1
                if l == 128: break
                if l < 128: out += data[i:i + l + 1]; i += l + 1
                else: out += data[i:i + 1] * (257 - l); i += 1
            data = bytes(out)
        else: return b""
    return data

def _utf16(hexs):
    try: return bytes.fromhex(hexs.decode()).decode("utf-16-be", "ignore")
    except Exception: return ""

def _pcmap(data):
    mp = {}; nb = 1
    cs = re.search(rb"begincodespacerange(.*?)endcodespacerange", data, re.S)
    if cs:
        m = re.search(rb"<([0-9A-Fa-f]+)>", cs.group(1))
        if m: nb = max(1, len(m.group(1)) // 2)
    for blk in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for m in re.finditer(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
            mp[int(m.group(1), 16)] = _utf16(m.group(2))
    for blk in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for m in re.finditer(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[([^\]]*)\])", blk, re.S):
            lo, hi = int(m.group(1), 16), int(m.group(2), 16)
            if hi < lo or hi - lo > 65535: continue
            if m.group(3):
                base = bytes.fromhex(m.group(3).decode())
                if len(base) >= 2:
                    tail = int.from_bytes(base[-2:], "big"); pre = base[:-2]
                    for k, code in enumerate(range(lo, hi + 1)):
                        mp[code] = pre.decode("utf-16-be", "ignore") + chr(tail + k)
            else:
                items = re.findall(rb"<([0-9A-Fa-f]+)>", m.group(4))
                for k, it in enumerate(items):
                    mp[lo + k] = _utf16(it)
    return mp, nb

def _pdecode_str(s, font):
    if not isinstance(s, bytes): return ""
    if font:
        mp, nb = font
        if mp:
            out = []
            if nb == 2:
                for i in range(0, len(s) - 1, 2):
                    code = (s[i] << 8) | s[i + 1]
                    out.append(mp.get(code, chr(code) if 32 <= code < 0xFFFD else ""))
            else:
                for b in s: out.append(mp.get(b, chr(b) if 32 <= b < 127 else ""))
            return "".join(out)
    if s[:2] in (b"\xfe\xff", b"\xff\xfe"): return s.decode("utf-16", "ignore")
    return s.decode("latin-1", "replace")

def _ptokens(content):
    toks = []; i = 0; n = len(content)
    while i < n:
        i = _pskip(content, i)
        if i >= n: break
        if content[i:i + 1] in b"])}": i += 1; continue
        v, i = _pparse(content, i)
        toks.append(v)
    return toks

_OPS = {b"Tj", b"TJ", b"'", b'"', b"Td", b"TD", b"T*", b"Tm", b"TL", b"Tf", b"BT", b"ET"}

def _ptext(toks, fonts):
    out = []; stack = []; font = None; y = None
    def started():
        # scan back from the end and stop at the first visible text, instead of joining all output
        for part in reversed(out):
            if part.strip(): return True
        return False
    for t in toks:
        if isinstance(t, bytes) and t in _OPS:
            if t == b"Tf":
                if len(stack) >= 2 and isinstance(stack[-2], bytes):
                    font = fonts.get(stack[-2].decode("latin-1"))
                stack = []
            elif t in (b"Tj", b"'"):
                out.append(_pdecode_str(stack[-1] if stack else b"", font))
                if t == b"'": out.append("\n")
                stack = []
            elif t == b'"':
                out.append(_pdecode_str(stack[-1] if stack else b"", font))
                if len(stack) >= 3 and isinstance(stack[-3], (int, float)) and stack[-3] < -100: out.append(" ")
                out.append("\n"); stack = []
            elif t == b"TJ":
                arr = stack[-1] if stack and isinstance(stack[-1], list) else []
                parts = []
                for el in arr:
                    if isinstance(el, bytes): parts.append(_pdecode_str(el, font))
                    elif isinstance(el, (int, float)) and el < -140: parts.append(" ")
                out.append("".join(parts)); stack = []
            elif t in (b"Td", b"TD"):
                ty = stack[-1] if len(stack) >= 2 and isinstance(stack[-1], (int, float)) else 0
                if ty and started(): out.append("\n")
                stack = []
            elif t == b"T*": out.append("\n"); stack = []
            elif t == b"Tm":
                if len(stack) >= 6 and isinstance(stack[-1], (int, float)):
                    if y is not None and abs(stack[-1] - y) > 0.5 and started(): out.append("\n")
                    y = stack[-1]
                stack = []
            else: stack = []
        else:
            stack.append(t)
            if len(stack) > 8: stack = stack[-8:]
    return "".join(out)

ACCENTS = {"´a": "á", "´e": "é", "´i": "í", "´o": "ó", "´u": "ú", "´y": "ý", "´c": "ć", "´n": "ń", "´s": "ś", "´z": "ź",
           "¨a": "ä", "¨e": "ë", "¨i": "ï", "¨o": "ö", "¨u": "ü", "¨y": "ÿ", "¨n": "ñ",
           "¨ı": "ï", "´ı": "í", "`ı": "ì", "^ı": "î",
           "`a": "à", "`e": "è", "`i": "ì", "`o": "ò", "`u": "ù",
           "^a": "â", "^e": "ê", "^i": "î", "^o": "ô", "^u": "û", "^c": "ĉ", "^g": "ĝ", "^h": "ĥ", "^j": "ĵ",
           "~a": "ã", "~n": "ñ", "~o": "õ",
           ",c": "ç", ",s": "ş", ",t": "ţ", "/o": "ø", "/O": "Ø", "<a": "ą", "<e": "ę", "<s": "ś"}

ACCENTS = {k: v for k, v in ACCENTS.items() if not k[0].isascii()}

def compose_accents(t):
    for k, v in ACCENTS.items():
        t = t.replace(k, v)
        if " " in t: t = t.replace(k[0] + " " + k[1], v)
    return t

def pdf_text(raw):
    """Extract text from a PDF. Returns (text, page_count)."""
    txt, pages = _pdf_text_builtin(raw)
    if txt.strip(): return txt, pages
    try:
        import io
        import pypdf
        r = pypdf.PdfReader(io.BytesIO(raw))
        pages = len(r.pages)
        txt = "\n\n".join((p.extract_text() or "") for p in r.pages[:C.MAX_PAGES])
        return compose_accents(txt.strip()), pages
    except Exception: pass
    return txt, pages

def _pdf_text_builtin(raw):
    try:
        objs = _pobjects(raw)
        parsed = {}; streams = {}
        for num, body in list(objs.items()):
            dpart, sraw = _psplit(body)
            d, _ = _pparse(dpart)
            parsed[num] = d if isinstance(d, dict) else {}
            streams[num] = sraw
        for num in list(parsed):
            od = parsed[num]; sraw = streams.get(num)
            if sraw is None: continue
            if od.get("Type") == b"ObjStm":
                data = _pdecode(od, sraw)
                try: N = int(od.get("N", 0)); first = int(od.get("First", 0))
                except (TypeError, ValueError): continue
                head = data[:first].split()
                for i in range(min(N, len(head) // 2)):
                    try: onum = int(head[2 * i]); off = int(head[2 * i + 1])
                    except (IndexError, ValueError): break
                    end = int(head[2 * i + 3]) + first if i + 1 < min(N, len(head) // 2) else len(data)
                    od2, _ = _pparse(data[first + off:end])
                    parsed[onum] = od2 if isinstance(od2, dict) else {}; streams[onum] = None
        def resolve(x, depth=0):
            if isinstance(x, Ref) and depth < 16: return resolve(parsed.get(x.num), depth + 1)
            return x
        def stream_bytes(x):
            if not isinstance(x, Ref): return b""
            raw2 = streams.get(x.num)
            if raw2 is None: return b""
            return _pdecode(parsed.get(x.num) or {}, raw2)
        catalog = next((d for d in parsed.values() if d.get("Type") == b"Catalog"), {})
        pages = []
        def walk(node, inherited):
            node = resolve(node)
            if not isinstance(node, dict): return
            res = resolve(node.get("Resources")) or inherited
            if node.get("Type") == b"Page":
                node = dict(node); node["__res__"] = res; pages.append(node); return
            for kid in node.get("Kids") or []: walk(kid, res)
        walk(catalog.get("Pages"), {})
        if not pages: pages = [dict(d, __res__=d.get("Resources")) for d in parsed.values() if d.get("Type") == b"Page"]
        out = []
        for pg in pages[:C.MAX_PAGES]:
            res = resolve(pg.get("__res__")) or {}
            fonts = {}
            for fname, fref in (resolve(res.get("Font")) or {}).items():
                fo = resolve(fref)
                if not isinstance(fo, dict): continue
                tu = fo.get("ToUnicode")
                if tu is None: continue
                td = stream_bytes(tu)
                if td:
                    mp, nb = _pcmap(td)
                    if mp: fonts[fname] = (mp, nb)
            cref = pg.get("Contents")
            items = cref if isinstance(cref, list) else [cref]
            datas = [cb for cb in (stream_bytes(x) for x in items) if cb]
            txt = "\n".join(_ptext(_ptokens(d), fonts) for d in datas)
            if txt.strip(): out.append(txt)
        text = "\n\n".join(out)
        text = re.sub(r"[ \t]+\n", "\n", text); text = re.sub(r"\n{3,}", "\n\n", text)
        return compose_accents(text.strip()), len(pages)
    except Exception as e:
        return "", 0

