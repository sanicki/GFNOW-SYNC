#!/usr/bin/env python3
"""
steam_art_recon.py — read-only check of how GFN Sync would find Steam's
official artwork for your GeForce NOW games. Writes no artwork.

  python3 tools/steam_art_recon.py [--steam-user ID] [--images N]

For every owned GFN game (from gfn-electron's cache) it:
  1. searches the Steam store by title and prints the candidates and the match
     decision (gfn_steam_art.choose_app);
  2. asks Steam for the matched apps' artwork list and prints its field names
     and file names;
  3. for the first N matches (default 5), downloads each candidate image into
     memory only and prints status, size and pixel dimensions;
  4. lists what Steam already cached in appcache/librarycache for those apps
     (file names and sizes only).
Network: store.steampowered.com, api.steampowered.com, shared.steamstatic.com.
Only game titles and appids are sent. It writes steam_art_report.txt in the
current folder. Paste that file back.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gfn_config  # noqa: E402
import gfn_steam_art as A  # noqa: E402
from gfn_common import extract_games, find_active_steam_user, get_steam_roots  # noqa: E402

REPORT_NAME = "steam_art_report.txt"
SEARCH_DELAY = 0.4      # seconds between store searches


def _fmt_size(data):
    size = A.image_size(data) if data else None
    return f"{size[0]}x{size[1]}" if size else "?"


def librarycache_dirs():
    out = []
    for root in get_steam_roots():
        d = os.path.join(root, "appcache", "librarycache")
        if os.path.isdir(d):
            out.append(d)
    return out


def describe_librarycache(appids):
    lines = []
    dirs = librarycache_dirs()
    if not dirs:
        return ["  appcache/librarycache not found"]
    for d in dirs:
        names = os.listdir(d)
        subdirs = [n for n in names if os.path.isdir(os.path.join(d, n))]
        files = [n for n in names if os.path.isfile(os.path.join(d, n))]
        lines.append(f"  {len(subdirs)} folder(s), {len(files)} file(s) at top level")
        flat = sorted(f for f in files if f.split("_", 1)[0].isdigit())[:5]
        if flat:
            lines.append(f"  sample top-level files: {flat}")
        for appid in appids:
            sub = os.path.join(d, str(appid))
            hits = []
            if os.path.isdir(sub):
                for dirpath, _dn, fns in os.walk(sub):
                    for fn in sorted(fns):
                        p = os.path.join(dirpath, fn)
                        with open(p, "rb") as f:
                            head = f.read(65536)
                        hits.append(f"{os.path.relpath(p, d)} ({os.path.getsize(p)} B, {_fmt_size(head)})")
            hits += [f"{f} ({os.path.getsize(os.path.join(d, f))} B)" for f in files
                     if f.startswith(f"{appid}_")]
            lines.append(f"  app {appid}: " + ("; ".join(hits) if hits else "nothing cached"))
    return lines


def build_report(argv, get=A.http_get, sleep=time.sleep):
    images_n = 5
    if "--images" in argv:
        images_n = int(argv[argv.index("--images") + 1])
    out = []
    w = out.append
    w("== GFN Sync: Steam artwork recon ==")
    w(f"time: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    app_id, userdata = gfn_config.detect_backend()
    games = extract_games(userdata) if userdata else {}
    w(f"gfn-electron: {app_id}  owned games: {len(games)}")
    override = argv[argv.index("--steam-user") + 1] if "--steam-user" in argv else None
    user_dir, _s3, _notes = find_active_steam_user(override)
    w(f"steam profile: {os.path.basename(user_dir) if user_dir else 'not found'}")
    overrides = A.load_overrides()
    w(f"overrides file: {'%d entr(ies)' % len(overrides) if overrides else 'none'}")

    w("\n== 1. Store search and match ==")
    matched, stats = [], {}
    for i, (cms, info) in enumerate(sorted(games.items(), key=lambda kv: kv[1]["title"].lower())):
        title = info["title"]
        if cms in overrides:
            appid, how = (overrides[cms] or None), "override"
            items, status = [], "skipped"
        else:
            if i:
                sleep(SEARCH_DELAY)
            items, status = A.store_search(title, get=get)
            appid, how = A.choose_app(title, items) if items is not None else (None, f"search failed ({status})")
        stats[how.split(" (")[0]] = stats.get(how.split(" (")[0], 0) + 1
        w(f"- {title!r} [{info.get('store')}] cmsId {cms}")
        w(f"    normalized {A.normalize_title(title)!r}  loose {A.loose_title(title)!r}")
        for it in (items or [])[:5]:
            w(f"    candidate {it.get('id')} {it.get('name')!r} ({it.get('type', '?')})")
        w(f"    -> {appid if appid else 'no match'} ({how})")
        if appid:
            matched.append((cms, title, appid))
    w(f"\n  summary: {stats}  matched {len(matched)}/{len(games)}")

    w("\n== 2. Artwork lists (IStoreBrowseService/GetItems) ==")
    assets = {}
    appids = [a for _c, _t, a in matched]
    for start in range(0, len(appids), 30):
        batch, status = A.get_assets(appids[start:start + 30], get=get)
        w(f"  batch {start // 30 + 1}: status {status}, {len(batch)} item(s)")
        assets.update(batch)
    fields_seen = {}
    for _c, title, appid in matched:
        a = assets.get(appid)
        if not a:
            w(f"  {appid} {title!r}: no assets returned")
            continue
        for k in a["assets"]:
            fields_seen[k] = fields_seen.get(k, 0) + 1
    w(f"  asset fields seen (count of apps): {fields_seen}")
    for _c, title, appid in matched[:images_n]:
        a = assets.get(appid)
        if a:
            w(f"  {appid} {a['name']!r}: {a['assets']}")

    w(f"\n== 3. Image downloads (first {images_n} matches, memory only) ==")
    for _c, title, appid in matched[:images_n]:
        w(f"  {appid} {title!r}")
        for suffix, urls in A.asset_urls(appid, (assets.get(appid) or {}).get("assets")):
            for url in urls:
                status, body = get(url)
                kind = "jpg" if body[:3] == b"\xff\xd8\xff" else "png" if body[:4] == b"\x89PNG" else "-"
                w(f"    slot {suffix or '(wide)'}: {status} {len(body)} B {kind} {_fmt_size(body)}  "
                  f"{url.replace(A.ASSET_BASE_URL, '…/')}")

    w("\n== 4. Steam's local librarycache (listed, not copied) ==")
    out.extend(describe_librarycache([a for _c, _t, a in matched[:images_n]]))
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
