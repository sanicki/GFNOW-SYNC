#!/usr/bin/env python3
"""
gfn_common.py — Shared module for the GeForce NOW SteamOS suite.

Contains:
- gfn-electron library extraction (Service Worker CacheStorage)
- Chromium Simple Cache entry parser (library data and artwork)
- Binary VDF reader/writer (shortcuts.vdf) and shortcut helpers
- GUI helpers (kdialog with terminal fallback)
- Steam path resolution and process checks

Backend constants (app IDs, data paths) live in gfn_config.py.
"""

import binascii
import datetime
import gzip
import json
import os
import re
import struct
try:
    import vdf as _vdf_lib
    HAS_VDF_LIB = True
except ImportError:
    HAS_VDF_LIB = False
import shutil
import subprocess
import time

import gfn_config

STEAMGRIDDB_API_BASE = "https://www.steamgriddb.com/api/v2"
CONFIG_DIR = os.path.expanduser("~/.config/gfn-sync")


# ──────────────────────────────────────────────
# Steam paths
# ──────────────────────────────────────────────
STEAM3_OFFSET = 76561197960265728

# Native Steam (SteamOS, most distros) and Flatpak Steam.
STEAM_ROOT_CANDIDATES = [
    "~/.local/share/Steam",
    "~/.steam/steam",
    "~/.steam/root",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/.var/app/com.valvesoftware.Steam/data/Steam",
]


def get_steam_roots():
    """Existing Steam root directories, de-duplicated through symlinks."""
    roots, seen = [], set()
    for cand in STEAM_ROOT_CANDIDATES:
        path = os.path.expanduser(cand)
        if not os.path.isdir(os.path.join(path, "userdata")):
            continue
        real = os.path.realpath(path)
        if real not in seen:
            seen.add(real)
            roots.append(path)
    return roots


def get_steam_user_dirs():
    """Return every Steam user directory (userdata/<steam3 id>, id 0 excluded)."""
    dirs = []
    for root in get_steam_roots():
        userdata = os.path.join(root, "userdata")
        for d in sorted(os.listdir(userdata)):
            if d.isdigit() and d != "0" and os.path.isdir(os.path.join(userdata, d)):
                dirs.append(os.path.join(userdata, d))
    return dirs


def parse_text_vdf(text):
    """Minimal text VDF parser (loginusers.vdf): nested dicts of strings."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    pos = 0

    def parse_obj():
        nonlocal pos
        obj = {}
        while pos < len(tokens):
            string, brace = tokens[pos]
            pos += 1
            if brace == "}":
                return obj
            if brace == "{":
                continue
            key = string
            if pos < len(tokens) and tokens[pos][1] == "{":
                pos += 1
                obj[key] = parse_obj()
            elif pos < len(tokens):
                obj[key] = tokens[pos][0]
                pos += 1
        return obj

    return parse_obj()


def _dir_last_used(user_dir):
    times = []
    for name in ("localconfig.vdf", "shortcuts.vdf"):
        try:
            times.append(os.path.getmtime(os.path.join(user_dir, "config", name)))
        except OSError:
            pass
    return max(times, default=0)


def find_active_steam_user(override=None):
    """
    Find the Steam profile to sync into.

    Order: explicit override (steam3 id or SteamID64) -> loginusers.vdf
    (MostRecent=1, else newest Timestamp) -> the only profile folder -> the
    most recently used profile folder.
    Returns (user_dir, steam3_id, explanation_lines).
    """
    notes = []
    roots = get_steam_roots()
    notes.append("Steam roots with userdata/: " + (", ".join(roots) or "none"))
    user_dirs = get_steam_user_dirs()
    by_id = {os.path.basename(d): d for d in user_dirs}
    notes.append("profile folders: " + (", ".join(sorted(by_id)) or "none"))

    def pick(steam3, why):
        if steam3 in by_id:
            notes.append(f"chose {steam3}: {why}")
            return by_id[steam3], steam3, notes
        notes.append(f"{why}, but userdata/{steam3} does not exist")
        return None

    if override:
        sid = str(override).strip()
        if sid.isdigit() and int(sid) > STEAM3_OFFSET:
            sid = str(int(sid) - STEAM3_OFFSET)
        found = pick(sid, "given with --steam-user")
        return found if found else (None, None, notes)

    for root in roots:
        path = os.path.join(root, "config", "loginusers.vdf")
        if not os.path.isfile(path):
            notes.append(f"no {path}")
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                users = parse_text_vdf(f.read())
            users = next((v for k, v in users.items() if k.lower() == "users"), {})
        except Exception as e:
            notes.append(f"could not parse {path}: {e}")
            continue
        accounts = []
        for sid64, info in users.items():
            if not (sid64.isdigit() and isinstance(info, dict)):
                continue
            lower = {k.lower(): v for k, v in info.items()}
            ts = lower.get("timestamp", "0")
            accounts.append((lower.get("mostrecent") == "1",
                             int(ts) if ts.isdigit() else 0, int(sid64)))
        notes.append(f"{path}: {len(accounts)} account(s), "
                     f"{sum(1 for a in accounts if a[0])} marked MostRecent")
        for _recent, _ts, sid64 in sorted(accounts, reverse=True):
            found = pick(str(sid64 - STEAM3_OFFSET), "loginusers.vdf (MostRecent, then newest Timestamp)")
            if found:
                return found

    if len(user_dirs) == 1:
        found = pick(os.path.basename(user_dirs[0]), "the only profile folder")
        if found:
            return found
    if user_dirs:
        newest = max(user_dirs, key=_dir_last_used)
        found = pick(os.path.basename(newest), "most recently used profile folder")
        if found:
            return found
    return None, None, notes


def get_active_steam_user_dir(override=None):
    """Return (user_dir, steam3_id) for the active Steam profile, or (None, None)."""
    user_dir, steam3, _notes = find_active_steam_user(override)
    return user_dir, steam3


def get_grid_dir(user_dir):
    """Return the grid artwork directory for a Steam user."""
    grid_dir = os.path.join(user_dir, "config", "grid")
    os.makedirs(grid_dir, exist_ok=True)
    return grid_dir


# ──────────────────────────────────────────────
# Chromium Simple Cache entries
# ──────────────────────────────────────────────
# Layout of a *_0 file (net/disk_cache/simple/simple_entry_format.h; both
# structs are 24 bytes, confirmed against a real gfn-electron cache):
#   SimpleFileHeader(24) | key | stream 1 (body) | SimpleFileEOF(24)
#   | stream 0 (headers/metadata) | [SHA-256 of key, 32] | SimpleFileEOF(24)
_SIMPLE_CACHE_INITIAL_MAGIC = 0xFCFB6D1BA7725C30
_SIMPLE_CACHE_EOF_MAGIC = 0xF4FA6F45970D41D8
_SC_HEADER_SIZE = 24
_SC_EOF_SIZE = 24
_SC_FLAG_KEY_SHA256 = 2


def parse_simple_cache_bytes(data):
    """Return (key, body) for a Simple Cache *_0 file, or (None, None)."""
    if len(data) < _SC_HEADER_SIZE + _SC_EOF_SIZE:
        return None, None
    if struct.unpack("<Q", data[:8])[0] != _SIMPLE_CACHE_INITIAL_MAGIC:
        return None, None
    key_length = struct.unpack("<I", data[12:16])[0]
    key_end = _SC_HEADER_SIZE + key_length
    if key_length == 0 or key_end > len(data) - _SC_EOF_SIZE:
        return None, None
    key = data[_SC_HEADER_SIZE:key_end].decode("utf-8", errors="replace")

    eof0 = len(data) - _SC_EOF_SIZE
    magic, flags, _crc, stream0_size = struct.unpack("<QIII", data[eof0:eof0 + 20])
    if magic != _SIMPLE_CACHE_EOF_MAGIC:
        return key, None
    sha_size = 32 if flags & _SC_FLAG_KEY_SHA256 else 0
    eof1 = eof0 - sha_size - stream0_size - _SC_EOF_SIZE
    if eof1 < key_end:
        return key, None
    if struct.unpack("<Q", data[eof1:eof1 + 8])[0] != _SIMPLE_CACHE_EOF_MAGIC:
        return key, None
    return key, data[key_end:eof1]


def parse_simple_cache_file(filepath):
    try:
        with open(filepath, "rb") as f:
            return parse_simple_cache_bytes(f.read())
    except OSError:
        return None, None


def normalize_cache_key(key):
    """
    Turn a cache key into a plain URL.
    HTTP cache keys look like "1/0/https://host/path" or
    "1/0/_dk_<site> <site> https://host/path"; CacheStorage keys are the URL.
    """
    if not key:
        return ""
    url = key.strip().split(" ")[-1]
    return re.sub(r"^(\d+/\d+/)+", "", url)


# ──────────────────────────────────────────────
# Game extraction (gfn-electron CacheStorage)
# ──────────────────────────────────────────────
# The GFN web app's service worker caches its GraphQL responses
# (https://apps.gxn.nvidia.com/graphql) in CacheStorage. Bodies there are
# stored already decoded, even when the saved headers still say br/gzip.
# A game is a JSON object with "title", "images" and "variants"; a variant's
# "id" is the cmsId, and the owned/launchable variant has
# gfn.library.selected == true (one per game).

def _library(variant):
    gfn = variant.get("gfn")
    library = gfn.get("library") if isinstance(gfn, dict) else None
    return library if isinstance(library, dict) else None


def _owned_variant(variant):
    """The store version GeForce NOW uses for the game (gfn.library.selected)."""
    library = _library(variant)
    return library is not None and library.get("selected") is True


# Library statuses that mean "not yours". Anything else (PLATFORM_SYNC for a store
# account link, MANUAL for a game added by hand: both seen on a real device) is
# owned, even when that store version is not the one GFN has selected.
_NOT_OWNED_STATUSES = {None, "NOT_OWNED"}


def _also_owned_variant(variant):
    library = _library(variant)
    return library is not None and library.get("status") not in _NOT_OWNED_STATUSES


def _iter_game_objects(node):
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            variants = cur.get("variants")
            if isinstance(variants, list) and isinstance(cur.get("title"), str):
                yield cur
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)


def _decode_cached_body(body):
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError):
            return None
    if b'"variants"' not in body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


_INVISIBLE_RE = re.compile("[\u200b-\u200f\u2060\ufeff]")


def clean_title(title):
    """Drop zero-width/invisible characters and collapse whitespace."""
    return " ".join(_INVISIBLE_RE.sub("", title).split())


def _extract_from_cachestorage(cachestorage_dir, all_versions=False):
    """
    Extract owned games from gfn-electron's Service Worker CacheStorage.
    Returns { cmsId: {"title", "store", "images", "game", "primary", "stores"} }:
      game:    GFN's game id (the same for every store version of a game)
      primary: True for the store version GFN has selected
      stores:  every owned store version of the game, selected first
    By default only the selected version is returned; all_versions=True adds
    the game's other owned store versions (e.g. Steam when Epic is selected).

    Responses are applied oldest first, so when the same game appears in
    several cached responses, the newest one decides which variants are owned
    and which one is selected.
    """
    entries = []
    for root, _dirs, files in os.walk(cachestorage_dir):
        for filename in files:
            if not filename.endswith("_0"):
                continue
            path = os.path.join(root, filename)
            try:
                entries.append((os.path.getmtime(path), path))
            except OSError:
                continue

    by_game = {}  # game id -> (cms_id or None, info)
    for _mtime, path in sorted(entries):
        _key, body = parse_simple_cache_file(path)
        if not body:
            continue
        doc = _decode_cached_body(body)
        if doc is None:
            continue
        for game in _iter_game_objects(doc):
            game_id = str(game.get("id") or game["title"])
            valid = [v for v in game["variants"]
                     if isinstance(v, dict) and gfn_config.is_valid_cms_id(str(v.get("id", "")))]
            selected = [v for v in valid if _owned_variant(v)]
            if not selected:
                # The newest data says nothing is selected for this game.
                if any(isinstance(v, dict) and _library(v) is not None for v in game["variants"]):
                    by_game[game_id] = []
                continue
            others = [v for v in valid if v is not selected[0] and _also_owned_variant(v)]
            images = game.get("images") if isinstance(game.get("images"), dict) else {}
            images = {k: v for k, v in images.items() if isinstance(v, str) and v.startswith("https://")}
            title = clean_title(game["title"])
            versions = [(str(v["id"]), _normalize_store_name(str(v.get("appStore", ""))))
                        for v in [selected[0]] + others]
            by_game[game_id] = [(cms, {"title": title, "store": store, "images": images,
                                       "game": game_id, "primary": i == 0,
                                       "stores": versions})
                                for i, (cms, store) in enumerate(versions)]

    out = {}
    for versions in by_game.values():
        for cms_id, info in (versions if all_versions else versions[:1]):
            out[cms_id] = info
    return out


def extract_games(userdata_dir, all_versions=False):
    """Return the owned games for a gfn-electron userData directory (see
    _extract_from_cachestorage; all_versions adds other owned store versions)."""
    cs_dir = os.path.join(userdata_dir, gfn_config.CACHESTORAGE_SUBDIR)
    if not os.path.isdir(cs_dir):
        return {}
    return _extract_from_cachestorage(cs_dir, all_versions=all_versions)


def _normalize_store_name(store):
    """Normalize store names for consistent display."""
    store_lower = store.lower().strip()
    if "steam" in store_lower:
        return "Steam"
    elif "epic" in store_lower:
        return "Epic Games"
    elif "ubisoft" in store_lower or "uplay" in store_lower:
        return "Ubisoft Connect"
    elif "xbox" in store_lower or "microsoft" in store_lower:
        return "Xbox / Microsoft"
    elif "gog" in store_lower:
        return "GOG"
    elif "battle" in store_lower:
        return "Battle.net"
    elif store_lower in ("ea", "ea app", "ea_app", "ea play") or "origin" in store_lower:
        return "EA App"
    return store if store else "Other"


# ──────────────────────────────────────────────
# Binary VDF reader / writer (via the vdf module)
# ──────────────────────────────────────────────
def parse_binary_vdf(data):
    """Parse binary VDF bytes into a Python dict."""
    if HAS_VDF_LIB:
        try:
            return _vdf_lib.binary_loads(data)
        except Exception:
            return {}
    # Built-in fallback
    pos = 0

    def read_string():
        nonlocal pos
        end = data.find(b"\x00", pos)
        if end == -1:
            return ""
        val = data[pos:end].decode("utf-8", errors="ignore")
        pos = end + 1
        return val

    def parse_map():
        nonlocal pos
        res = {}
        while pos < len(data):
            t = data[pos]
            pos += 1
            if t == 8:
                break
            key = read_string()
            if t == 0:
                res[key] = parse_map()
            elif t == 1:
                res[key] = read_string()
            elif t == 2:
                if pos + 4 <= len(data):
                    val = struct.unpack("<i", data[pos : pos + 4])[0]
                    pos += 4
                    res[key] = val
        return res

    if len(data) < 2 or data[0] != 0:
        return {}
    pos = 1
    root_key = read_string()
    return {root_key: parse_map()}


def write_binary_vdf(vdf_dict):
    """Serialize a Python dict to binary VDF."""
    if HAS_VDF_LIB:
        return _vdf_lib.binary_dumps(vdf_dict)
    # Built-in fallback (signed int32)
    out = bytearray()

    def write_string(s):
        out.extend(s.encode("utf-8"))
        out.append(0)

    def write_map(m):
        for k, v in m.items():
            if isinstance(v, dict):
                out.append(0)
                write_string(k)
                write_map(v)
            elif isinstance(v, str):
                out.append(1)
                write_string(k)
                write_string(v)
            elif isinstance(v, int):
                out.append(2)
                write_string(k)
                out.extend(struct.pack("<i", _to_signed32(v)))
        out.append(8)

    root_key = list(vdf_dict.keys())[0]
    out.append(0)
    write_string(root_key)
    write_map(vdf_dict[root_key])
    out.append(8)  # Root-level end marker (required by Steam)
    return bytes(out)


def _to_signed32(val):
    """Convert an integer to a signed int32."""
    val = val & 0xFFFFFFFF
    if val >= 0x80000000:
        val -= 0x100000000
    return val


def generate_shortcut_appid(exe, app_name):
    """
    Generate a deterministic AppID for a non-Steam shortcut.
    Standard formula: crc32(exe + app_name) | 0x80000000
    Returns a signed int32 (required by Steam).
    """
    key = (exe + app_name).encode("utf-8")
    crc = binascii.crc32(key) & 0xFFFFFFFF
    unsigned_id = crc | 0x80000000
    return _to_signed32(unsigned_id)


BACKUP_KINDS = ("sync", "cleanup", "undo")
_BACKUP_RE = re.compile(r"\.gfnsync-(sync|cleanup|undo)-(\d{8}-\d{6})(?:-(\d+))?\.bak$")


def backup_file(filepath, kind="sync"):
    """
    Create a timestamped backup copy of a file and return its path:
    <file>.gfnsync-<kind>-<YYYYmmdd-HHMMSS>.bak, where kind says which action
    made it (sync, cleanup or undo). A backup is never overwritten.
    """
    if kind not in BACKUP_KINDS:
        raise ValueError(f"unknown backup kind: {kind}")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = f"{filepath}.gfnsync-{kind}-{stamp}.bak"
    n = 1
    while os.path.exists(backup_path):
        backup_path = f"{filepath}.gfnsync-{kind}-{stamp}-{n}.bak"
        n += 1
    shutil.copyfile(filepath, backup_path)
    return backup_path


def list_backups(filepath):
    """GFN Sync backups of `filepath`, newest first: [(path, kind, stamp)]."""
    folder, base = os.path.split(filepath)
    found = []
    try:
        names = os.listdir(folder or ".")
    except OSError:
        return []
    for name in names:
        if not name.startswith(base + ".gfnsync-"):
            continue
        m = _BACKUP_RE.search(name)
        if m:
            path = os.path.join(folder, name)
            try:
                made = os.stat(path).st_mtime_ns
            except OSError:
                made = 0
            found.append((m.group(2), made, int(m.group(3) or 0), m.group(1), path))
    # newest stamp; within the same second, the file written last
    found.sort(key=lambda x: x[:3], reverse=True)
    return [(path, kind, stamp) for stamp, _made, _n, kind, path in found]


def delete_artworks(grid_dir, appid):
    """Delete the grid artwork files belonging to a shortcut appid."""
    if not appid:
        return 0
    appid_unsigned = appid & 0xFFFFFFFF
    deleted = 0
    for suffix in ("", "_hero", "_logo", "_icon", "p"):
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            path = os.path.join(grid_dir, f"{appid_unsigned}{suffix}{ext}")
            if os.path.exists(path):
                os.remove(path)
                deleted += 1
    return deleted


def _shortcut_ident(sc):
    appid = sc_get(sc, "appid", 0) or 0
    return ("appid", appid & 0xFFFFFFFF) if appid else ("name", str(sc_get(sc, "AppName", "")))


def _shortcut_label(sc):
    gfn = " [GeForce NOW]" if has_gfn_tag(sc) else ""
    return f"{sc_get(sc, 'AppName', '?')}{gfn}"


def diff_shortcuts(old, new):
    """
    Field-level diff of two shortcut lists, matched by appid (then name).
    Returns printable lines: removed, then added, then changed with its fields.
    """
    old_by = {_shortcut_ident(s): s for s in old}
    new_by = {_shortcut_ident(s): s for s in new}
    removed = sorted(f"- removed: {_shortcut_label(old_by[k])}" for k in old_by.keys() - new_by.keys())
    added = sorted(f"+ added:   {_shortcut_label(new_by[k])}" for k in new_by.keys() - old_by.keys())
    changed = []
    for key in sorted(old_by.keys() & new_by.keys(), key=str):
        la = {k.lower(): v for k, v in old_by[key].items()}
        lb = {k.lower(): v for k, v in new_by[key].items()}
        fields = [f"    {k}: {la.get(k)!r} -> {lb.get(k)!r}"
                  for k in sorted(la.keys() | lb.keys()) if la.get(k) != lb.get(k)]
        if fields:
            changed += [f"~ changed: {_shortcut_label(new_by[key])}"] + fields
    return removed + added + changed


# ──────────────────────────────────────────────
# Shortcut helpers
# ──────────────────────────────────────────────
# Steam is not consistent about key case in shortcuts.vdf (for example
# "AppName" vs "appname", "Exe" vs "exe"), so keys are matched case-insensitively.

def sc_key(shortcut, name):
    """Return the existing key in `shortcut` matching `name` (any case), or None."""
    lname = name.lower()
    for key in shortcut:
        if key.lower() == lname:
            return key
    return None


def sc_get(shortcut, name, default=None):
    key = sc_key(shortcut, name)
    return shortcut[key] if key is not None else default


def sc_set(shortcut, name, value):
    """Set a field, reusing the existing key's spelling if there is one."""
    shortcut[sc_key(shortcut, name) or name] = value


def has_gfn_tag(shortcut):
    tags = sc_get(shortcut, "tags", {})
    if not isinstance(tags, dict):
        return False
    return any(isinstance(t, str) and t.strip().lower() == gfn_config.SHORTCUT_TAG.lower()
               for t in tags.values())


_DIRECT_START_RE = re.compile(r"(?:^|\s)--direct-start\s+(\d+)(?=\s|$)")


def direct_start_cms_id(launch_options):
    """Return the cmsId from `--direct-start <digits>`, or None."""
    match = _DIRECT_START_RE.search(launch_options or "")
    return match.group(1) if match else None


def gfn_game_cms_id(shortcut):
    """cmsId of a GFN Sync game shortcut: GeForce NOW tag + --direct-start <digits>."""
    if not has_gfn_tag(shortcut):
        return None
    return direct_start_cms_id(str(sc_get(shortcut, "LaunchOptions", "")))


def merge_launch_options(existing, desired):
    """
    Keep a user/platform wrapper prefix that ends in %command% (for example
    "pocknix-game-launch %command%", "gamemoderun %command%") and replace only
    what follows it. Without such a prefix, the desired options are used as is.
    """
    existing = existing or ""
    idx = existing.find("%command%")
    if idx == -1:
        return desired
    return f"{existing[:idx + len('%command%')]} {desired}"


def build_launch_options(app_id, cms_id):
    if not gfn_config.is_valid_cms_id(cms_id):
        raise ValueError(f"invalid cmsId: {cms_id!r}")
    return f"run {app_id} --direct-start {cms_id}"


# ──────────────────────────────────────────────
# GUI helpers (kdialog + terminal fallback)
# ──────────────────────────────────────────────
def _has_kdialog():
    """Check whether kdialog is available."""
    try:
        subprocess.run(["kdialog", "--version"], capture_output=True, check=True)
        return True
    except Exception:
        return False


HAS_KDIALOG = _has_kdialog()


def gui_info(title, message):
    """Show an information message."""
    if HAS_KDIALOG:
        subprocess.run(["kdialog", "--title", title, "--msgbox", message])
    else:
        print(f"\n✅ {title}")
        print(f"   {message}\n")


def gui_error(title, message):
    """Show an error message."""
    if HAS_KDIALOG:
        subprocess.run(["kdialog", "--title", title, "--error", message])
    else:
        print(f"\n❌ {title}")
        print(f"   {message}\n")


def gui_yesno(title, question):
    """Ask a yes/no question. Return True for yes."""
    if HAS_KDIALOG:
        result = subprocess.run(
            ["kdialog", "--title", title, "--yesno", question],
            capture_output=True,
        )
        return result.returncode == 0
    else:
        print(f"\n❓ {title}")
        reply = input(f"   {question} (y/n): ").strip().lower()
        return reply in ("y", "yes")


def gui_input(title, label, default=""):
    """Ask for text input. Return the value, or None if cancelled."""
    if HAS_KDIALOG:
        result = subprocess.run(
            ["kdialog", "--title", title, "--inputbox", label, default],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        return None
    else:
        print(f"\n📝 {title}")
        val = input(f"   {label} [{default}]: ").strip()
        return val if val else (default if default else None)


def gui_checklist_stores(stores_with_counts):
    """
    Show a checklist of stores.
    stores_with_counts: dict { store_name: count }
    Returns the list of selected stores.
    """
    store_names = list(stores_with_counts.keys())

    if HAS_KDIALOG:
        args = ["kdialog", "--title", "Store selection", "--checklist",
                "Select the stores to sync:"]
        for i, store in enumerate(store_names):
            count = stores_with_counts[store]
            args.extend([str(i), f"{store}  ({count} games)", "off"])
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode != 0:
            return []  # Cancelled
        selected_indices = result.stdout.strip().replace('"', '').split()
        return [store_names[int(idx)] for idx in selected_indices if idx.isdigit()]
    else:
        # Terminal fallback
        print("\n╔══════════════════════════════════════╗")
        print("║     STORE SELECTION                  ║")
        print("╚══════════════════════════════════════╝")
        for i, store in enumerate(store_names):
            count = stores_with_counts[store]
            print(f"  [{i+1}] {store}  ({count} games)")
        print(f"\n  Commands: all | none | space-separated numbers")
        reply = input("  Your selection: ").strip().lower()
        if reply == "all":
            return store_names
        elif reply == "" or reply == "none":
            return []
        else:
            indices = []
            for token in reply.split():
                if token.isdigit():
                    idx = int(token) - 1
                    if 0 <= idx < len(store_names):
                        indices.append(idx)
            return [store_names[i] for i in indices]


def gui_checklist_games(games_by_store, already_synced=None):
    """
    Show a checklist of games grouped by store.
    games_by_store: dict { store_name: [ (cms_id, title), ... ] }
    already_synced: set of cms_ids already present in Steam (optional)
    Returns the list of selected cms_ids.
    """
    if already_synced is None:
        already_synced = set()

    # Build the flat list with visual separators
    flat_items = []  # (cms_id, display_label, store, is_synced)
    for store, game_list in games_by_store.items():
        for cms_id, title in sorted(game_list, key=lambda x: x[1].lower()):
            is_synced = cms_id in already_synced
            flat_items.append((cms_id, title, store, is_synced))

    synced_count = sum(1 for _, _, _, s in flat_items if s)
    new_count = len(flat_items) - synced_count

    if HAS_KDIALOG:
        header = "Select the games to sync:"
        if synced_count > 0:
            header += (f"\n\n({synced_count} game(s) already synced, "
                       f"{new_count} new)\n"
                       "Unchecking an [already synced] game does not remove it.\n"
                       "Use gfn_cleanup.py to remove shortcuts.")
        args = ["kdialog", "--title", "Game selection", "--checklist", header]
        for cms_id, title, store, is_synced in flat_items:
            if is_synced:
                label = f"[{store}]  {title}  [already synced]"
            else:
                label = f"[{store}]  {title}"
            args.extend([cms_id, label, "off"])
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode != 0:
            return []  # Cancelled
        selected = result.stdout.strip().replace('"', '').split()
        return selected
    else:
        # Terminal fallback
        print("\n╔══════════════════════════════════════╗")
        print("║     GAME SELECTION                   ║")
        print("╚══════════════════════════════════════╝")
        if synced_count > 0:
            print(f"\n  ℹ️  {synced_count} game(s) already synced (marked ✓)")
            print("  ℹ️  Leaving an already-synced game unselected does not remove it.")
            print("      Use gfn_cleanup.py to remove shortcuts.")
        current_store = None
        idx_map = {}
        new_ids = []
        i = 1
        for cms_id, title, store, is_synced in flat_items:
            if store != current_store:
                current_store = store
                print(f"\n  ── {store} ──")
            suffix = "  ✓ already synced" if is_synced else ""
            print(f"  [{i}] {title}{suffix}")
            idx_map[i] = cms_id
            if not is_synced:
                new_ids.append(cms_id)
            i += 1
        print(f"\n  Commands: all | none | new (new games only) | space-separated numbers")
        reply = input(f"  Your selection: ").strip().lower()
        if reply == "all":
            return [item[0] for item in flat_items]
        elif reply == "" or reply == "none":
            return []
        else:
            selected = []
            for token in reply.split():
                if token.isdigit():
                    num = int(token)
                    if num in idx_map:
                        selected.append(idx_map[num])
            return selected


def gui_checklist_cleanup(shortcuts_list):
    """
    Show a checklist for cleanup.
    shortcuts_list: [ (index_key, app_name), ... ]
    Returns the list of selected index_keys.
    """
    if HAS_KDIALOG:
        args = ["kdialog", "--title", "GFN shortcut cleanup", "--checklist",
                "Select the shortcuts to remove:"]
        for idx_key, app_name in shortcuts_list:
            args.extend([idx_key, app_name, "on"])
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode != 0:
            return []
        return result.stdout.strip().replace('"', '').split()
    else:
        print("\n╔══════════════════════════════════════╗")
        print("║     GFN SHORTCUT CLEANUP             ║")
        print("╚══════════════════════════════════════╝")
        num_map = {}
        for i, (idx_key, app_name) in enumerate(shortcuts_list, 1):
            print(f"  [{i}] {app_name}")
            num_map[i] = idx_key
        print(f"\n  Commands: all | none | space-separated numbers")
        reply = input("  Shortcuts to remove [all]: ").strip().lower()
        if reply == "" or reply == "all":
            return [item[0] for item in shortcuts_list]
        elif reply == "none":
            return []
        else:
            selected = []
            for token in reply.split():
                if token.isdigit():
                    num = int(token)
                    if num in num_map:
                        selected.append(num_map[num])
            return selected


# ──────────────────────────────────────────────
# Steam process checks
# ──────────────────────────────────────────────
_STEAM_PROCESS_NAMES = {"steam", "steamwebhelper"}


def is_steam_running():
    """Check whether the Steam client (or its web helper) is running."""
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        pids = []
    for pid in pids:
        try:
            with open(f"/proc/{pid}/comm") as f:
                if f.read().strip() in _STEAM_PROCESS_NAMES:
                    return True
        except OSError:
            continue
    if not pids:
        try:
            return subprocess.run(["pgrep", "-x", "steam"],
                                  capture_output=True).returncode == 0
        except Exception:
            return False
    return False


def request_steam_shutdown(timeout=30):
    """Ask Steam to exit cleanly and wait. Returns True once it has exited."""
    try:
        subprocess.run(["steam", "-shutdown"], capture_output=True, timeout=10)
    except Exception:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_steam_running():
            time.sleep(2)  # let Steam finish writing its own files
            return not is_steam_running()
        time.sleep(1)
    return False


# ──────────────────────────────────────────────
# SteamGridDB (optional fallback)
# ──────────────────────────────────────────────
def load_steamgriddb_key():
    """Load the SteamGridDB API key from the config file."""
    key_file = os.path.join(CONFIG_DIR, "steamgriddb_api_key")
    if os.path.exists(key_file):
        with open(key_file, "r") as f:
            key = f.read().strip()
            if key:
                return key
    return None


def save_steamgriddb_key(key):
    """Save the SteamGridDB API key."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    key_file = os.path.join(CONFIG_DIR, "steamgriddb_api_key")
    with open(key_file, "w") as f:
        f.write(key)


def steamgriddb_request(endpoint, api_key):
    """Perform a GET request against the SteamGridDB API."""
    import urllib.request
    import json

    url = f"{STEAMGRIDDB_API_BASE}{endpoint}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            if data.get("success"):
                return data.get("data", [])
    except Exception:
        pass
    return None


def download_file(url, dest_path):
    """Download a file from a URL."""
    import urllib.request

    try:
        urllib.request.urlretrieve(url, dest_path)
        return True
    except Exception:
        return False


# ──────────────────────────────────────────────
# Native GFN artwork (no API key)
# ──────────────────────────────────────────────
def _detect_image_format(data):
    """Detect the image format from magic bytes. Return the extension or None."""
    if not data or len(data) < 12:
        return None
    if data[:3] == b'\xff\xd8\xff':
        return '.jpg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return '.png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    return None


def _strip_query(url):
    return url.split("?", 1)[0].split("#", 1)[0]


def _extract_images_from_cache(http_cache_dir):
    """
    Carve images from gfn-electron's HTTP cache (<userData>/Cache/Cache_Data).
    Returns { url: image_bytes }, indexed both with and without the query string.
    """
    images = {}
    if not http_cache_dir or not os.path.isdir(http_cache_dir):
        return images
    for filename in os.listdir(http_cache_dir):
        if not filename.endswith("_0"):
            continue
        filepath = os.path.join(http_cache_dir, filename)
        try:
            fsize = os.path.getsize(filepath)
        except OSError:
            continue
        # Skip files that are too small (<1 KB) or too large (>10 MB)
        if fsize < 1024 or fsize > 10 * 1024 * 1024:
            continue
        key, body = parse_simple_cache_file(filepath)
        if not key or not body or not _detect_image_format(body):
            continue
        url = normalize_cache_key(key)
        images[url] = body
        images.setdefault(_strip_query(url), body)
    return images


# Steam grid file name suffix -> GFN image types to try, in order.
# "" is the horizontal capsule, "p" the portrait capsule.
_ARTWORK_SLOTS = [
    ("", ["TV_BANNER", "HERO_IMAGE"]),
    ("p", ["BOX_ART", "KEY_ART", "TV_BANNER"]),
    ("_hero", ["HERO_IMAGE", "MARQUEE_HERO_IMAGE", "TV_BANNER"]),
    ("_logo", ["GAME_LOGO"]),
]


def _existing_artwork(grid_dir, basename):
    for ext in ('.png', '.jpg', '.jpeg', '.webp'):
        if os.path.exists(os.path.join(grid_dir, basename + ext)):
            return True
    return False


def _download_image(url):
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "gfn-sync"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read(10 * 1024 * 1024 + 1)
        return data if _detect_image_format(data) and len(data) >= 100 else None
    except Exception:
        return None


def fetch_native_artworks(user_dir, created_entries, appid_map, all_games, userdata_dir):
    """
    Fetch artwork using native GFN sources (no API key).

    Two-tier strategy:
      Tier 1: carve images from gfn-electron's local HTTP cache (fully offline)
      Tier 2: download from the NVIDIA CDN using the URLs in the library data

    created_entries: [(app_name, index_key, cms_id), ...]
    appid_map: { cms_id: unsigned appid }
    Returns (total_image_count, set_of_titles_without_artwork).
    """
    grid_dir = get_grid_dir(user_dir)
    total_count = 0
    missing = set()

    http_cache = (os.path.join(userdata_dir, gfn_config.HTTP_CACHE_SUBDIR)
                  if userdata_dir else None)
    print("  [*] Scanning the local cache for images...", flush=True)
    local_images = _extract_images_from_cache(http_cache)
    print(f"  [✓] {len(local_images)} cached image URL(s) found")

    downloads = {}
    total = len(created_entries)
    for i, (app_name, _idx, cms_id) in enumerate(created_entries, 1):
        appid = appid_map.get(cms_id)
        info = all_games.get(cms_id)
        if not appid or not info:
            missing.add(app_name)
            continue
        images = info.get("images", {})
        print(f"  [{i}/{total}] {app_name}...", end="", flush=True)
        count = 0
        for suffix, types in _ARTWORK_SLOTS:
            basename = f"{appid}{suffix}"
            if _existing_artwork(grid_dir, basename):
                count += 1
                continue
            for img_type in types:
                url = images.get(img_type)
                if not url:
                    continue
                data = local_images.get(url) or local_images.get(_strip_query(url))
                if data is None:
                    if url not in downloads:
                        downloads[url] = _download_image(url)
                    data = downloads[url]
                if data:
                    ext = _detect_image_format(data)
                    try:
                        with open(os.path.join(grid_dir, basename + ext), "wb") as f:
                            f.write(data)
                        count += 1
                    except OSError:
                        continue
                    break
        if count:
            total_count += count
            print(f" ✓ ({count} images)")
        else:
            missing.add(app_name)
            print(" ✗ (no artwork found)")
    return total_count, missing
