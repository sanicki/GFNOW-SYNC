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
     after dropping generic edition words (loose). Otherwise: no match, and the
     game keeps its current art. ~/.config/gfn-sync/steam_appids.json can pin
     {"<cmsId>": <appid>} or skip a game with {"<cmsId>": 0}.
  3. Artwork list (no key):
       https://api.steampowered.com/IStoreBrowseService/GetItems/v1?input_json=...
       with data_request.include_assets -> store_items[].assets, whose
       asset_url_format ("steam/apps/<id>/<hash>/${FILENAME}?t=...") is joined to
       https://shared.steamstatic.com/store_item_assets/.

These endpoints and field names are what Steam is believed to serve; the device
recon (tools/steam_art_recon.py) checks them before anything writes artwork.
Requests send only game titles and appids, with a generic User-Agent.
"""

import json
import os
import re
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
    ("", ["header"], "header.jpg"),
    ("_hero", ["library_hero_2x", "library_hero"], "library_hero.jpg"),
    ("_logo", ["library_logo_2x", "library_logo"], "logo.png"),
]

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


def choose_app(title, items):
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
    want_loose = loose_title(title)
    loose = [it for it in apps if want_loose and loose_title(it.get("name")) == want_loose]
    if len(loose) == 1:
        return loose[0]["id"], "loose"
    if len(loose) > 1:
        return None, f"ambiguous ({len(loose)} loose matches)"
    return None, "no matching name"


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
