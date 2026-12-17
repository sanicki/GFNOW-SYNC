#!/usr/bin/env python3
"""
steam_collections_recon.py — read-only look at where this Steam client keeps
its collections, so GFN Sync can add a "GeForce NOW" collection in the same
format Steam itself writes.

Before running:
  1. In Steam, create a collection named  GFN Probe  and add 1-2 of your
     GeForce NOW shortcuts plus one ordinary Steam game to it.
     Check in Steam that the GFN game really shows inside the collection.
  2. Exit Steam completely (Steam writes these files on exit).
Then:
  python3 tools/steam_collections_recon.py [--steam-user ID]

It reads only:
  - <profile>/config/shortcuts.vdf       (GFN shortcuts: name and appid)
  - <profile>/config/cloudstorage/*.json (collection entries are summarized;
    every other entry shows only its key, metadata and value size)
  - <profile>/config/localconfig.vdf     (only a "user-collections" value, if any)
  - <steam>/config/htmlcache/**/Local Storage/leveldb/*.ldb|*.log: only keys that
    mention cloud-storage-namespace or user-collections are summarized, the
    same way. Credential stores (Cookies, Login Data, ...) are never opened.
It writes steam_collections_report.txt in the current folder. Paste that file back.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gfn_common import (  # noqa: E402
    find_active_steam_user, get_steam_roots, parse_binary_vdf, parse_text_vdf,
    gfn_game_cms_id, sc_get, is_steam_running,
)
from gfn_recon import is_denied, leveldb_items  # noqa: E402

REPORT_NAME = "steam_collections_report.txt"
PROBE_NAME = "GFN Probe"
META_FIELDS = ("key", "timestamp", "version", "is_deleted", "conflictResolutionMethod",
               "strMethodId")
SAMPLE = 8

_RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_RE_JWT = re.compile(r"eyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*")
_RE_OPAQUE = re.compile(r"[A-Za-z0-9+/_=-]{40,}")


def redact_path(trail):
    return "/".join(redact(part) for part in str(trail).split("/"))


def redact(text):
    text = _RE_JWT.sub("<redacted-jwt>", str(text))
    text = _RE_EMAIL.sub("<redacted-email>", text)
    return _RE_OPAQUE.sub("<redacted-opaque>", text)


def appid_forms(appid):
    """The ways a shortcut's appid could appear in a collection."""
    unsigned = appid & 0xFFFFFFFF
    signed = unsigned - (1 << 32) if unsigned >= 1 << 31 else unsigned
    return {"unsigned": unsigned, "signed": signed, "gameid64": (unsigned << 32) | 0x02000000}


def gfn_shortcuts(user_dir):
    path = os.path.join(user_dir, "config", "shortcuts.vdf")
    try:
        with open(path, "rb") as f:
            vdf = parse_binary_vdf(f.read())
    except OSError as e:
        return None, f"cannot read shortcuts.vdf: {e.strerror}"
    if not vdf or "shortcuts" not in vdf:
        return None, "shortcuts.vdf could not be parsed"
    out, others = [], 0
    for sc in vdf["shortcuts"].values():
        cms = gfn_game_cms_id(sc)
        if cms:
            out.append((sc_get(sc, "appname", "?"), int(sc_get(sc, "appid", 0) or 0), cms))
        else:
            others += 1
    return (out, others), None


def describe_collection(value_text, form_index):
    """Summarize one user-collections value. form_index: {number: (form, title)}."""
    lines = []
    try:
        col = json.loads(value_text)
    except (ValueError, TypeError):
        return [f"      value: not JSON ({len(value_text or '')} chars)"]
    if not isinstance(col, dict):
        return [f"      value: JSON {type(col).__name__}, not an object"]
    lines.append(f"      value fields: {sorted(col)}")
    for field in ("id", "name"):
        if field in col:
            lines.append(f"      {field}: {redact(col[field])!r}")
    for field in ("added", "removed"):
        items = col.get(field)
        if not isinstance(items, list):
            if field in col:
                lines.append(f"      {field}: {type(items).__name__}")
            continue
        types = sorted({type(x).__name__ for x in items})
        lines.append(f"      {field}: {len(items)} item(s), types {types}, "
                     f"first {SAMPLE}: {items[:SAMPLE]}")
        hits = [(x, *form_index[x]) for x in items if x in form_index]
        if hits:
            lines.append(f"      {field} matching GFN shortcuts: {len(hits)}")
            for x, form, title in hits[:SAMPLE]:
                lines.append(f"        {x} = {form} appid of {title!r}")
        big = sum(1 for x in items if isinstance(x, int) and x >= 1 << 31)
        if big:
            lines.append(f"      {field} numbers >= 2^31 (non-Steam style): {big}")
    if "filterSpec" in col:
        lines.append(f"      filterSpec: {redact(json.dumps(col['filterSpec']))[:300]}")
    return lines


def _is_pair_list(data):
    return isinstance(data, list) and all(
        isinstance(x, list) and len(x) == 2 and isinstance(x[0], str) for x in data)


def _safe_scalar_list(data):
    """True for small lists of numbers/short plain strings (e.g. namespace lists)."""
    flat = []

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
        else:
            flat.append(x)
    walk(data)
    return len(flat) <= 50 and all(
        isinstance(x, (int, float, bool)) or x is None
        or (isinstance(x, str) and re.fullmatch(r"[\w.-]{0,32}", x)) for x in flat)


def describe_cloudstorage_file(path, form_index):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return [f"    not readable as JSON: {type(e).__name__}"]
    return describe_namespace_data(data, form_index)


def describe_namespace_data(data, form_index):
    lines = []
    if _is_pair_list(data):
        lines.append(f"    format: list of [key, entry] pairs, {len(data)} entries")
        prefixes = {}
        for key, _entry in data:
            p = key.split(".", 1)[0]
            prefixes[p] = prefixes.get(p, 0) + 1
        lines.append(f"    key prefixes: {prefixes}")
        for key, entry in data:
            is_col = key.startswith("user-collections.")
            lines.append(f"    - key {redact(key)!r}")
            if not isinstance(entry, dict):
                lines.append(f"      entry: {type(entry).__name__}")
                continue
            lines.append(f"      entry fields: {sorted(entry)}")
            meta = {k: entry[k] for k in META_FIELDS if k in entry and k != "key"}
            if entry.get("key") not in (None, key):
                meta["key(differs)"] = redact(entry["key"])
            lines.append(f"      meta: {meta}")
            value = entry.get("value")
            if is_col and value is not None:
                lines.extend(describe_collection(value, form_index))
            elif value is not None:
                lines.append(f"      value: {type(value).__name__}, {len(str(value))} chars (not shown)")
    elif _safe_scalar_list(data):
        lines.append(f"    format: small list, verbatim: {json.dumps(data)}")
    elif isinstance(data, dict):
        lines.append(f"    format: object with keys {[redact(k) for k in list(data)[:30]]} (values not shown)")
    else:
        lines.append(f"    format: {type(data).__name__} (not shown)")
    return lines


LS_MARKERS = ("cloud-storage-namespace", "user-collections")


def _ls_text(raw):
    """Chromium Local Storage strings: 0x00 + UTF-16LE, or 0x01 + Latin-1."""
    if raw[:1] == b"\x00":
        return raw[1:].decode("utf-16-le", "replace")
    if raw[:1] == b"\x01":
        return raw[1:].decode("latin-1")
    return raw.decode("latin-1")


def _ls_key_text(key):
    """Key layout: '_' + origin + 0x00 + string (0x01 + latin-1 or 0x00 + UTF-16)."""
    origin, sep, rest = key.partition(b"\x00")
    return origin.decode("latin-1") + ("|" + _ls_text(rest) if sep else "")


def find_localstorage_dirs(roots):
    found = []
    for root in roots:
        hc = os.path.join(root, "config", "htmlcache")
        for dirpath, dirnames, _files in os.walk(hc):
            dirnames[:] = [d for d in dirnames if not is_denied(d)]
            if (os.path.basename(dirpath) == "leveldb"
                    and os.path.basename(os.path.dirname(dirpath)) == "Local Storage"):
                found.append(dirpath)
    return found


def scan_htmlcache(roots, form_index):
    lines = []
    dirs = find_localstorage_dirs(roots)
    if not dirs:
        return ["  no Local Storage leveldb folder found"]
    for d in dirs:
        lines.append(f"  folder: {redact_path(os.path.relpath(d, os.path.dirname(os.path.dirname(d))))}")
        files = sorted((f for f in os.listdir(d) if re.fullmatch(r"\d+\.(ldb|log)", f)),
                       key=lambda f: os.path.getmtime(os.path.join(d, f)))
        total = 0
        for name in files:
            if is_denied(name):
                continue
            path = os.path.join(d, name)
            try:
                with open(path, "rb") as f:
                    items = leveldb_items(path, f.read()) or []
            except (OSError, ValueError) as e:
                lines.append(f"  {name}: unreadable ({type(e).__name__})")
                continue
            total += len(items)
            for key, val in items:
                ktext = _ls_key_text(key)
                if not any(m in ktext for m in LS_MARKERS):
                    continue
                st = os.stat(path)
                lines.append(f"  {name} ({time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}): "
                             f"key {redact(ktext)!r}, value {len(val)} bytes")
                text = _ls_text(val)
                try:
                    data = json.loads(text)
                except ValueError:
                    lines.append("    value is not JSON")
                    continue
                lines.extend(describe_namespace_data(data, form_index))
        lines.append(f"  {len(files)} file(s), {total} record(s) read in total")
    return lines


def find_localconfig_collections(user_dir):
    path = os.path.join(user_dir, "config", "localconfig.vdf")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            tree = parse_text_vdf(f.read())
    except OSError:
        return None, "localconfig.vdf not found"
    found = []

    def walk(node, trail):
        if isinstance(node, dict):
            for k, v in node.items():
                if k.lower() == "user-collections":
                    found.append(("/".join(trail + [k]), v))
                else:
                    walk(v, trail + [k])
    walk(tree, [])
    return found, None


def build_report(override=None):
    out = []
    w = out.append
    w("== GFN Sync: Steam collections recon ==")
    w(f"time: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    w(f"steam running: {is_steam_running()}  (should be False: exit Steam first)")
    user_dir, steam3, notes = find_active_steam_user(override)
    if not user_dir:
        w("no Steam profile found:")
        out.extend(f"  {n}" for n in notes)
        return "\n".join(out)
    w(f"profile: userdata/{os.path.basename(user_dir)}")
    w(f"steam roots: {len(get_steam_roots())}")

    w("\n== 1. GFN shortcuts (shortcuts.vdf) ==")
    res, err = gfn_shortcuts(user_dir)
    form_index = {}
    if err:
        w(f"  {err}")
    else:
        gfn, others = res
        w(f"  {len(gfn)} GFN shortcut(s), {others} other shortcut(s)")
        for title, appid, cms in gfn:
            forms = appid_forms(appid)
            for form, num in forms.items():
                form_index[num] = (form, title)
            w(f"  - {title!r} cmsId {cms}: " + ", ".join(f"{k} {v}" for k, v in forms.items()))

    w("\n== 2. config/cloudstorage ==")
    cs_dir = os.path.join(user_dir, "config", "cloudstorage")
    if not os.path.isdir(cs_dir):
        w("  folder not found")
    else:
        for name in sorted(os.listdir(cs_dir)):
            path = os.path.join(cs_dir, name)
            st = os.stat(path)
            w(f"  {name}  {st.st_size} bytes  modified "
              f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}")
            if os.path.isfile(path) and name.endswith(".json"):
                out.extend(describe_cloudstorage_file(path, form_index))
    probe_seen = any(f"name: {PROBE_NAME!r}" in line for line in out)
    w(f"\n  '{PROBE_NAME}' collection found: {probe_seen}")

    w("\n== 3. localconfig.vdf user-collections ==")
    found, err = find_localconfig_collections(user_dir)
    if err:
        w(f"  {err}")
    elif not found:
        w("  no user-collections key")
    for trail, value in found or []:
        w(f"  at {redact_path(trail)}: {type(value).__name__}, {len(str(value))} chars")
        if isinstance(value, str):
            try:
                cols = json.loads(re.sub(r"\\(.)", r"\1", value))   # VDF escapes quotes
            except ValueError:
                cols = None
                w("    value is not JSON")
            if isinstance(cols, dict):
                w(f"    JSON object with {len(cols)} key(s)")
                for cid, col in list(cols.items())[:20]:
                    w(f"    collection key {redact(cid)!r}")
                    if isinstance(col, dict):
                        out.extend(describe_collection(json.dumps(col), form_index))
                    else:
                        w(f"      {type(col).__name__}: {redact(json.dumps(col))[:200]}")
            elif cols is not None:
                w(f"    JSON {type(cols).__name__}")

    w("\n== 4. htmlcache Local Storage (collection keys only) ==")
    out.extend(scan_htmlcache(get_steam_roots(), form_index))

    return "\n".join(out)


def main(argv):
    override = None
    if "--steam-user" in argv:
        i = argv.index("--steam-user")
        override = argv[i + 1] if i + 1 < len(argv) else None
    report = build_report(override)
    print(report)
    with open(REPORT_NAME, "w", encoding="utf-8") as f:
        f.write(report + "\n")
    print(f"\nWrote {os.path.abspath(REPORT_NAME)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
