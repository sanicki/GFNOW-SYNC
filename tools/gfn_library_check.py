#!/usr/bin/env python3
"""
gfn_library_check.py — why is a GeForce NOW game missing from GFN Sync?

Read-only and offline: it reads gfn-electron's cached library replies (the same
ones GFN Sync reads) and shows how each game is marked in them.

  python3 tools/gfn_library_check.py                 # overview
  python3 tools/gfn_library_check.py cyberpunk fifa  # full history of matching titles

GFN Sync includes a game when one of its store versions (variants) has
gfn.library.selected == true in the NEWEST cached reply that lists it. The
overview shows every game that is not included but looks like it might be
yours (a library status other than NOT_OWNED, or selected in an older reply).
It writes gfn_library_check.txt in the current folder. Paste that file back.
Titles, stores, cmsIds and library statuses are printed; nothing else.
"""
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gfn_config  # noqa: E402
from gfn_common import (  # noqa: E402
    _decode_cached_body, _iter_game_objects, clean_title, extract_games,
    normalize_cache_key, parse_simple_cache_file,
)

REPORT_NAME = "gfn_library_check.txt"
NOT_YOURS = {None, "NOT_OWNED"}


def _request_label(key):
    """A short, safe label for which request a reply answered (no ids or tokens)."""
    url = normalize_cache_key(key or "")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    for name in ("requestType", "operationName"):
        if q.get(name):
            return re.sub(r"[^A-Za-z0-9_-]", "", q[name][0])[:40]
    host = urllib.parse.urlparse(url).hostname or "?"
    return f"{host}{urllib.parse.urlparse(url).path}"[:60]


def _variant_state(v):
    gfn = v.get("gfn") if isinstance(v.get("gfn"), dict) else {}
    lib = gfn.get("library") if isinstance(gfn.get("library"), dict) else None
    return {
        "id": str(v.get("id", "")), "store": str(v.get("appStore", "")),
        "has_library": lib is not None,
        "status": (lib or {}).get("status"), "selected": (lib or {}).get("selected"),
        "play": (lib or {}).get("playStatus"), "sub": (lib or {}).get("subscription"),
    }


def collect(cachestorage_dir):
    """Every cached sighting of every game, oldest reply first.
    Returns ({game_id: {"title": str, "seen": [(mtime, label, [variant states])]}}, file count)."""
    entries = []
    for root, _dirs, files in os.walk(cachestorage_dir):
        for fn in files:
            if fn.endswith("_0"):
                p = os.path.join(root, fn)
                try:
                    entries.append((os.path.getmtime(p), p))
                except OSError:
                    pass
    games = {}
    for mtime, path in sorted(entries):
        key, body = parse_simple_cache_file(path)
        if not body:
            continue
        doc = _decode_cached_body(body)
        if doc is None:
            continue
        label = _request_label(key)
        for game in _iter_game_objects(doc):
            gid = str(game.get("id") or game["title"])
            rec = games.setdefault(gid, {"title": clean_title(game["title"]), "seen": []})
            states = [_variant_state(v) for v in game["variants"] if isinstance(v, dict)]
            rec["seen"].append((mtime, label, states))
    return games, len(entries)


def _fmt_state(s):
    if not s["has_library"]:
        return f"{s['store']} {s['id']}: no library info"
    return (f"{s['store']} {s['id']}: status={s['status']} selected={s['selected']} "
            f"play={s['play']} sub={s['sub']}")


def suspicion(rec):
    """Why a not-included game might still be yours, or None."""
    reasons = []
    ever_selected = any(s["selected"] is True for _t, _l, st in rec["seen"] for s in st)
    if ever_selected:
        reasons.append("selected in an older reply, not in the newest one")
    statuses = {s["status"] for _t, _l, st in rec["seen"] for s in st} - NOT_YOURS
    if statuses:
        reasons.append("library status " + "/".join(sorted(map(str, statuses))))
    return "; ".join(reasons) or None


def build_report(argv):
    out = []
    w = out.append
    w("== GFN Sync: library check ==")
    w(f"time: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    app_id, userdata = gfn_config.detect_backend()
    w(f"gfn-electron: {app_id}")
    if not userdata:
        w("gfn-electron data folder not found")
        return "\n".join(out)
    cs = os.path.join(userdata, gfn_config.CACHESTORAGE_SUBDIR)
    games, nfiles = collect(cs)
    included = extract_games(userdata)
    included_titles = {i["title"] for i in included.values()}
    w(f"cache files: {nfiles}   games seen in cached replies: {len(games)}   "
      f"included by GFN Sync: {len(included)}")

    status_counts = {}
    for rec in games.values():
        for _t, _l, st in rec["seen"]:
            for s in st:
                k = f"{s['status']}/selected={s['selected']}"
                status_counts[k] = status_counts.get(k, 0) + 1
    w(f"variant states seen (status/selected: count): {dict(sorted(status_counts.items()))}")
    labels = {}
    for rec in games.values():
        for _t, label, _s in rec["seen"]:
            labels[label] = labels.get(label, 0) + 1
    w(f"replies by request (game sightings): {labels}")

    w("\n== Not included, but possibly yours ==")
    flagged = 0
    for rec in sorted(games.values(), key=lambda r: r["title"].lower()):
        if rec["title"] in included_titles:
            continue
        why = suspicion(rec)
        if why:
            flagged += 1
            last = rec["seen"][-1]
            w(f"- {rec['title']!r}: {why}")
            w(f"    newest reply ({last[1]}): " + " | ".join(_fmt_state(s) for s in last[2]))
    if not flagged:
        w("  none: every game not included is marked NOT_OWNED (or has no library info) in the cache")

    terms = [t.lower() for t in argv]
    if terms:
        w("\n== Search ==")
        for term in terms:
            hits = [r for r in games.values() if term in r["title"].lower()]
            w(f"'{term}': {len(hits)} game(s) in the cache")
            if not hits:
                w("    not in gfn-electron's cache at all: open it in gfn-electron (Library or search),"
                  " close gfn-electron, then run this again")
            for rec in sorted(hits, key=lambda r: r["title"].lower()):
                w(f"  - {rec['title']!r}  included by GFN Sync: {rec['title'] in included_titles}")
                for mtime, label, st in rec["seen"]:
                    w(f"      {time.strftime('%m-%d %H:%M', time.localtime(mtime))} {label}: "
                      + " | ".join(_fmt_state(s) for s in st))
    return "\n".join(out)


def main(argv):
    report = build_report(argv)
    print(report)
    with open(REPORT_NAME, "w", encoding="utf-8") as f:
        f.write(report + "\n")
    print(f"\nWrote {os.path.abspath(REPORT_NAME)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
