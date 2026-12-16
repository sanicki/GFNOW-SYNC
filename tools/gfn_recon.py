#!/usr/bin/env python3
"""
gfn_recon.py - read-only reconnaissance of a gfn-electron (GeForce NOW) install.

Purpose
    Find out where, and in what format, the community GeForce NOW client
    (https://github.com/hmlendea/gfn-electron) keeps the user's game library
    on disk, so GFN Sync can be ported to it without guessing.

Guarantees
    * Python 3 standard library only. Runs on SteamOS as the normal user.
    * Read-only: never writes anywhere except the report file, never runs
      gfn-electron or Steam, never modifies Flatpak state.
    * Never opens credential stores (Cookies, Login Data, Web Data, Local State,
      Preferences, the Network/ directory, ...). They are listed by name only.
    * Redacts e-mails, JWTs, bearer tokens, long opaque strings, URL query
      values and sensitive JSON keys before anything is written.

Output
    gfn_recon_report.txt (about 50 KB max) in the current directory, or the
    path given with --out. The path is printed at the end.

Usage
    python3 tools/gfn_recon.py [--out PATH]
"""

import argparse
import datetime
import gzip
import json
import os
import platform
import re
import struct
import subprocess
import sys
import zlib

REPORT_CAP = 50 * 1024
MAX_SCAN_FILE = 64 * 1024 * 1024  # skip files larger than this

APP_ID_PATTERN = re.compile(r"geforce|hmlendea|gfn", re.IGNORECASE)
KNOWN_APP_IDS = [
    "io.github.hmlendea.geforcenow-electron",
    "com.github.hmlendea.geforcenow-electron",
    "com.github.hmlendea.gfn-electron",
]
USERDATA_NAMES = ["GeForce NOW", "geforcenow-electron", "gfn-electron"]

# Files and directories that may hold credentials: never opened, never copied.
DENY_NAMES = {
    "cookies", "cookies-journal", "extension cookies", "safe browsing cookies",
    "login data", "login data-journal", "login data for account",
    "login data for account-journal", "web data", "web data-journal",
    "account web data", "local state", "preferences", "secure preferences",
    "network", "trust tokens", "trust tokens-journal", "sync data",
    "affiliation database", "shared dictionary", "reporting and nel",
    "transportsecurity", "network persistent state", "token",
}

MARKERS = ["cmsId", '"selected"', "variants", "appStore", "GameItem"]

STORES = [
    ("CacheStorage", os.path.join("Service Worker", "CacheStorage")),
    ("SW ScriptCache", os.path.join("Service Worker", "ScriptCache")),
    ("IndexedDB", "IndexedDB"),
    ("Local Storage", os.path.join("Local Storage", "leveldb")),
    ("Session Storage", "Session Storage"),
    ("HTTP Cache", os.path.join("Cache", "Cache_Data")),
]

OWNERSHIP_KEYS = {"selected", "isselected", "owned", "isowned", "inlibrary",
                  "isinlibrary", "librarystatus", "ownership"}

SENSITIVE_KEY = re.compile(
    r"(?i)^(user_?id|userid|email|e-mail|token|.*token|jwt|.*jwt|session.*|"
    r"auth.*|cookie.*|password|passwd|secret|.*secret|account.*|huid|"
    r"device_?id|client_?id|external_?(user)?_?id|idp.*|gamertag|nickname|"
    r"display_?name|login|credential.*|signature|sig|.*userid|.*_uid|uid)$")

HOME = os.path.expanduser("~")

# ──────────────────────────────────────────────
# Redaction
# ──────────────────────────────────────────────
_RE_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RE_BEARER = re.compile(r"(?i)\b(bearer|gfnjwt|jwt)\s+[A-Za-z0-9._~+/=-]{10,}")
_RE_QUERY = re.compile(r"([?&#][A-Za-z0-9_.\-\[\]]+=)([^&\s\"'<>\\]+)")
_RE_OPAQUE = re.compile(r"[A-Za-z0-9+_=-]{40,}")
_RE_KEYVAL = re.compile(
    r'("(?P<k>[A-Za-z_][A-Za-z0-9_\-]*)"\s*:\s*)"(?P<v>[^"\\]{1,4000})"')
QUERY_KEEP = {"cmsid", "launchsource", "requesttype", "w", "h"}


def _redact_query(m):
    key = m.group(1)[1:-1].lower()
    return m.group(0) if key in QUERY_KEEP else m.group(1) + "<redacted>"


def _redact_opaque(m):
    s = m.string
    prev = s[m.start() - 1] if m.start() > 0 else ""
    if prev in "/.":
        return m.group(0)  # path segment or file name, e.g. an image URL hash
    if re.fullmatch(r"[0-9a-f-]+", m.group(0)):
        return m.group(0)  # plain hex/uuid-like ids are kept (game ids)
    return "<redacted-opaque>"


def _redact_keyval(m):
    if SENSITIVE_KEY.match(m.group("k")):
        return m.group(1) + '"<redacted>"'
    return m.group(0)


def redact(text):
    text = text.replace(HOME, "~")
    text = _RE_JWT.sub("<redacted-jwt>", text)
    text = _RE_BEARER.sub(r"\1 <redacted>", text)
    text = _RE_EMAIL.sub("<redacted-email>", text)
    text = _RE_KEYVAL.sub(_redact_keyval, text)
    text = _RE_QUERY.sub(_redact_query, text)
    text = _RE_OPAQUE.sub(_redact_opaque, text)
    return text


def redact_obj(obj, depth=0):
    """Redact a JSON-like object structurally, and shorten it for the report."""
    if depth > 12:
        return "<deep>"
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if SENSITIVE_KEY.match(str(k)) and not isinstance(v, (dict, list)):
                out[k] = "<redacted>"
            else:
                out[k] = redact_obj(v, depth + 1)
        return out
    if isinstance(obj, list):
        items = [redact_obj(v, depth + 1) for v in obj[:8]]
        if len(obj) > 8:
            items.append(f"<{len(obj) - 8} more items>")
        return items
    if isinstance(obj, str):
        s = obj if len(obj) <= 240 else obj[:240] + f"...<+{len(obj) - 240} chars>"
        return redact(s)
    return obj


def tilde(path):
    return path.replace(HOME, "~", 1) if path.startswith(HOME) else path


def is_denied(name):
    return name.lower() in DENY_NAMES


# ──────────────────────────────────────────────
# Report with per-section byte budgets
# ──────────────────────────────────────────────
class Report:
    def __init__(self):
        self.parts = []

    def section(self, title, lines, budget):
        body = "\n".join(redact(str(l)) for l in lines)
        raw = body.encode("utf-8")
        if len(raw) > budget:
            body = raw[:budget].decode("utf-8", "ignore") + \
                f"\n... [section truncated at {budget} bytes]"
        self.parts.append(f"\n=== {title} ===\n{body}\n")

    def text(self):
        out = "".join(self.parts)
        raw = out.encode("utf-8")
        if len(raw) > REPORT_CAP:
            out = raw[:REPORT_CAP - 80].decode("utf-8", "ignore") + \
                "\n... [report truncated at cap]\n"
        return out


# ──────────────────────────────────────────────
# Small binary helpers
# ──────────────────────────────────────────────
def read_varint(buf, pos):
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("varint past end")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if b < 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def snappy_decompress(buf):
    """Raw (block) Snappy decompression, as used by LevelDB tables."""
    length, pos = read_varint(buf, 0)
    out = bytearray()
    n = len(buf)
    while pos < n:
        tag = buf[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            ln = tag >> 2
            if ln >= 60:
                nb = ln - 59
                ln = int.from_bytes(buf[pos:pos + nb], "little")
                pos += nb
            ln += 1
            out += buf[pos:pos + ln]
            pos += ln
            continue
        if kind == 1:
            ln = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | buf[pos]
            pos += 1
        elif kind == 2:
            ln = (tag >> 2) + 1
            off = int.from_bytes(buf[pos:pos + 2], "little")
            pos += 2
        else:
            ln = (tag >> 2) + 1
            off = int.from_bytes(buf[pos:pos + 4], "little")
            pos += 4
        if off == 0 or off > len(out):
            raise ValueError("bad snappy offset")
        start = len(out) - off
        if off >= ln:
            out += out[start:start + ln]
        else:
            for i in range(ln):
                out.append(out[start + i])
    if len(out) != length:
        raise ValueError("snappy length mismatch")
    return bytes(out)


# ──────────────────────────────────────────────
# LevelDB (.ldb/.sst tables and .log write-ahead logs)
# ──────────────────────────────────────────────
LDB_MAGIC = 0xDB4775248B80FB57


def _ldb_block(data, off, size):
    raw = data[off:off + size]
    ctype = data[off + size] if off + size < len(data) else 0
    if ctype == 1:
        return snappy_decompress(raw)
    if ctype == 0:
        return raw
    raise ValueError(f"unsupported block compression {ctype}")


def _ldb_block_entries(block):
    if len(block) < 4:
        return
    nrest = struct.unpack("<I", block[-4:])[0]
    end = len(block) - 4 - 4 * nrest
    pos, last = 0, b""
    while 0 <= pos < end:
        shared, pos = read_varint(block, pos)
        nonshared, pos = read_varint(block, pos)
        vlen, pos = read_varint(block, pos)
        key = last[:shared] + block[pos:pos + nonshared]
        pos += nonshared
        val = block[pos:pos + vlen]
        pos += vlen
        last = key
        yield key, val


def leveldb_table_items(data):
    """Yield (user_key, value) from a LevelDB table file."""
    if len(data) < 48 or struct.unpack("<Q", data[-8:])[0] != LDB_MAGIC:
        raise ValueError("not a leveldb table")
    footer = data[-48:]
    _mo, p = read_varint(footer, 0)
    _ms, p = read_varint(footer, p)
    io, p = read_varint(footer, p)
    isz, p = read_varint(footer, p)
    for _k, handle in _ldb_block_entries(_ldb_block(data, io, isz)):
        boff, q = read_varint(handle, 0)
        bsz, _ = read_varint(handle, q)
        try:
            block = _ldb_block(data, boff, bsz)
        except Exception:
            continue
        for key, val in _ldb_block_entries(block):
            yield key[:-8] if len(key) >= 8 else key, val


def leveldb_log_items(data):
    """Yield (key, value) for Put records in a LevelDB write-ahead log."""
    records, frag = [], bytearray()
    for bstart in range(0, len(data), 32768):
        block = data[bstart:bstart + 32768]
        pos = 0
        while pos + 7 <= len(block):
            length = struct.unpack("<H", block[pos + 4:pos + 6])[0]
            rtype = block[pos + 6]
            payload = block[pos + 7:pos + 7 + length]
            pos += 7 + length
            if rtype == 0 and length == 0:
                break
            if rtype == 1:
                records.append(bytes(payload))
            elif rtype == 2:
                frag = bytearray(payload)
            elif rtype == 3:
                frag += payload
            elif rtype == 4:
                frag += payload
                records.append(bytes(frag))
                frag = bytearray()
    for rec in records:
        if len(rec) < 12:
            continue
        count = struct.unpack("<I", rec[8:12])[0]
        pos = 12
        try:
            for _ in range(count):
                tag = rec[pos]
                pos += 1
                klen, pos = read_varint(rec, pos)
                key = rec[pos:pos + klen]
                pos += klen
                if tag == 1:
                    vlen, pos = read_varint(rec, pos)
                    yield key, rec[pos:pos + vlen]
                    pos += vlen
        except Exception:
            continue


def leveldb_items(path, data):
    name = os.path.basename(path)
    if re.fullmatch(r"\d+\.(ldb|sst)", name):
        return list(leveldb_table_items(data))
    if re.fullmatch(r"\d+\.log", name):
        return list(leveldb_log_items(data))
    return None


# ──────────────────────────────────────────────
# Chromium Simple Cache entries (HTTP cache and CacheStorage)
# Layout of a *_0 file (net/disk_cache/simple/simple_entry_format.h):
#   SimpleFileHeader(24) | key | stream1 (body) | SimpleFileEOF(24)
#   | stream0 (headers/metadata) | [SHA-256 of key, 32] | SimpleFileEOF(24)
# ──────────────────────────────────────────────
SC_INITIAL = 0xFCFB6D1BA7725C30
SC_FINAL = 0xF4FA6F45970D41D8
SC_HEADER = 24
SC_EOF = 24


def parse_simple_cache(data):
    """Return dict(key, body, meta) or None."""
    if len(data) < SC_HEADER + SC_EOF or struct.unpack("<Q", data[:8])[0] != SC_INITIAL:
        return None
    _ver, key_len, _hash = struct.unpack("<III", data[8:20])
    key_end = SC_HEADER + key_len
    if key_len == 0 or key_end > len(data):
        return None
    key = data[SC_HEADER:key_end].decode("utf-8", "replace")
    eof0 = len(data) - SC_EOF
    magic, flags, _crc, s0 = struct.unpack("<QIII", data[eof0:eof0 + 20])
    if magic != SC_FINAL:
        return {"key": key, "body": None, "meta": b"", "layout": "no-final-eof"}
    sha = 32 if flags & 2 else 0
    s0_start = eof0 - sha - s0
    eof1 = s0_start - SC_EOF
    body = None
    if eof1 >= key_end and struct.unpack("<Q", data[eof1:eof1 + 8])[0] == SC_FINAL:
        body = data[key_end:eof1]
        layout = "ok"
    else:
        layout = "eof1-missing"
    return {"key": key, "body": body, "meta": data[s0_start:s0_start + s0],
            "layout": layout}


_RE_HDR = re.compile(rb"(?i)(content-type|content-encoding)(?::\s*|[\x00-\x1f]{1,3})"
                     rb"([A-Za-z0-9 ;=/,.+_*-]{2,80})")


def header_values(meta):
    out = {}
    for m in _RE_HDR.finditer(meta or b""):
        out.setdefault(m.group(1).decode().lower(), m.group(2).decode().strip())
    return out


def decode_body(body, encoding, already_decoded=False):
    enc = (encoding or "").lower()
    if already_decoded:
        # CacheStorage stores decoded bodies even when the saved headers say br/gzip
        # (verified on a real gfn-electron cache).
        if body[:2] == b"\x1f\x8b":
            try:
                return gzip.decompress(body), "gzip (magic)"
            except Exception:
                return body, "identity (gzip magic, bad stream)"
        return body, f"stored decoded (header: {enc or 'none'})"
    try:
        if "gzip" in enc or body[:2] == b"\x1f\x8b":
            return gzip.decompress(body), "gzip"
        if "deflate" in enc:
            try:
                return zlib.decompress(body), "deflate"
            except zlib.error:
                return zlib.decompress(body, -15), "deflate-raw"
        if "br" in enc.split(",") or enc.strip() == "br":
            return None, "br (not decodable with stdlib)"
        if "zstd" in enc:
            return None, "zstd (not decodable with stdlib)"
    except Exception as e:
        return None, f"{enc} decode error: {e.__class__.__name__}"
    return body, enc or "identity"


def sanitize_url(url):
    """Keep scheme://host/path and the query parameter names only."""
    url = url.strip()
    # HTTP cache keys look like "1/0/_dk_<site> <site> <url>"
    if " " in url:
        url = url.split(" ")[-1]
    m = re.match(r"(?P<base>[a-z]+://[^?#\s]*)(?:\?(?P<q>[^#\s]*))?", url)
    if not m:
        return redact(url[:160])
    base = m.group("base")
    q = m.group("q")
    if q:
        names = sorted({p.split("=", 1)[0] for p in q.split("&") if p})
        base += "?[" + ",".join(names)[:120] + "]"
    return redact(base[:220])


# ──────────────────────────────────────────────
# Minimal V8 ValueSerializer reader (IndexedDB values)
# ──────────────────────────────────────────────
class _V8:
    def __init__(self, buf, pos):
        self.b, self.p, self.objs = buf, pos, []

    def varint(self):
        v, self.p = read_varint(self.b, self.p)
        return v

    def value(self, depth=0):
        if depth > 40:
            raise ValueError("too deep")
        b = self.b
        while self.p < len(b) and b[self.p] in (0x00, 0xFF):
            if b[self.p] == 0xFF:
                self.p += 1
                self.varint()
            else:
                self.p += 1
        t = chr(b[self.p])
        self.p += 1
        if t == "_" or t == "-":
            return None
        if t == "0":
            return None
        if t in "Ty":
            return True
        if t in "Fx":
            return False
        if t == "I":
            v = self.varint()
            return (v >> 1) ^ -(v & 1)
        if t == "U":
            return self.varint()
        if t in "ND":
            v = struct.unpack("<d", b[self.p:self.p + 8])[0]
            self.p += 8
            return v
        if t in '"S':
            n = self.varint()
            s = b[self.p:self.p + n].decode("latin-1" if t == '"' else "utf-8", "replace")
            self.p += n
            return s
        if t == "c":
            n = self.varint()
            s = b[self.p:self.p + n].decode("utf-16-le", "replace")
            self.p += n
            return s
        if t == "o":
            obj = {}
            self.objs.append(obj)
            while chr(b[self.p]) != "{":
                k = self.value(depth + 1)
                obj[str(k)] = self.value(depth + 1)
            self.p += 1
            self.varint()
            return obj
        if t == "A":
            n = self.varint()
            arr = []
            self.objs.append(arr)
            for _ in range(n):
                arr.append(self.value(depth + 1))
            while chr(b[self.p]) != "$":  # trailing named properties
                self.value(depth + 1)
                self.value(depth + 1)
            self.p += 1
            self.varint()
            self.varint()
            return arr
        if t == "a":
            self.varint()
            arr = {}
            self.objs.append(arr)
            while chr(b[self.p]) != "@":
                k = self.value(depth + 1)
                arr[str(k)] = self.value(depth + 1)
            self.p += 1
            self.varint()
            self.varint()
            return [arr[k] for k in sorted(arr, key=lambda x: int(x) if x.isdigit() else 0)]
        if t == "^":
            i = self.varint()
            return self.objs[i] if i < len(self.objs) else None
        if t == ";":
            m = {}
            self.objs.append(m)
            while chr(b[self.p]) != ":":
                k = self.value(depth + 1)
                m[str(k)] = self.value(depth + 1)
            self.p += 1
            self.varint()
            return m
        if t == "'":
            s = []
            self.objs.append(s)
            while chr(b[self.p]) != ",":
                s.append(self.value(depth + 1))
            self.p += 1
            self.varint()
            return s
        raise ValueError(f"unsupported v8 tag {t!r}")


def v8_try_decode(val):
    """Try to decode an IndexedDB value; return a Python object or None."""
    for start in [i for i in range(min(len(val), 48)) if val[i] == 0xFF][:6]:
        try:
            obj = _V8(val, start).value()
            if isinstance(obj, (dict, list)):
                return obj
        except Exception:
            continue
    return None


# ──────────────────────────────────────────────
# Text views and JSON discovery
# ──────────────────────────────────────────────
def text_views(blob):
    """UTF-8 and UTF-16LE readings of a byte blob."""
    views = [blob.decode("utf-8", "ignore")]
    if blob.count(b"\x00") > len(blob) // 8:
        for start in (0, 1):
            views.append(blob[start:].decode("utf-16-le", "ignore"))
    return views


def markers_in(blob):
    found = set()
    for m in MARKERS:
        mb = m.encode()
        if mb in blob or m.encode("utf-16-le") in blob:
            found.add(m)
    return found


_DEC = json.JSONDecoder()


def find_json_objects(text, limit=400):
    """Find JSON documents that contain a "variants" key."""
    out = []
    t = text.strip()
    if t[:1] in "{[":
        try:
            out.append(json.loads(t))
            return out
        except Exception:
            pass
    seen_spans = []
    for m in re.finditer(r'"variants"\s*:', text):
        if len(out) >= limit:
            break
        if any(a <= m.start() < b for a, b in seen_spans):
            continue
        lo = max(0, m.start() - 20000)
        opens = [i for i in range(m.start() - 1, lo - 1, -1) if text[i] == "{"][:60]
        for i in opens:
            try:
                obj, end = _DEC.raw_decode(text, i)
            except Exception:
                continue
            if end > m.start():
                out.append(obj)
                seen_spans.append((i, end))
                break
    return out


def walk(obj, path=()):
    yield path, obj
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from walk(v, path + (str(k),))
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v, path + ("[]",))


def flatten(obj, prefix=""):
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list):
        out[prefix + "[]"] = f"list[{len(obj)}]"
        for v in obj[:3]:
            for k, vv in flatten(v, prefix + "[]").items():
                out.setdefault(k, vv)
    else:
        out[prefix] = obj
    return out


class GameCollector:
    def __init__(self):
        self.games = {}            # game key -> dict(title, obj, sources)
        self.variants = {}         # variant id -> dict
        self.variant_schema = {}   # flattened key -> {type: count}
        self.game_schema = {}
        self.ownership_paths = {}  # path -> {value: count}

    def add_doc(self, doc, source):
        for _path, node in walk(doc):
            if not isinstance(node, dict):
                continue
            variants = node.get("variants")
            if not isinstance(variants, list) or not variants:
                continue
            if not all(isinstance(v, dict) for v in variants):
                continue
            title = node.get("title") or node.get("name") or ""
            gkey = str(node.get("id") or title)
            g = self.games.setdefault(gkey, {"title": title, "obj": node, "sources": set()})
            g["sources"].add(source)
            for k, v in flatten({k: v for k, v in node.items() if k != "variants"}).items():
                self.game_schema.setdefault(k, {}).setdefault(type(v).__name__, 0)
                self.game_schema[k][type(v).__name__] += 1
            for v in variants:
                vid = str(v.get("id", ""))
                flat = flatten(v)
                for k, val in flat.items():
                    self.variant_schema.setdefault(k, {}).setdefault(type(val).__name__, 0)
                    self.variant_schema[k][type(val).__name__] += 1
                    leaf = k.split(".")[-1].lower()
                    if leaf in OWNERSHIP_KEYS or "library" in k.lower() or "owned" in leaf:
                        rep = repr(val) if not isinstance(val, str) else val[:40]
                        self.ownership_paths.setdefault(k, {}).setdefault(rep, 0)
                        self.ownership_paths[k][rep] += 1
                owned_by = [k for k, val in flat.items()
                            if k.split(".")[-1].lower() == "selected" and val is True]
                rec = self.variants.setdefault(vid, {
                    "id": vid, "title": title, "store": v.get("appStore", ""),
                    "owned_by": set(), "game": gkey, "sources": set()})
                rec["owned_by"].update(owned_by)
                rec["sources"].add(source)


# ──────────────────────────────────────────────
# Sections
# ──────────────────────────────────────────────
def run(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return -1, "", f"{e.__class__.__name__}: {e}"


def section_env():
    lines = [f"generated: {datetime.datetime.now().isoformat(timespec='seconds')}",
             f"python: {platform.python_version()}  platform: {platform.platform()}"]
    try:
        with open("/etc/os-release") as f:
            for l in f:
                if l.startswith(("PRETTY_NAME=", "VERSION_ID=", "VARIANT_ID=")):
                    lines.append("os-release " + l.strip())
    except OSError:
        pass
    lines.append(f"/usr/bin/flatpak exists: {os.path.exists('/usr/bin/flatpak')}")
    running = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\x00", b" ").decode("utf-8", "ignore")
        except OSError:
            continue
        low = cmd.lower()
        if "geforcenow-electron" in low or "gfn-electron" in low:
            running.append("gfn-electron")
        if re.search(r"(^|/)steam( |$)", cmd) or "steamwebhelper" in low:
            running.append("steam")
    lines.append(f"gfn-electron running now: {'gfn-electron' in running}")
    lines.append(f"steam running now: {'steam' in running}")
    return lines


def section_flatpak():
    lines, ids = [], []
    rc, out, err = run(["flatpak", "list", "--app",
                        "--columns=application,version,branch,origin,installation"])
    lines.append(f"$ flatpak list --app  (rc={rc})")
    if rc != 0:
        lines.append(f"  stderr: {err.strip()[:300]}")
    for l in out.splitlines():
        if APP_ID_PATTERN.search(l):
            lines.append("  MATCH " + l)
            ids.append(l.split("\t")[0].split()[0])
    if not ids:
        lines.append("  (no app id matching geforce|hmlendea|gfn)")
    for app_id in ids:
        rc, out, _ = run(["flatpak", "info", app_id])
        keep = [l.strip() for l in out.splitlines()
                if re.match(r"\s*(ID|Ref|Arch|Branch|Version|Origin|Commit|Installation|Installed|Runtime|Date):", l)]
        lines.append(f"$ flatpak info {app_id} (rc={rc})")
        lines += ["  " + k for k in keep]
        rc, out, _ = run(["flatpak", "info", "--show-permissions", app_id])
        fs = [l.strip() for l in out.splitlines() if "filesystem" in l.lower() or l.startswith("[")]
        lines += ["  perm " + k for k in fs[:10]]
    return lines, ids


def candidate_userdata(app_ids):
    cands = []
    for app_id in list(dict.fromkeys(app_ids + KNOWN_APP_IDS)):
        cfg = os.path.join(HOME, ".var", "app", app_id, "config")
        if os.path.isdir(cfg):
            for name in sorted(os.listdir(cfg)):
                p = os.path.join(cfg, name)
                if os.path.isdir(p) and (name in USERDATA_NAMES or
                                         os.path.isdir(os.path.join(p, "Local Storage")) or
                                         os.path.isdir(os.path.join(p, "IndexedDB"))):
                    cands.append((app_id, p))
    for name in USERDATA_NAMES:
        p = os.path.join(HOME, ".config", name)
        if os.path.isdir(p):
            cands.append(("(non-flatpak)", p))
    return cands


def dir_stats(path):
    n = size = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not is_denied(d)]
        for f in files:
            try:
                size += os.path.getsize(os.path.join(root, f))
                n += 1
            except OSError:
                pass
    return n, size


def section_userdata(app_ids):
    lines = []
    for app_id in list(dict.fromkeys(app_ids + KNOWN_APP_IDS)):
        base = os.path.join(HOME, ".var", "app", app_id)
        if os.path.isdir(base):
            lines.append(f"{tilde(base)}/ exists; config/ entries: " +
                         ", ".join(sorted(os.listdir(os.path.join(base, "config"))))
                         if os.path.isdir(os.path.join(base, "config")) else
                         f"{tilde(base)}/ exists (no config/)")
    cands = candidate_userdata(app_ids)
    if not cands:
        lines.append("NO userData directory found in any candidate location.")
    for app_id, path in cands:
        lines.append(f"\nuserData candidate [{app_id}]: {tilde(path)}")
        for name in sorted(os.listdir(path)):
            p = os.path.join(path, name)
            if os.path.isdir(p):
                if is_denied(name):
                    lines.append(f"  [dir ] {name}/  (credential store: not opened)")
                else:
                    n, s = dir_stats(p)
                    lines.append(f"  [dir ] {name}/  files={n} bytes={s}")
            else:
                try:
                    s = os.path.getsize(p)
                except OSError:
                    s = -1
                tag = "  (not opened)" if is_denied(name) else ""
                lines.append(f"  [file] {name}  bytes={s}{tag}")
        cfg = os.path.join(path, "config.json")
        if os.path.isfile(cfg):
            try:
                with open(cfg) as f:
                    lines.append("  config.json: " + f.read(300).strip())
            except OSError:
                pass
    return lines, cands


def scan_store(store_name, store_dir, collector, ls_keys, idb_samples):
    """Inventory one store; feed JSON found to the collector."""
    files = hits = 0
    total = 0
    hit_lines, notes = [], {}
    regex_cms = set()
    for root, dirs, fnames in os.walk(store_dir):
        dirs[:] = [d for d in dirs if not is_denied(d)]
        for fname in sorted(fnames):
            if is_denied(fname):
                continue
            path = os.path.join(root, fname)
            rel = os.path.relpath(path, store_dir)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            files += 1
            total += size
            if size > MAX_SCAN_FILE or size == 0:
                continue
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            blobs = []  # (label, bytes, is_local_storage_value)
            extra = ""
            sc = parse_simple_cache(data) if data[:8] == struct.pack("<Q", SC_INITIAL) else None
            if sc is not None:
                hv = header_values(sc["meta"])
                notes[f"simple-cache layout {sc['layout']}"] = notes.get(f"simple-cache layout {sc['layout']}", 0) + 1
                body = sc["body"]
                dec_note = "no-body"
                if body is not None:
                    body, dec_note = decode_body(body, hv.get("content-encoding"),
                                                 already_decoded=store_name in ("CacheStorage", "SW ScriptCache"))
                notes[f"encoding {dec_note}"] = notes.get(f"encoding {dec_note}", 0) + 1
                extra = (f" url={sanitize_url(sc['key'])} type={hv.get('content-type', '?')}"
                         f" enc={dec_note}")
                if body:
                    blobs.append(("body", body, False))
                if "graphql" in sc["key"].lower():
                    notes["graphql entries"] = notes.get("graphql entries", 0) + 1
            else:
                items = None
                try:
                    items = leveldb_items(path, data)
                except Exception as e:
                    notes[f"leveldb parse error {e.__class__.__name__}"] = notes.get(
                        f"leveldb parse error {e.__class__.__name__}", 0) + 1
                if items is not None:
                    notes["leveldb files parsed"] = notes.get("leveldb files parsed", 0) + 1
                    for k, v in items:
                        if store_name == "Local Storage":
                            if v[:1] == b"\x00":
                                sval = v[1:].decode("utf-16-le", "ignore")
                            elif v[:1] == b"\x01":
                                sval = v[1:].decode("latin-1", "ignore")
                            else:
                                sval = v.decode("utf-8", "ignore")
                            kname = k.decode("latin-1", "ignore").replace("\x00", "|").replace("\x01", "")
                            ls_keys.setdefault(kname, len(v))
                            blobs.append(("ls:" + kname, sval.encode("utf-8"), True))
                        else:
                            blobs.append(("kv", v, False))
                            if store_name == "IndexedDB" and markers_in(v):
                                obj = v8_try_decode(v)
                                if obj is not None:
                                    collector.add_doc(obj, "IndexedDB(v8)")
                                    notes["idb values decoded via v8"] = notes.get("idb values decoded via v8", 0) + 1
                                elif len(idb_samples) < 2:
                                    idb_samples.append((rel, v))
                else:
                    blobs.append(("raw", data, False))
            found = set()
            for label, blob, _is_ls in blobs:
                fm = markers_in(blob)
                if not fm:
                    continue
                found |= fm
                for txt in text_views(blob):
                    for m in re.finditer(r'cmsId["\']?\s*[:=]\s*["\']?(\d{3,})', txt):
                        regex_cms.add(m.group(1))
                    if "variants" in fm:
                        for doc in find_json_objects(txt):
                            collector.add_doc(doc, store_name)
            if found:
                hits += 1
                hit_lines.append(f"  HIT {rel} bytes={size} markers={sorted(found)}{extra}")
    lines = [f"[{store_name}] {tilde(store_dir)}",
             f"  files={files} bytes={total} files_with_markers={hits}"]
    for k in sorted(notes):
        lines.append(f"  note: {k} = {notes[k]}")
    if regex_cms:
        lines.append(f"  distinct cmsId values seen by regex (any context): {len(regex_cms)}")
    lines += hit_lines[:30]
    if len(hit_lines) > 30:
        lines.append(f"  ... {len(hit_lines) - 30} more hit files")
    return lines, regex_cms


def other_files_scan(userdata, collector):
    """Look for markers in userData files outside the known stores."""
    known = {os.path.join(userdata, p) for _, p in STORES}
    lines = []
    for root, dirs, fnames in os.walk(userdata):
        dirs[:] = [d for d in dirs if not is_denied(d) and os.path.join(root, d) not in known]
        for fname in fnames:
            if is_denied(fname):
                continue
            path = os.path.join(root, fname)
            try:
                if os.path.getsize(path) > MAX_SCAN_FILE:
                    continue
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            fm = markers_in(data)
            if fm:
                lines.append(f"  HIT {os.path.relpath(path, userdata)} bytes={len(data)} markers={sorted(fm)}")
                if "variants" in fm:
                    for txt in text_views(data):
                        for doc in find_json_objects(txt):
                            collector.add_doc(doc, "other:" + fname)
    return lines or ["  (no marker hits outside the known stores)"]


_RE_EXCERPT_ID = re.compile(
    r"(?i)((?:user|session|subsession|client|request|device|server|account|install)_?id"
    r"|email|token|jwt|huid|serverid)([^A-Za-z0-9]{1,4})[^\s\"'·{}]+")
_RE_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def strings_excerpt(blob, width=1200):
    """Printable-strings view around the first marker (UTF-8 and UTF-16LE)."""
    out = []
    for enc_name, txt in (("utf8/latin1", blob.decode("latin-1", "ignore")),
                          ("utf16le", blob.decode("utf-16-le", "ignore")),
                          ("utf16le+1", blob[1:].decode("utf-16-le", "ignore"))):
        idx = min([i for i in (txt.find(m) for m in MARKERS) if i >= 0], default=-1)
        if idx < 0:
            continue
        seg = txt[max(0, idx - width // 2): idx + width // 2]
        seg = "".join(ch if ch.isprintable() else "·" for ch in seg)
        seg = re.sub("·{3,}", "···", seg)
        seg = _RE_EXCERPT_ID.sub(lambda m: m.group(1) + "<redacted>", seg)
        seg = _RE_UUID.sub("<uuid>", seg)
        out.append(f"    [{enc_name}] {seg}")
    return out


# ──────────────────────────────────────────────
# Steam shortcuts (read-only summary)
# ──────────────────────────────────────────────
def parse_shortcuts_vdf(data):
    pos = 0

    def rstr():
        nonlocal pos
        end = data.index(b"\x00", pos)
        s = data[pos:end].decode("utf-8", "replace")
        pos = end + 1
        return s

    def rmap():
        nonlocal pos
        res = {}
        while pos < len(data):
            t = data[pos]
            pos += 1
            if t == 8:
                return res
            k = rstr()
            if t == 0:
                res[k] = rmap()
            elif t == 1:
                res[k] = rstr()
            elif t == 2:
                res[k] = struct.unpack("<i", data[pos:pos + 4])[0]
                pos += 4
            else:
                raise ValueError(f"vdf type {t}")
        return res

    pos = 1
    rstr()
    return rmap()


def section_steam():
    lines = []
    seen = set()
    for base in ("~/.local/share/Steam/userdata", "~/.steam/steam/userdata"):
        base = os.path.expanduser(base)
        if not os.path.isdir(base):
            continue
        real = os.path.realpath(base)
        if real in seen:
            continue
        seen.add(real)
        for uid in sorted(os.listdir(base)):
            f = os.path.join(base, uid, "config", "shortcuts.vdf")
            if not os.path.isfile(f):
                continue
            try:
                with open(f, "rb") as fh:
                    sc = parse_shortcuts_vdf(fh.read())
            except Exception as e:
                lines.append(f"userdata/<id>/config/shortcuts.vdf: parse error {e}")
                continue
            gfn = []
            for _k, s in sc.items():
                tags = s.get("tags", {}) if isinstance(s.get("tags"), dict) else {}
                lo = str(s.get("LaunchOptions", ""))
                exe = str(s.get("Exe", s.get("exe", "")))
                if any(str(t).lower() == "geforce now" for t in tags.values()) or \
                        re.search(r"geforce|hmlendea|nvidia", lo + exe, re.I):
                    gfn.append(s)
            lines.append(f"userdata/<id>/config/shortcuts.vdf: {len(sc)} shortcuts, "
                         f"{len(gfn)} GFN-related; backups present: "
                         f"{sorted(x for x in os.listdir(os.path.dirname(f)) if 'shortcuts' in x)}")
            kinds = {}
            for s in gfn:
                lo = str(s.get("LaunchOptions", ""))
                kind = ("direct-start" if "--direct-start" in lo else
                        "url-route" if "--url-route" in lo else "other")
                kinds[kind] = kinds.get(kind, 0) + 1
            lines.append(f"  GFN launch styles: {kinds}")
            for s in gfn[:4]:
                lines.append("  example: " + json.dumps({
                    k: s.get(k) for k in ("AppName", "Exe", "StartDir", "LaunchOptions",
                                          "FlatpakAppID", "tags")}, ensure_ascii=False))
    return lines or ["no Steam userdata/*/config/shortcuts.vdf found"]


# ──────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default="gfn_recon_report.txt")
    args = ap.parse_args()

    rep = Report()
    rep.section("0. Environment", section_env(), 2500)
    fl_lines, app_ids = section_flatpak()
    rep.section("1. Flatpak apps", fl_lines, 3500)
    ud_lines, cands = section_userdata(app_ids)
    rep.section("2. userData directories", ud_lines, 5000)

    collector = GameCollector()
    inv, ls_keys, idb_samples, all_regex = [], {}, [], set()
    for _app_id, ud in cands:
        inv.append(f"## userData {tilde(ud)}")
        for store_name, rel in STORES:
            d = os.path.join(ud, rel)
            if not os.path.isdir(d):
                inv.append(f"[{store_name}] (absent)")
                continue
            lines, rcms = scan_store(store_name, d, collector, ls_keys, idb_samples)
            inv += lines
            all_regex |= rcms
        inv.append("[other userData files]")
        inv += other_files_scan(ud, collector)
    rep.section("3. Storage inventory (markers: " + ", ".join(MARKERS) + ")", inv, 14000)

    gfn_keys = [k for k in ls_keys if "geforcenow" in k.lower() or "nvidia" in k.lower()]
    ls_lines = [f"{len(ls_keys)} Local Storage keys total; {len(gfn_keys)} for NVIDIA/GFN origins"]
    for k in sorted(gfn_keys)[:60]:
        kk = re.sub(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}", "<uuid>", k)
        ls_lines.append(f"  {kk[:140]}  (value bytes={ls_keys[k]})")
    rep.section("3b. Local Storage key names (values not shown)", ls_lines, 4000)

    owned = {v: r for v, r in collector.variants.items() if r["owned_by"] and v.isdigit()}
    owned_games = {r["game"] for r in owned.values()}
    gl = [f"game objects found (dicts with a 'variants' list): {len(collector.games)}",
          f"distinct variants: {len(collector.variants)}",
          f"variants with a '...selected' == true field: {len(owned)} "
          f"(distinct games: {len(owned_games)})",
          f"distinct cmsId values seen by regex in any context: {len(all_regex)}",
          "", "ownership-like fields in variants (path -> value counts):"]
    for p, vals in sorted(collector.ownership_paths.items()):
        gl.append(f"  {p}: {dict(sorted(vals.items(), key=lambda x: -x[1])[:6])}")
    gl += ["", "variant schema (flattened key -> types):"]
    for k, types in sorted(collector.variant_schema.items())[:80]:
        gl.append(f"  {k}: {types}")
    gl += ["", "game schema (flattened key -> types, first 60):"]
    for k, types in sorted(collector.game_schema.items())[:60]:
        gl.append(f"  {k}: {types}")
    gl += ["", "owned variants (cmsId | store | title | ownership field | sources):"]
    for vid, r in sorted(owned.items(), key=lambda x: x[1]["title"].lower())[:250]:
        gl.append(f"  {vid} | {r['store']} | {r['title']} | {','.join(sorted(r['owned_by']))}"
                  f" | {','.join(sorted(r['sources']))}")
    if len(owned) > 250:
        gl.append(f"  ... {len(owned) - 250} more")
    rep.section("4. Library / owned games", gl, 16000)

    samples = []
    ranked = sorted(collector.games.values(),
                    key=lambda g: (g["title"] == "", -int(any(
                        r["owned_by"] for r in collector.variants.values()
                        if r["game"] == str(g["obj"].get("id") or g["title"])))))
    for g in ranked[:3]:
        txt = json.dumps(redact_obj(g["obj"]), indent=1, ensure_ascii=False)
        if len(txt) > 4500:
            txt = txt[:4500] + "\n...<sample truncated>"
        samples.append(f"--- sample from {sorted(g['sources'])} ---\n{txt}")
    if not samples:
        samples.append("(no JSON game objects found)")
    for rel, v in idb_samples:
        samples.append(f"--- IndexedDB value not decodable as V8 object: {rel} "
                       f"(bytes={len(v)}, head={v[:16].hex()}) ---")
        samples += strings_excerpt(v)
    rep.section("5. Sample game objects (redacted)", samples, 14000)

    rep.section("6. Steam shortcuts (read-only summary)", section_steam(), 3500)

    out_path = os.path.abspath(args.out)
    header = ("GFN Sync recon report - read-only scan of the gfn-electron data.\n"
              "Redacted automatically; please skim it before pasting.\n")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(header + rep.text())
    print(f"Report written: {out_path} ({os.path.getsize(out_path)} bytes)")


if __name__ == "__main__":
    sys.exit(main())
