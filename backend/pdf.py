"""PDF text extraction — stdlib only, no dependencies.

Parse a PDF's text streams, including simple ToUnicode CMaps, WinAnsi and
Differences encodings, Flate/LZW/ASCII85/ASCIIHex/RunLength streams with
predictors, and Form XObjects. If the built-in extractor finds little or
nothing (encrypted or odd files), fall back to pypdf when it is installed
and keep whichever result has more text.

Extraction is per page: one bad page, font or stream loses that page, not
the whole document.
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


class Name(bytes):
    """A PDF name object (/F1). Distinct from a string with the same bytes."""


class Kw(bytes):
    """A PDF keyword/operator (Tj, BT, ...). Distinct from a string."""


_PWS = b" \t\r\n\x00\x0c"
# compiled once and matched at an offset: slicing s[i:] copied the rest of the stream on every token
_NUM = re.compile(rb"[-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)")
_REF_TAIL = re.compile(rb"\s+(\d+)\s+R\b")
_KW = re.compile(rb"[A-Za-z'\"*][A-Za-z0-9'\"*]*")
_PDELIM = b"()<>[]{}/%"
_MAX_STREAM = 32 * 1024 * 1024     # decompressed cap: a crafted PDF must not OOM the app
_MAX_DEPTH = 64


def magic(raw):
    if not raw:
        return ""
    if raw[:8] == b"\x89PNG\r\n\x1a\n": return "image/png"
    if raw[:3] == b"\xff\xd8\xff": return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"): return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP": return "image/webp"
    if b"%PDF-" in raw[:1024]: return "application/pdf"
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


def _pparse(s, i=0, depth=0):
    i = _pskip(s, i)
    if i >= len(s) or depth > _MAX_DEPTH: return None, i
    c = s[i:i+1]
    if c == b"<":
        if s[i:i+2] == b"<<":
            d = {}; i += 2
            while True:
                i = _pskip(s, i)
                if i >= len(s): break
                if s[i:i+2] == b">>": return d, i + 2
                before = i
                k, i = _pparse(s, i, depth + 1)
                i = _pskip(s, i)
                v, i = _pparse(s, i, depth + 1)
                if i <= before:
                    i = before + 1
                if isinstance(k, Name): d[k.decode("latin-1")] = v
            return d, i
        j = s.find(b">", i)
        h = re.sub(rb"[^0-9A-Fa-f]", b"", s[i + 1:j if j > 0 else len(s)])
        if len(h) % 2: h += b"0"
        try: return binascii.unhexlify(h), (j + 1 if j > 0 else len(s))
        except binascii.Error: return b"", i + 1
    if c == b"(":
        out = bytearray(); depth_paren = 1; i += 1
        while i < len(s):
            ch = s[i:i+1]
            if ch == b"\\":
                nx = s[i + 1:i + 2]
                if not nx:
                    i += 1; break
                if nx in (b"n", b"r", b"t", b"b", b"f"):
                    out.append({b"n": 10, b"r": 13, b"t": 9, b"b": 8, b"f": 12}[nx]); i += 2; continue
                if nx[:1] in b"01234567":
                    m = re.match(rb"[0-7]{1,3}", s[i + 1:i + 4])
                    out.append(int(m.group(), 8) & 0xFF); i += 1 + len(m.group()); continue
                if nx in (b"\n", b"\r"):        # line continuation, CRLF counts as one
                    i += 3 if s[i + 1:i + 3] == b"\r\n" else 2
                    continue
                out.append(nx[0]); i += 2; continue
            if ch == b"(": depth_paren += 1; out.append(40); i += 1; continue
            if ch == b")":
                depth_paren -= 1; i += 1
                if depth_paren == 0: return bytes(out), i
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
        return Name(bytes(out)), j
    if c == b"[":
        arr = []; i += 1
        while True:
            i = _pskip(s, i)
            if i >= len(s): break
            if s[i:i + 1] == b"]": return arr, i + 1
            before = i
            v, i = _pparse(s, i, depth + 1); arr.append(v)
            if i <= before:
                i = before + 1
        return arr, i
    m = _NUM.match(s, i)
    if m:
        txt = m.group(); j = i + len(txt)
        if b"." not in txt and len(txt) <= 10:
            m2 = _REF_TAIL.match(s, j)
            if m2: return Ref(int(txt)), m2.end()
        if len(txt) > 30:
            return float(txt), j
        try: return int(txt), j
        except ValueError: return float(txt), j
    m = _KW.match(s, i)
    if m:
        kw = m.group()
        if kw == b"true": return True, i + len(kw)
        if kw == b"false": return False, i + len(kw)
        if kw == b"null": return None, i + len(kw)
        return Kw(kw), i + len(kw)
    return None, i + 1


def _pobjects(data):
    objs = {}
    # Anchor to a line start (or right after endobj/endstream) so that
    # "5 0 obj" inside a content stream or literal string is not an object.
    for m in re.finditer(rb"(?m)(?:^|(?<=endobj)|(?<=endstream))[ \t\r\n]*(\d{1,10})[ \t]+(\d{1,5})[ \t]+obj\b", data):
        num = int(m.group(1)); start = m.end()
        end = data.find(b"endobj", start)
        objs[num] = data[start:end if end > 0 else len(data)]
    return objs


def _psplit(body):
    m = re.search(rb"(?:>>|\s)stream[ \t]*(?:\r\n|\n|\r(?!\n))", body)
    if not m: return body, None
    d = body[:m.start() + (2 if body[m.start():m.start() + 2] == b">>" else 0)]
    start = m.end()
    lm = re.search(rb"/Length\s+(\d{1,12})\b", d)
    if lm:
        length = int(lm.group(1))
        if 0 <= length <= len(body) - start:
            return d, body[start:start + length]
    end = body.find(b"endstream", start)
    raw = body[start:end if end > 0 else len(body)]
    if raw.endswith(b"\r\n"): raw = raw[:-2]
    elif raw[-1:] in (b"\n", b"\r"): raw = raw[:-1]
    return d, raw


def _apply_predictor(data, pm):
    if not isinstance(pm, dict):
        return data
    pred = pm.get("Predictor") or 1
    if not isinstance(pred, int) or pred <= 1:
        return data
    columns = pm.get("Columns") or 1
    colors = pm.get("Colors") or 1
    bpc = pm.get("BitsPerComponent") or 8
    if not all(isinstance(v, int) and v > 0 for v in (columns, colors, bpc)):
        return data
    row = (colors * columns * bpc + 7) // 8
    bpp = max(1, (colors * bpc + 7) // 8)
    if pred == 2:                       # TIFF, 8-bit components
        if bpc != 8:
            return data
        out = bytearray(data)
        for r in range(0, len(out) - row + 1, row):
            for i in range(r + bpp, r + row):
                out[i] = (out[i] + out[i - bpp]) & 0xFF
        return bytes(out)
    if pred >= 10:                      # PNG row filters
        out = bytearray(); prev = bytearray(row); i = 0
        while i < len(data):
            f = data[i]; i += 1
            cur = bytearray(data[i:i + row]); i += row
            if len(cur) < row:
                cur += b"\x00" * (row - len(cur))
            for j in range(row):
                a = cur[j - bpp] if j >= bpp else 0
                b = prev[j]
                c = prev[j - bpp] if j >= bpp else 0
                if f == 1: cur[j] = (cur[j] + a) & 0xFF
                elif f == 2: cur[j] = (cur[j] + b) & 0xFF
                elif f == 3: cur[j] = (cur[j] + (a + b) // 2) & 0xFF
                elif f == 4:
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    cur[j] = (cur[j] + pr) & 0xFF
            out += cur; prev = cur
            if len(out) > _MAX_STREAM:
                break
        return bytes(out[:_MAX_STREAM])
    return data


def _lzw_decode(data, early_change=1):
    # PDF LZWDecode: MSB-first codes, 256=clear, 257=EOD, width grows at
    # 511/1023/2047 entries (one code early when EarlyChange=1).
    out = bytearray(); table = [bytes([i]) for i in range(256)] + [None, None]
    width = 9; prev = None; bitpos = 0; total = len(data) * 8
    def read_code():
        nonlocal bitpos
        if bitpos + width > total:
            return None
        byte_i, bit_i = divmod(bitpos, 8)
        chunk = int.from_bytes(data[byte_i:byte_i + 4].ljust(4, b"\x00"), "big")
        code = (chunk >> (32 - width - bit_i)) & ((1 << width) - 1)
        bitpos += width
        return code
    while True:
        code = read_code()
        if code is None or code == 257:
            break
        if code == 256:
            table = [bytes([i]) for i in range(256)] + [None, None]
            width = 9; prev = None
            continue
        if prev is None:
            if code >= len(table) or table[code] is None:
                break
            out += table[code]; prev = table[code]
            continue
        if code < len(table) and table[code] is not None:
            entry = table[code]
        elif code == len(table):
            entry = prev + prev[:1]
        else:
            break
        out += entry
        if len(out) > _MAX_STREAM:
            break
        table.append(prev + entry[:1])
        limit = (1 << width) - (1 if early_change else 0)
        if len(table) >= limit and width < 12:
            width += 1
        prev = entry
    return bytes(out[:_MAX_STREAM])


def _pdecode(od, raw, resolve=None):
    resolve = resolve or (lambda x: x)
    f = resolve(od.get("Filter"))
    if f is None: return raw[:_MAX_STREAM]
    filts = f if isinstance(f, list) else [f]
    parms = resolve(od.get("DecodeParms") or od.get("DP"))
    if not isinstance(parms, list):
        parms = [parms]
    parms = [resolve(p) for p in parms] + [None] * (len(filts) - len(parms))
    data = raw
    for fl, pm in zip(filts, parms):
        fl = resolve(fl)
        if not isinstance(fl, bytes):
            return b""
        name = fl.decode("latin-1").lstrip("/")
        if name in ("FlateDecode", "Fl"):
            try:
                data = zlib.decompressobj().decompress(data, _MAX_STREAM)
            except zlib.error:
                try: data = zlib.decompressobj(-15).decompress(data, _MAX_STREAM)
                except Exception: return b""
        elif name in ("LZWDecode", "LZW"):
            early = pm.get("EarlyChange", 1) if isinstance(pm, dict) else 1
            data = _lzw_decode(data, early if isinstance(early, int) else 1)
        elif name in ("ASCIIHexDecode", "AHx"):
            h = re.sub(rb"[^0-9A-Fa-f]", b"", data.split(b">")[0])
            if len(h) % 2: h += b"0"
            try: data = binascii.unhexlify(h)[:_MAX_STREAM]
            except binascii.Error: return b""
        elif name in ("ASCII85Decode", "A85"):
            try: data = base64.a85decode(data, adobe=True)
            except Exception:
                try: data = base64.a85decode(re.sub(rb"\s", b"", data).rstrip(b"~>"), adobe=False)
                except Exception: return b""
            data = data[:_MAX_STREAM]
        elif name in ("RunLengthDecode", "RL"):
            out = bytearray(); i = 0
            while i < len(data) and len(out) <= _MAX_STREAM:
                l = data[i]; i += 1
                if l == 128: break
                if l < 128: out += data[i:i + l + 1]; i += l + 1
                else: out += data[i:i + 1] * (257 - l); i += 1
            data = bytes(out[:_MAX_STREAM])
        else:
            return b""
        data = _apply_predictor(data, pm)
    return data


def _utf16(hexs):
    try:
        b = bytes.fromhex(hexs.decode())
        if len(b) % 2:
            b = b"\x00" + b
        return b.decode("utf-16-be", "ignore")
    except Exception:
        return ""


def _pcmap(data):
    mp = {}; nb = 1
    cs = re.search(rb"begincodespacerange(.*?)endcodespacerange", data, re.S)
    if cs:
        lens = [len(m.group(1)) // 2 for m in re.finditer(rb"<([0-9A-Fa-f]+)>", cs.group(1))]
        if lens:
            nb = max(1, min(4, max(lens)))
    for blk in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for m in re.finditer(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
            if len(mp) < 200000:
                mp[int(m.group(1), 16)] = _utf16(m.group(2))
    for blk in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for m in re.finditer(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[([^\]]*)\])", blk, re.S):
            lo, hi = int(m.group(1), 16), int(m.group(2), 16)
            if hi < lo or hi - lo > 65535:
                continue
            if m.group(3):
                base = bytes.fromhex(m.group(3).decode())
                if len(base) == 1:
                    for k, code in enumerate(range(lo, hi + 1)):
                        if base[0] + k <= 0xFF:
                            mp[code] = chr(base[0] + k)
                elif len(base) >= 2:
                    tail = int.from_bytes(base[-2:], "big"); pre = base[:-2]
                    pre_s = pre.decode("utf-16-be", "ignore") if len(pre) % 2 == 0 else ""
                    for k, code in enumerate(range(lo, hi + 1)):
                        cp = tail + k
                        if cp <= 0x10FFFF and not 0xD800 <= cp <= 0xDFFF:
                            mp[code] = pre_s + chr(cp)
            else:
                items = re.findall(rb"<([0-9A-Fa-f]+)>", m.group(4))
                for k, it in enumerate(items):
                    if lo + k <= hi:
                        mp[lo + k] = _utf16(it)
    return mp, nb


# Common glyph names for /Differences arrays (single letters handled directly).
_GLYPHS = {
    "space": " ", "exclam": "!", "quotedbl": '"', "numbersign": "#", "dollar": "$",
    "percent": "%", "ampersand": "&", "quotesingle": "'", "parenleft": "(", "parenright": ")",
    "asterisk": "*", "plus": "+", "comma": ",", "hyphen": "-", "minus": "-", "period": ".",
    "slash": "/", "colon": ":", "semicolon": ";", "less": "<", "equal": "=", "greater": ">",
    "question": "?", "at": "@", "bracketleft": "[", "backslash": "\\", "bracketright": "]",
    "asciicircum": "^", "underscore": "_", "grave": "`", "braceleft": "{", "bar": "|",
    "braceright": "}", "asciitilde": "~", "bullet": "•", "ellipsis": "…", "endash": "–",
    "emdash": "—", "quoteleft": "‘", "quoteright": "’", "quotedblleft": "“",
    "quotedblright": "”", "guilsinglleft": "‹", "guilsinglright": "›", "Euro": "€",
    "sterling": "£", "yen": "¥", "cent": "¢", "currency": "¤", "copyright": "©",
    "registered": "®", "trademark": "™", "degree": "°", "plusminus": "±", "multiply": "×",
    "divide": "÷", "fi": "ﬁ", "fl": "ﬂ", "ffi": "ﬃ", "ffl": "ﬄ", "ff": "ﬀ",
    "AE": "Æ", "ae": "æ", "OE": "Œ", "oe": "œ", "Oslash": "Ø", "oslash": "ø",
    "Scaron": "Š", "scaron": "š", "Zcaron": "Ž", "zcaron": "ž", "Ydieresis": "Ÿ",
    "germandbls": "ß", "Eth": "Ð", "eth": "ð", "Thorn": "Þ", "thorn": "þ",
    "Lslash": "Ł", "lslash": "ł", "Dcaron": "Ď", "dcaron": "ď", "Ncaron": "Ň", "ncaron": "ň",
    "Rcaron": "Ř", "rcaron": "ř", "Tcaron": "Ť", "tcaron": "ť", "Ccaron": "Č", "ccaron": "č",
    "Ecaron": "Ě", "ecaron": "ě", "Scedilla": "Ş", "scedilla": "ş", "Tcedilla": "Ţ",
    "tcedilla": "ţ", "Gbreve": "Ğ", "gbreve": "ğ", "Idotaccent": "İ", "dotlessi": "ı",
    "Aogonek": "Ą", "aogonek": "ą", "Eogonek": "Ę", "eogonek": "ę", "Sacute": "Ś",
    "sacute": "ś", "Zacute": "Ź", "zacute": "ź", "Zdotaccent": "Ż", "zdotaccent": "ż",
    "Cacute": "Ć", "cacute": "ć", "Nacute": "Ń", "nacute": "ń", "Racute": "Ŕ", "racute": "ŕ",
    "Lacute": "Ĺ", "lacute": "ĺ", "Acaron": "Ǎ", "acaron": "ǎ",
}
_ACCENT_SUFFIX = {"acute": "́", "grave": "̀", "circumflex": "̂", "tilde": "̃",
                  "dieresis": "̈", "ring": "̊", "cedilla": "̧", "macron": "̄",
                  "breve": "̆", "caron": "̌", "ogonek": "̨", "dotaccent": "̇",
                  "hungarumlaut": "̋"}


def _glyph(name):
    if name in _GLYPHS:
        return _GLYPHS[name]
    if len(name) == 1:
        return name
    m = re.match(r"^uni([0-9A-Fa-f]{4})$", name)
    if m:
        return chr(int(m.group(1), 16))
    for suf, comb in _ACCENT_SUFFIX.items():
        if name.endswith(suf) and len(name) > len(suf):
            base = name[:-len(suf)]
            if len(base) == 1:
                import unicodedata
                return unicodedata.normalize("NFC", base + comb)
    return ""


def _pdecode_str(s, font):
    if not isinstance(s, bytes) or isinstance(s, (Name, Kw)):
        return ""
    if font:
        mp, nb = font.get("map"), font.get("nb", 1)
        if mp:
            out = []
            i = 0
            while i < len(s):
                chunk = s[i:i + nb]
                if len(chunk) < nb:            # odd trailing byte(s)
                    out.append("".join(chr(b) if 32 <= b < 127 else "�" for b in chunk))
                    break
                code = int.from_bytes(chunk, "big")
                if code in mp:
                    out.append(mp[code])
                elif code < 128 and code >= 32:
                    out.append(chr(code))
                elif nb == 1 and code >= 160:
                    out.append(bytes([code]).decode("cp1252", "replace"))
                else:
                    out.append("�")
                i += nb
            return "".join(out)
        diff = font.get("diff") or {}
        if diff:
            return "".join(diff.get(b) or bytes([b]).decode("cp1252", "replace") for b in s)
    if s[:2] in (b"\xfe\xff", b"\xff\xfe"):
        return s.decode("utf-16", "ignore")
    # Simple fonts are overwhelmingly WinAnsi; latin-1 turns curly quotes,
    # dashes and the euro sign into C1 control characters.
    return s.decode("cp1252", "replace")


def _ptokens(content):
    toks = []; i = 0; n = len(content)
    while i < n:
        i = _pskip(content, i)
        if i >= n: break
        if content[i:i + 1] in b"]) }".replace(b" ", b""): i += 1; continue
        v, i = _pparse(content, i)
        if isinstance(v, Kw) and v == b"BI":
            # Inline image: BI <dict> ID <binary> EI. The binary is not text.
            m = re.search(rb"(?<=\s)ID(?=[\s])", content[i:])
            if not m:
                break
            j = i + m.end() + 1
            end = re.search(rb"(?<=\s)EI(?=[\s/>\]\)%]|$)", content[j:])
            i = j + end.end() if end else n
            continue
        toks.append(v)
    return toks


_OPS = {b"Tj", b"TJ", b"'", b'"', b"Td", b"TD", b"T*", b"Tm", b"TL", b"Tf",
        b"BT", b"ET", b"Do", b"Tc", b"Tw", b"Tz", b"Ts", b"Tr", b"Ts"}


def _ptext(toks, fonts, xobjects=None, depth=0):
    out = []; stack = []; font = None; y = None; x = None; size = 12.0
    has_text = False

    def emit(s):
        nonlocal has_text
        if s:
            out.append(s)
            if s.strip():
                has_text = True

    def num(idx, default=0):
        v = stack[idx] if len(stack) > abs(idx) else default
        return v if isinstance(v, (int, float)) else default

    for t in toks:
        if isinstance(t, Kw) and t in _OPS:
            if t == b"Tf":
                if len(stack) >= 2 and isinstance(stack[-2], Name):
                    font = fonts.get(stack[-2].decode("latin-1"))
                if len(stack) >= 1 and isinstance(stack[-1], (int, float)) and stack[-1]:
                    size = abs(stack[-1])
            elif t == b"BT":
                font = None; y = None; x = None
            elif t in (b"Tj", b"'"):
                if t == b"'":                   # ' = next line, then show
                    emit("\n")
                emit(_pdecode_str(stack[-1] if stack else b"", font))
            elif t == b'"':
                emit("\n")
                emit(_pdecode_str(stack[-1] if stack else b"", font))
            elif t == b"TJ":
                arr = stack[-1] if stack and isinstance(stack[-1], list) else []
                parts = []
                for el in arr:
                    if isinstance(el, bytes) and not isinstance(el, (Name, Kw)):
                        parts.append(_pdecode_str(el, font))
                    elif isinstance(el, (int, float)) and el < -140:
                        parts.append(" ")
                emit("".join(parts))
            elif t in (b"Td", b"TD"):
                tx, ty = num(-2), num(-1)
                if has_text and abs(ty) > 0.5 * max(size, 1):
                    emit("\n")
                elif has_text and abs(tx) > 0.3 * max(size, 1):
                    emit(" ")
            elif t == b"T*":
                if has_text:
                    emit("\n")
            elif t == b"Tm":
                if len(stack) >= 6:
                    nx, ny = num(-2), num(-1)
                    if has_text and y is not None and abs(ny - y) > 0.5 * max(size, 1):
                        emit("\n")
                    elif has_text and x is not None and abs(nx - x) > 0.3 * max(size, 1):
                        emit(" ")
                    x, y = nx, ny
            elif t == b"Do":
                if xobjects and depth < 8 and stack and isinstance(stack[-1], Name):
                    sub = xobjects.get(stack[-1].decode("latin-1"))
                    if sub:
                        emit(sub(depth + 1))
            stack = []
        elif isinstance(t, Kw):
            stack = []                          # any other operator consumes its operands
        else:
            stack.append(t)
            if len(stack) > 16: stack = stack[-16:]
    return "".join(out)


# Spacing-accent + letter pairs as they come out of decomposed extraction.
# Only non-ASCII accent marks: ASCII ones (`, ^, ~, ,, /) are ordinary
# punctuation in code and prose, and composing them would corrupt text.
ACCENTS = {"´a": "á", "´e": "é", "´i": "í", "´o": "ó", "´u": "ú", "´y": "ý", "´c": "ć", "´n": "ń", "´s": "ś", "´z": "ź",
           "¨a": "ä", "¨e": "ë", "¨i": "ï", "¨o": "ö", "¨u": "ü", "¨y": "ÿ",
           "¨ı": "ï", "´ı": "í",
           "ˋa": "à", "ˋe": "è", "ˋi": "ì", "ˋo": "ò", "ˋu": "ù",
           "ˆa": "â", "ˆe": "ê", "ˆi": "î", "ˆo": "ô", "ˆu": "û", "ˆc": "ĉ", "ˆg": "ĝ", "ˆh": "ĥ", "ˆj": "ĵ",
           "˜a": "ã", "˜n": "ñ", "˜o": "õ",
           "¸c": "ç", "¸s": "ş", "¸t": "ţ",
           "¯a": "ā", "¯e": "ē", "¯i": "ī", "¯o": "ō", "¯u": "ū",
           "˘a": "ă", "˘e": "ĕ", "˘g": "ğ", "˘i": "ĭ", "˘o": "ŏ", "˘u": "ŭ",
           "ˇc": "č", "ˇd": "ď", "ˇe": "ě", "ˇn": "ň", "ˇr": "ř", "ˇs": "š", "ˇt": "ť", "ˇz": "ž",
           "˛a": "ą", "˛e": "ę", "˛s": "ś",
           "˝o": "ő", "˝u": "ű",
           "˚a": "å", "˚u": "ů"}


def compose_accents(t):
    for k, v in ACCENTS.items():
        t = t.replace(k, v)
        if " " in t: t = t.replace(k[0] + " " + k[1], v)
    return t


def pdf_text(raw):
    """Extract text from a PDF. Returns (text, page_count)."""
    txt, pages = _pdf_text_builtin(raw)
    if len(txt.strip()) >= 40 * max(1, pages):
        return txt, pages
    try:
        import io
        import pypdf
        r = pypdf.PdfReader(io.BytesIO(raw))
        if r.is_encrypted:
            try: r.decrypt("")
            except Exception: pass
        pypages = len(r.pages)
        pytxt = "\n\n".join((p.extract_text() or "") for p in r.pages[:C.MAX_PAGES])
        pytxt = compose_accents(pytxt.strip())
        if len(pytxt) > len(txt):
            return pytxt, pypages
        return txt, pages or pypages
    except Exception:
        return txt, pages


def _pdf_text_builtin(raw):
    try:
        objs = _pobjects(raw)
    except Exception:
        return "", 0
    parsed = {}; streams = {}
    for num, body in list(objs.items()):
        try:
            dpart, sraw = _psplit(body)
            d, _ = _pparse(dpart)
        except Exception:
            d, sraw = {}, None
        parsed[num] = d
        streams[num] = sraw

    def resolve(x, depth=0):
        if isinstance(x, Ref) and depth < 16:
            return resolve(parsed.get(x.num), depth + 1)
        return x

    def stream_bytes(x):
        if not isinstance(x, Ref):
            return b""
        raw2 = streams.get(x.num)
        if raw2 is None:
            return b""
        od = parsed.get(x.num)
        return _pdecode(od if isinstance(od, dict) else {}, raw2, resolve)

    # Object streams hold compressed objects; they must not resurrect an
    # object that a later uncompressed revision replaced.
    for num in list(parsed):
        od = parsed[num]; sraw = streams.get(num)
        if sraw is None or not isinstance(od, dict) or od.get("Type") != b"ObjStm":
            continue
        try:
            data = _pdecode(od, sraw, resolve)
            N = resolve(od.get("N")); first = resolve(od.get("First"))
            N = int(N); first = int(first)
        except (TypeError, ValueError):
            continue
        if N < 0 or first < 0 or first > len(data):
            continue
        head = data[:first].split()
        pairs = []
        for i in range(min(N, len(head) // 2)):
            try:
                pairs.append((int(head[2 * i]), int(head[2 * i + 1])))
            except ValueError:
                break
        for i, (onum, off) in enumerate(pairs):
            end = first + pairs[i + 1][1] if i + 1 < len(pairs) else len(data)
            if onum in parsed and streams.get(onum) is not None:
                continue
            try:
                od2, _ = _pparse(data[first + off:end])
            except Exception:
                continue
            if onum not in parsed or not parsed[onum]:
                parsed[onum] = od2
                streams.setdefault(onum, None)

    # Last catalog in file order wins (incremental updates append a new one).
    catalog = {}
    for d in parsed.values():
        if isinstance(d, dict) and d.get("Type") == b"Catalog":
            catalog = d
    pages = []
    seen = set()

    def walk(node, inherited, depth=0):
        if len(pages) >= C.MAX_PAGES or depth > 32:
            return
        ref_num = node.num if isinstance(node, Ref) else None
        node = resolve(node)
        if not isinstance(node, dict):
            return
        key = ref_num if ref_num is not None else id(node)
        if key in seen:
            return
        seen.add(key)
        res = resolve(node.get("Resources"))
        if not isinstance(res, dict):
            res = inherited
        kids = resolve(node.get("Kids"))
        if node.get("Type") == b"Page" or (not isinstance(kids, list) and "Contents" in node):
            page = dict(node); page["__res__"] = res; pages.append(page)
            return
        if isinstance(kids, list):
            for kid in kids:
                walk(kid, res, depth + 1)

    try:
        walk(catalog.get("Pages"), {})
    except RecursionError:
        pass
    if not pages:
        seen_ids = set()
        for d in parsed.values():
            if isinstance(d, dict) and d.get("Type") == b"Page" and id(d) not in seen_ids:
                seen_ids.add(id(d))
                pages.append(dict(d, __res__=d.get("Resources")))
                if len(pages) >= C.MAX_PAGES:
                    break

    def fonts_of(res):
        fonts = {}
        font_dict = resolve(res.get("Font")) if isinstance(res, dict) else None
        if not isinstance(font_dict, dict):
            return fonts
        for fname, fref in font_dict.items():
            fo = resolve(fref)
            if not isinstance(fo, dict):
                continue
            entry = {"map": None, "nb": 1, "diff": {}}
            tu = fo.get("ToUnicode")
            if tu is not None:
                td = stream_bytes(tu)
                if td:
                    mp, nb = _pcmap(td)
                    if mp:
                        entry["map"] = mp; entry["nb"] = nb
            enc = resolve(fo.get("Encoding"))
            if isinstance(enc, dict):
                diffs = resolve(enc.get("Differences"))
                if isinstance(diffs, list):
                    code = None
                    for item in diffs:
                        if isinstance(item, int):
                            code = item
                        elif isinstance(item, Name) and code is not None:
                            g = _glyph(item.decode("latin-1"))
                            if g:
                                entry["diff"][code] = g
                            code += 1
            fonts[fname] = entry
        return fonts

    def extract(content, res, depth=0):
        fonts = fonts_of(res)
        xobjects = {}
        xo_dict = resolve(res.get("XObject")) if isinstance(res, dict) else None
        if isinstance(xo_dict, dict) and depth < 8:
            for xname, xref in xo_dict.items():
                xo = resolve(xref)
                if not isinstance(xo, dict) or xo.get("Subtype") != b"Form":
                    continue
                xres = resolve(xo.get("Resources"))
                if not isinstance(xres, dict):
                    xres = res
                xdata = stream_bytes(xref)
                if xdata:
                    xobjects[xname] = (lambda data, r: lambda d: extract(data, r, d))(xdata, xres)
        return _ptext(_ptokens(content), fonts, xobjects, depth)

    out = []
    for pg in pages[:C.MAX_PAGES]:
        try:
            res = resolve(pg.get("__res__"))
            if not isinstance(res, dict):
                res = {}
            contents = pg.get("Contents")
            resolved = resolve(contents)
            if isinstance(resolved, list):
                items = resolved
            elif isinstance(contents, list):
                items = contents
            else:
                items = [contents]
            # A Contents array is one concatenated stream, per spec.
            data = b"".join(stream_bytes(x) for x in items)
            txt = extract(data, res) if data else ""
        except Exception:
            txt = ""
        if txt.strip():
            out.append(txt)
    text = "\n\n".join(out)
    text = re.sub(r"[ \t]+\n", "\n", text); text = re.sub(r"\n{3,}", "\n\n", text)
    return compose_accents(text.strip()), len(pages)
