#!/usr/bin/env python3
"""
gfn_steam_art.py — find a GFN game's Steam app and Steam's official artwork.

GeForce NOW's library data has no Steam appid (a Steam variant's id is a GFN
cmsId), so the Steam app is found by title:
  1. Steam store search (no key):
       https://store.steampowered.com/api/storesearch/?term=<title>&l=english&cc=US
       -> {"total": n, "items": [{"type": "app", "name": ..., "id": <appid>}, ...]}
  2. A candidate is accepted only if its normalized name equals the game's
     normalized title (exact), or, failing that, if exactly one candidate matches
     after dropping generic edition words (loose). When that finds nothing, the
     store is searched again with the title cut at " - " / " – " / " — " (Steam's
     search returns nothing for some long edition titles), and a candidate whose
     name equals the full or the cut title is accepted ("base title").
     Otherwise: no match, and the game keeps its current art.
     ~/.config/gfn-sync/steam_appids.json can pin {"<cmsId>": <appid>} or skip a
     game with {"<cmsId>": 0}; BUILTIN_APPIDS covers known cases.
  3. Artwork list (no key):
       https://api.steampowered.com/IStoreBrowseService/GetItems/v1?input_json=...
       with data_request.include_assets -> store_items[].assets, whose
       asset_url_format ("steam/apps/<id>/<hash>/${FILENAME}?t=...") is joined to
       https://shared.steamstatic.com/store_item_assets/.

Verified on a real device (tools/steam_art_recon.py report, 2026-12-17): store
search and GetItems answer as above; library_capsule_2x is 600x900,
library_hero_2x 3840x1240, header 460x215 (header_2x on some apps); there is no
logo field, but steam/apps/<id>/logo.png serves a 640x360 PNG; Steam's
appcache/librarycache/<appid>/ holds the 1x files (header.jpg,
library_600x900.jpg, library_hero.jpg, logo.png, sometimes under a hash folder).
Requests send only game titles and appids, with a generic User-Agent.
"""

import json
import os
import re
import shutil
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

STORE_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
GET_ITEMS_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1"
ASSET_BASE_URL = "https://shared.steamstatic.com/store_item_assets/"
LEGACY_ASSET_URL = ASSET_BASE_URL + "steam/apps/{appid}/{filename}"
USER_AGENT = "gfn-sync"
OVERRIDES_PATH = "~/.config/gfn-sync/steam_appids.json"

# Steam grid suffix -> asset fields to try in order, and the legacy file name.
# "" = wide capsule, "p" = portrait capsule.
ART_SLOTS = [
    ("p", ["library_capsule_2x", "library_capsule"], "library_600x900.jpg"),
    ("", ["header_2x", "header"], "header.jpg"),
    ("_hero", ["library_hero_2x", "library_hero"], "library_hero.jpg"),
    ("_logo", [], "logo.png"),
]

# GFN cmsId -> Steam appid where search can't decide (from the device report).
BUILTIN_APPIDS = {
    "100480411": 632470,   # Disco Elysium -> Disco Elysium - The Final Cut (only edition on Steam)
    "100080711": 203160,   # Tomb Raider (2013): not in the top store search results
}

# Words dropped for the loose comparison only.
_LOOSE_DROP = re.compile(
    r"\b(the|standard|digital|pc|steam|windows|edition|version)\b")


def normalize_title(title):
    """Lowercase, accents and ™®© removed, punctuation to spaces, & -> and."""
    t = re.sub("[™®©℠]", "", str(title or ""))        # before NFKD turns ™ into "TM"
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("&", " and ")
    t = re.sub(r"['\u2019\u2018`]", "", t)          # don't -> dont
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def loose_title(title):
    return re.sub(r"\s+", " ", _LOOSE_DROP.sub(" ", normalize_title(title))).strip()


def search_term(title):
    """What to type into the store search: the title without trademark signs."""
    t = re.sub("[™®©℠]", "", str(title or ""))
    return re.sub(r"\s+", " ", t).strip()


def base_title(title):
    """The title before a spaced dash: 'Dragon Age: Inquisition - GOTY Edition' -> 'Dragon Age: Inquisition'."""
    return re.split(r"\s+[-\u2013\u2014]\s+", str(title or ""), maxsplit=1)[0].strip()


def choose_app(title, items, loose_ok=True):
    """Pick the Steam app for a GFN title from store search items.

    Returns (appid or None, how): how is "exact", "loose", or why nothing matched.
    """
    apps = [it for it in items or [] if isinstance(it, dict)
            and it.get("type", "app") == "app" and isinstance(it.get("id"), int)]
    if not apps:
        return None, "no search results"
    want = normalize_title(title)
    exact = [it for it in apps if normalize_title(it.get("name")) == want]
    if exact:
        return exact[0]["id"], "exact"
    if not loose_ok:
        return None, "no matching name"
    want_loose = loose_title(title)
    loose = [it for it in apps if want_loose and loose_title(it.get("name")) == want_loose]
    if len(loose) == 1:
        return loose[0]["id"], "loose"
    if len(loose) > 1:
        return None, f"ambiguous ({len(loose)} loose matches)"
    return None, "no matching name"


def find_app(title, get=None, sleep=None):
    """Search the store for a title. Returns (appid or None, how, items)."""
    get = get or http_get
    items, status = store_search(title, get=get)
    if items is None:
        return None, f"search failed ({status})", []
    appid, how = choose_app(title, items)
    if appid:
        return appid, how, items
    base = base_title(title)
    if not base or normalize_title(base) == normalize_title(title):
        return None, how, items
    if sleep:
        sleep(SEARCH_DELAY)
    more, _status = store_search(base, get=get)
    seen = {it.get("id") for it in items if isinstance(it, dict)}
    allitems = items + [it for it in (more or []) if isinstance(it, dict) and it.get("id") not in seen]
    appid, how2 = choose_app(title, allitems, loose_ok=False)
    if appid:
        return appid, "base title", allitems
    appid, how2 = choose_app(base, allitems, loose_ok=False)
    if appid:
        return appid, "base title", allitems
    return None, how if not more else "no matching name", allitems


SEARCH_DELAY = 0.4      # seconds between store searches


def load_overrides(path=OVERRIDES_PATH):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {str(k): int(v) for k, v in data.items()
            if str(k).isdigit() and isinstance(v, int) and v >= 0}


# ── HTTP (http_get is injectable for tests) ─────────────────
def http_get(url, timeout=20, limit=10 * 1024 * 1024):
    """GET a URL. Returns (status, body bytes); status 0 on a network error."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(limit + 1)
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def store_search(title, get=http_get):
    """Returns (items list or None, status)."""
    query = urllib.parse.urlencode({"term": search_term(title), "l": "english", "cc": "US"})
    status, body = get(f"{STORE_SEARCH_URL}?{query}")
    if status != 200:
        return None, status
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "bad json"
    items = data.get("items") if isinstance(data, dict) else None
    return (items if isinstance(items, list) else []), status


def get_assets(appids, get=http_get):
    """Returns ({appid: {"name": ..., "assets": {...}}}, status)."""
    req = {"ids": [{"appid": int(a)} for a in appids],
           "context": {"language": "english", "country_code": "US"},
           "data_request": {"include_assets": True}}
    query = urllib.parse.urlencode({"input_json": json.dumps(req, separators=(",", ":"))})
    status, body = get(f"{GET_ITEMS_URL}?{query}")
    if status != 200:
        return {}, status
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}, "bad json"
    out = {}
    for item in (data.get("response") or {}).get("store_items") or []:
        if isinstance(item, dict) and isinstance(item.get("appid"), int):
            out[item["appid"]] = {"name": item.get("name"), "assets": item.get("assets") or {}}
    return out, status


def asset_urls(appid, assets):
    """Candidate URLs per grid suffix: [(suffix, [url, ...])], newest format first."""
    fmt = (assets or {}).get("asset_url_format")
    out = []
    for suffix, fields, legacy in ART_SLOTS:
        urls = []
        for field in fields:
            name = (assets or {}).get(field)
            if fmt and isinstance(name, str) and name:
                urls.append(ASSET_BASE_URL + fmt.replace("${FILENAME}", name))
        urls.append(LEGACY_ASSET_URL.format(appid=appid, filename=legacy))
        out.append((suffix, urls))
    return out


def image_size(data):
    """(width, height) of a PNG or JPEG, else None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seglen = int.from_bytes(data[i + 2:i + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + seglen
    return None


# ── Writing Steam artwork into the grid folder ──────────────
def _is_image(data):
    return bool(data) and len(data) >= 100 and (
        data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n")


def _ext(data):
    return ".png" if data[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"


def librarycache_file(appid, legacy_name, roots):
    """Steam's own cached copy (1x) of an app image, or None."""
    for root in roots:
        d = os.path.join(root, "appcache", "librarycache", str(appid))
        if not os.path.isdir(d):
            continue
        top = os.path.join(d, legacy_name)
        if os.path.isfile(top):
            return top
        for dirpath, _dirs, files in os.walk(d):
            if legacy_name in files:
                return os.path.join(dirpath, legacy_name)
    return None


def resolve_steam_apps(entries, get=None, sleep=None, overrides=None, log=print):
    """entries: [(title, cms_id, ...)] -> {cms_id: (steam appid or None, how)}."""
    overrides = load_overrides() if overrides is None else overrides
    out = {}
    searched = 0
    for entry in entries:
        title, cms = entry[0], entry[1]
        if cms in overrides:
            out[cms] = (overrides[cms] or None, "your override" if overrides[cms] else "skipped by you")
        elif cms in BUILTIN_APPIDS:
            out[cms] = (BUILTIN_APPIDS[cms], "built-in")
        else:
            if searched and sleep:
                sleep(SEARCH_DELAY)
            searched += 1
            appid, how, _items = find_app(title, get=get, sleep=sleep)
            out[cms] = (appid, how)
        log(f"  [{'✓' if out[cms][0] else '–'}] {title}: "
            f"{'Steam app ' + str(out[cms][0]) if out[cms][0] else 'no Steam match'} ({out[cms][1]})")
    return out


def fetch_steam_artworks(grid_dir, entries, replace=False, get=None, sleep=None,
                         roots=None, overrides=None, backup_root=None, log=print):
    """Put Steam's official artwork into Steam's grid folder.

    entries: [(title, cms_id, shortcut appid (unsigned))]
    replace: overwrite existing grid images; the old files are moved to a
             backup folder first (backup_root/gfnsync-art-backup-<time>/).
    Returns (files written, {cms_id: (steam appid or None, how)}, backup dir or None).
    Slots with no Steam image are left for the GFN artwork step.
    """
    get = get or http_get
    if roots is None:
        from gfn_common import get_steam_roots
        roots = get_steam_roots()
    matches = resolve_steam_apps(entries, get=get, sleep=sleep, overrides=overrides, log=log)
    appids = sorted({a for a, _h in matches.values() if a})
    assets = {}
    for start in range(0, len(appids), 30):
        batch, _status = get_assets(appids[start:start + 30], get=get)
        assets.update(batch)
    written, backup_dir = 0, None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for title, cms, shortcut_appid in entries:
        steam_appid = matches.get(cms, (None, ""))[0]
        if not steam_appid:
            continue
        for suffix, urls in asset_urls(steam_appid, (assets.get(steam_appid) or {}).get("assets")):
            base = f"{shortcut_appid}{suffix}"
            existing = [os.path.join(grid_dir, base + e) for e in (".png", ".jpg", ".jpeg", ".webp")
                        if os.path.exists(os.path.join(grid_dir, base + e))]
            if existing and not replace:
                continue
            data = None
            for url in urls:
                status, body = get(url)
                if status == 200 and _is_image(body):
                    data = body
                    break
            if data is None:
                cached = librarycache_file(steam_appid, urls[-1].rsplit("/", 1)[-1], roots)
                if cached:
                    with open(cached, "rb") as f:
                        body = f.read()
                    data = body if _is_image(body) else None
            if data is None:
                continue
            for old in existing:
                if backup_dir is None:
                    backup_dir = os.path.join(backup_root or os.path.dirname(grid_dir),
                                              f"gfnsync-art-backup-{stamp}")
                    os.makedirs(backup_dir, exist_ok=True)
                shutil.move(old, os.path.join(backup_dir, os.path.basename(old)))
            with open(os.path.join(grid_dir, base + _ext(data)), "wb") as f:
                f.write(data)
            written += 1
    return written, matches, backup_dir
