#!/usr/bin/env python3
"""
gfn_common.py — Shared module for the GeForce NOW SteamOS suite.

Contains:
- Binary VDF reader/writer (shortcuts.vdf)
- GUI helpers (kdialog with terminal fallback)
- Automatic GFN backend detection (Flatpak)
- Steam path resolution
"""

import binascii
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

# ──────────────────────────────────────────────
# Supported GFN Flatpaks
# ──────────────────────────────────────────────
GFN_BACKENDS = [
    {
        "id": "com.nvidia.geforcenow",
        "name": "NVIDIA GeForce NOW (official)",
        "cache_paths": [
            "~/.var/app/com.nvidia.geforcenow/.local/state/NVIDIA/GeForceNOW/CefCache/Default/Local Storage/leveldb",
            "~/.var/app/com.nvidia.geforcenow/config/GeForceNOW/Local Storage/leveldb",
            "~/.var/app/com.nvidia.geforcenow/config/geforcenow/Local Storage/leveldb",
        ],
    },
    {
        "id": "com.github.hmlendea.gfn-electron",
        "name": "GFN Electron (community)",
        "cache_paths": [
            "~/.var/app/com.github.hmlendea.gfn-electron/config/gfn-electron/Local Storage/leveldb",
            "~/.config/gfn-electron/Local Storage/leveldb",
        ],
    },
    {
        "id": "com.github.hmlendea.geforcenow-electron",
        "name": "GeForce NOW Electron (community, legacy)",
        "cache_paths": [
            "~/.var/app/com.github.hmlendea.geforcenow-electron/config/geforcenow-electron/Local Storage/leveldb",
            "~/.config/geforcenow-electron/Local Storage/leveldb",
        ],
    },
]

STEAMGRIDDB_API_BASE = "https://www.steamgriddb.com/api/v2"
CONFIG_DIR = os.path.expanduser("~/.config/gfn-sync")


# ──────────────────────────────────────────────
# GFN backend detection
# ──────────────────────────────────────────────
def detect_gfn_backend():
    """Detect the installed GFN Flatpak; return (flatpak_id, cache_dir, name) or (None, None, None)."""
    for backend in GFN_BACKENDS:
        for cache_path in backend["cache_paths"]:
            expanded = os.path.expanduser(cache_path)
            if os.path.exists(expanded):
                return backend["id"], expanded, backend["name"]
    return None, None, None


# ──────────────────────────────────────────────
# Steam paths
# ──────────────────────────────────────────────
def get_steam_user_dirs():
    """Return the list of Steam user directories."""
    candidates = [
        os.path.expanduser("~/.steam/steam/userdata"),
        os.path.expanduser("~/.local/share/Steam/userdata"),
    ]
    for steam_dir in candidates:
        if os.path.exists(steam_dir):
            return [
                os.path.join(steam_dir, d)
                for d in os.listdir(steam_dir)
                if d.isdigit()
            ]
    return []


def get_active_steam_user_dir():
    """
    Return the active Steam profile directory (MostRecent=1).
    Parses loginusers.vdf to find the active SteamID64,
    then computes the matching Steam3 ID.
    Returns (user_dir, steam3_id) or (None, None).
    """
    STEAM3_OFFSET = 76561197960265728

    config_candidates = [
        os.path.expanduser("~/.steam/steam/config/loginusers.vdf"),
        os.path.expanduser("~/.local/share/Steam/config/loginusers.vdf"),
    ]

    active_steam64 = None
    for config_path in config_candidates:
        if not os.path.exists(config_path):
            continue
        try:
            with open(config_path, "r") as f:
                content = f.read()

            # Simple parse: look for a SteamID64 followed by MostRecent=1
            current_id = None
            for line in content.splitlines():
                stripped = line.strip().strip('"')
                # Line holding a SteamID64 (17 digits)
                if stripped.isdigit() and len(stripped) >= 17:
                    current_id = stripped
                elif "MostRecent" in line and '"1"' in line and current_id:
                    active_steam64 = int(current_id)
                    break
        except Exception:
            continue

    if not active_steam64:
        return None, None

    steam3_id = str(active_steam64 - STEAM3_OFFSET)

    userdata_candidates = [
        os.path.expanduser("~/.steam/steam/userdata"),
        os.path.expanduser("~/.local/share/Steam/userdata"),
    ]
    for userdata_dir in userdata_candidates:
        user_dir = os.path.join(userdata_dir, steam3_id)
        if os.path.exists(user_dir):
            return user_dir, steam3_id

    return None, None


def get_grid_dir(user_dir):
    """Return the grid artwork directory for a Steam user."""
    grid_dir = os.path.join(user_dir, "config", "grid")
    os.makedirs(grid_dir, exist_ok=True)
    return grid_dir


# ──────────────────────────────────────────────
# Game extraction
# ──────────────────────────────────────────────
def extract_games(flatpak_id):
    """
    Extract games from the GFN cache.
    Tries CacheStorage first (official NVIDIA client),
    then LevelDB (community clients).
    Returns a dict: { cmsId: {"title": str, "store": str, ...} }
    """
    # Try CacheStorage (official client)
    cachestorage_dirs = [
        f"~/.var/app/{flatpak_id}/.local/state/NVIDIA/GeForceNOW/CefCache/Default/Service Worker/CacheStorage",
    ]
    for cs_dir in cachestorage_dirs:
        expanded = os.path.expanduser(cs_dir)
        if os.path.exists(expanded):
            games = _extract_from_cachestorage(expanded)
            if games:
                return games

    # Fallback: LevelDB (community clients)
    for backend in GFN_BACKENDS:
        if backend["id"] == flatpak_id:
            for cache_path in backend["cache_paths"]:
                expanded = os.path.expanduser(cache_path)
                if os.path.exists(expanded):
                    games = _extract_from_leveldb(expanded)
                    if games:
                        return games

    return {}


def _extract_from_cachestorage(cachestorage_dir):
    """
    Extract games from Service Worker CacheStorage files.
    Format used by the official NVIDIA GeForce NOW client.
    Returns a dict: { variant_id: {"title", "store", "shortName", "parentGameId", "images"} }
    Only variants with "selected: true" are included.
    """
    games = {}

    for root, _, files in os.walk(cachestorage_dir):
        for filename in files:
            filepath = os.path.join(root, filename)
            try:
                with open(filepath, "rb") as f:
                    content = f.read()
                text = content.decode("utf-8", errors="ignore")

                # Skip files that don't contain game data
                if '"__typename":"GameItem"' not in text:
                    continue

                # Split by GameItem to isolate each game block
                parts = text.split('"__typename":"GameItem"')

                for part in parts[1:]:
                    # Extract game UUID (first UUID after "id":)
                    id_match = re.search(r'"id"\s*:\s*"([0-9a-f-]{36})"', part)
                    if not id_match:
                        continue
                    game_uuid = id_match.group(1)

                    # Extract title
                    title_match = re.search(r'"title"\s*:\s*"([^"]+)"', part)
                    if not title_match:
                        continue
                    title = title_match.group(1).strip()

                    # Extract image URLs
                    images = {}
                    hero_match = re.search(r'"HERO_IMAGE"\s*:\s*"([^"]+)"', part)
                    banner_match = re.search(r'"TV_BANNER"\s*:\s*"([^"]+)"', part)
                    if hero_match:
                        images["hero"] = hero_match.group(1)
                    if banner_match:
                        images["banner"] = banner_match.group(1)

                    # Additional image types (generic capture)
                    extra_img_pattern = re.finditer(
                        r'"(\w*(?:BOX_ART|KEY_ART|LOGO|TILE|ICON|STORE_IMAGE|SMALL_IMAGE)\w*)"'
                        r'\s*:\s*"(https?://[^"]+)"',
                        part,
                        re.IGNORECASE,
                    )
                    for img_match in extra_img_pattern:
                        key = img_match.group(1).lower()
                        url = img_match.group(2)
                        if "box" in key or "key" in key:
                            images.setdefault("boxArt", url)
                        elif "logo" in key:
                            images.setdefault("logo", url)
                        elif "tile" in key or "small" in key:
                            images.setdefault("tile", url)
                        elif "icon" in key:
                            images.setdefault("icon", url)

                    # Find variants with selected=true
                    variant_pattern = re.compile(
                        r'"id"\s*:\s*"(\d+)"\s*,'
                        r'.*?"shortName"\s*:\s*"([^"]*)"'
                        r'.*?"appStore"\s*:\s*"([^"]+)"'
                        r'.*?"selected"\s*:\s*(true|false)',
                        re.DOTALL,
                    )

                    # Limit search to the variants section
                    variants_start = part.find('"variants"')
                    if variants_start == -1:
                        continue
                    variants_section = part[variants_start:]

                    for var_match in variant_pattern.finditer(variants_section):
                        variant_id = var_match.group(1)
                        short_name = var_match.group(2)
                        app_store = var_match.group(3)
                        selected = var_match.group(4) == "true"

                        if selected and variant_id not in games:
                            games[variant_id] = {
                                "title": title,
                                "store": _normalize_store_name(app_store),
                                "shortName": short_name,
                                "parentGameId": game_uuid,
                                "images": images,
                            }

            except Exception:
                continue

    return games


def _extract_from_leveldb(leveldb_dir):
    """
    Scan LevelDB files to extract GFN games.
    Format used by community clients (gfn-electron).
    Returns a dict: { cmsId: {"title": str, "store": str} }
    """
    games = {}

    cms_pattern = re.compile(br'"cmsId"\s*:\s*"?([^",}\s]+)"?')
    title_pattern = re.compile(br'"title"\s*:\s*"([^"]+)"')
    store_patterns = [
        re.compile(br'"store"\s*:\s*"([^"]+)"'),
        re.compile(br'"storeName"\s*:\s*"([^"]+)"'),
        re.compile(br'"platform"\s*:\s*"([^"]+)"'),
        re.compile(br'"storeFrontName"\s*:\s*"([^"]+)"'),
    ]

    for root, _, files in os.walk(leveldb_dir):
        for filename in files:
            if not filename.endswith((".ldb", ".log")):
                continue
            filepath = os.path.join(root, filename)
            try:
                with open(filepath, "rb") as f:
                    content = f.read()

                for cms_match in cms_pattern.finditer(content):
                    cms_id = cms_match.group(1).decode("utf-8", errors="ignore").strip('"\'')
                    if not cms_id or len(cms_id) < 3:
                        continue

                    start = max(0, cms_match.start() - 500)
                    end = min(len(content), cms_match.end() + 500)
                    window = content[start:end]

                    title_match = title_pattern.search(window)
                    title = title_match.group(1).decode("utf-8", errors="ignore") if title_match else None

                    store = "Unknown"
                    for sp in store_patterns:
                        store_match = sp.search(window)
                        if store_match:
                            store = store_match.group(1).decode("utf-8", errors="ignore")
                            break

                    store = _normalize_store_name(store)

                    if title and cms_id not in games:
                        games[cms_id] = {"title": title, "store": store}

            except Exception:
                continue

    return games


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
    elif store_lower in ("ea", "ea app", "ea play") or "origin" in store_lower:
        return "EA App"
    return store if store != "Unknown" else "Other"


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


def backup_file(filepath):
    """Create a backup copy of a file."""
    backup_path = filepath + ".bak"
    shutil.copyfile(filepath, backup_path)
    return backup_path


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
# Steam management (kill / restart)
# ──────────────────────────────────────────────
def is_steam_running():
    """Check whether Steam is running."""
    try:
        result = subprocess.run(["pgrep", "-x", "steam"], capture_output=True)
        return result.returncode == 0
    except Exception:
        return False


def restart_steam():
    """Kill and restart Steam."""
    try:
        subprocess.run(["killall", "steam"], capture_output=True)
        time.sleep(3)
        subprocess.Popen(["steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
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

# Chromium Simple Cache format constants
_SIMPLE_CACHE_INITIAL_MAGIC = 0xFCFB6D1BA7725C30
_SIMPLE_CACHE_EOF_MAGIC = 0xF4FA6F45970D41D8


def get_gfn_cache_base_dir(flatpak_id):
    """Return the CEF cache base directory for the GFN Flatpak."""
    candidates = [
        f"~/.var/app/{flatpak_id}/.local/state/NVIDIA/GeForceNOW/CefCache/Default",
        f"~/.var/app/{flatpak_id}/config/GeForceNOW/CefCache/Default",
    ]
    for path in candidates:
        expanded = os.path.expanduser(path)
        if os.path.exists(expanded):
            return expanded
    return None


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


def _parse_simple_cache_entry(filepath):
    """
    Parse a Chromium Simple Cache entry file.
    Returns (url_key, body_bytes) or (None, None).

    Simple Cache format (file _0):
      SimpleFileHeader(20) | Key(key_length) | Stream1=body | Stream0=headers | ... | EOF(s)
    """
    try:
        with open(filepath, 'rb') as f:
            data = f.read()

        if len(data) < 24:
            return None, None

        # Parse SimpleFileHeader : magic(8) + version(4) + key_length(4) + key_hash(4)
        magic = struct.unpack('<Q', data[:8])[0]
        if magic != _SIMPLE_CACHE_INITIAL_MAGIC:
            return None, None

        _version, key_length, _key_hash = struct.unpack('<III', data[8:20])

        if key_length == 0 or key_length > 8192:
            return None, None

        key_end = 20 + key_length
        if key_end >= len(data):
            return None, None

        url_key = data[20:key_end].decode('utf-8', errors='ignore')

        # The body (stream 1) starts right after the key
        body_start = key_end
        body_data = None

        # Read the SimpleFileEOF (the last 20 bytes of the file)
        # In Chromium's Simple Cache format, file_0 has ONE EOF for
        # stream 0 (HTTP headers). Stream 1 (body) is computed from it.
        # Layout: [Header:20][Key][Stream1=body][Stream0=headers][SHA256?][EOF:20]
        if len(data) >= key_end + 20:
            eof_offset = len(data) - 20
            eof_magic = struct.unpack('<Q', data[eof_offset:eof_offset + 8])[0]
            if eof_magic == _SIMPLE_CACHE_EOF_MAGIC:
                eof_flags = struct.unpack('<I', data[eof_offset + 8:eof_offset + 12])[0]
                stream0_size = struct.unpack('<I', data[eof_offset + 16:eof_offset + 20])[0]
                sha256_size = 32 if (eof_flags & 2) else 0
                # stream1_size = total - header - key - stream0 - sha256 - eof
                stream1_size = len(data) - 20 - key_length - stream0_size - sha256_size - 20
                if 0 < stream1_size <= (len(data) - body_start):
                    body_data = data[body_start:body_start + stream1_size]

        # Fallback: detect by magic bytes if EOF parsing fails
        if body_data is None and body_start < len(data):
            remaining = data[body_start:]
            if _detect_image_format(remaining):
                eof_marker = struct.pack('<Q', _SIMPLE_CACHE_EOF_MAGIC)
                eof_pos = remaining.rfind(eof_marker)
                if eof_pos > 0:
                    body_data = remaining[:eof_pos]
                else:
                    body_data = remaining

        return url_key, body_data

    except Exception:
        return None, None


def _extract_images_from_cache(cache_base_dir):
    """
    Extract images from GFN's Chromium cache (HTTP cache + CacheStorage).
    Returns a dict: { url: image_bytes }
    """
    images = {}

    scan_dirs = []
    # HTTP cache (images are most likely cached here)
    http_cache = os.path.join(cache_base_dir, "Cache", "Cache_Data")
    if os.path.exists(http_cache):
        scan_dirs.append(http_cache)
    # Service Worker CacheStorage
    cs_dir = os.path.join(cache_base_dir, "Service Worker", "CacheStorage")
    if os.path.exists(cs_dir):
        scan_dirs.append(cs_dir)

    skip_filenames = {'index', 'index-dir', '00index', 'the-real-index'}

    for scan_dir in scan_dirs:
        for root, _, files in os.walk(scan_dir):
            for filename in files:
                if filename in skip_filenames:
                    continue
                filepath = os.path.join(root, filename)
                try:
                    fsize = os.path.getsize(filepath)
                    # Skip files that are too small (<1 KB) or too large (>10 MB)
                    if fsize < 1024 or fsize > 10 * 1024 * 1024:
                        continue
                except OSError:
                    continue

                url_key, body_data = _parse_simple_cache_entry(filepath)
                if url_key and body_data and _detect_image_format(body_data):
                    images[url_key] = body_data

    return images


def fetch_native_artworks(user_dir, created_entries, appid_map, all_games, flatpak_id):
    """
    Fetch artwork using native GFN sources (no API key).

    Two-tier strategy:
      Tier 1: carve images from the local Chromium cache (fully offline)
      Tier 2: download from the NVIDIA CDN using the URLs already extracted (online, free)

    Returns (total_image_count, set_of_games_without_artwork).
    """
    grid_dir = get_grid_dir(user_dir)
    total_count = 0
    total_games = len(created_entries)
    missing_art_games = set()
    no_url_count = 0

    # ── Tier 1: build an in-memory cache of local images ──
    cache_base = get_gfn_cache_base_dir(flatpak_id)
    local_images = {}
    if cache_base:
        print("  [*] Scanning the local cache for images...", flush=True)
        local_images = _extract_images_from_cache(cache_base)
        if local_images:
            print(f"  [✓] {len(local_images)} images found in the local cache")
        else:
            print("  [~] No images in the local cache, falling back to the NVIDIA CDN")

    for i, (app_name, _) in enumerate(created_entries, 1):
        appid = appid_map.get(app_name)
        if not appid:
            continue

        appid_unsigned = appid & 0xFFFFFFFF

        # Find the game's info
        game_info = None
        for _gid, info in all_games.items():
            if info["title"] == app_name:
                game_info = info
                break

        if not game_info:
            missing_art_games.add(app_name)
            continue

        images_urls = game_info.get("images", {})
        count = 0

        # Build the list of artwork to fetch
        # Each item: (url, basename_without_ext)
        artwork_tasks = []

        hero_url = images_urls.get("hero")
        banner_url = images_urls.get("banner")

        if hero_url:
            artwork_tasks.append((hero_url, f"{appid_unsigned}_hero"))
            artwork_tasks.append((hero_url, f"{appid_unsigned}"))

        if banner_url:
            artwork_tasks.append((banner_url, f"{appid_unsigned}p"))

        # Extra types, if present in the cached data
        for img_key, basename_suffix in [
            ("boxArt", f"{appid_unsigned}p"),
            ("keyArt", f"{appid_unsigned}p"),
            ("logo", f"{appid_unsigned}_logo"),
            ("tile", f"{appid_unsigned}"),
            ("icon", f"{appid_unsigned}_icon"),
        ]:
            url = images_urls.get(img_key)
            if url:
                artwork_tasks.append((url, basename_suffix))

        if not artwork_tasks:
            missing_art_games.add(app_name)
            no_url_count += 1
            continue

        print(f"  [{i}/{total_games}] {app_name}...", end="", flush=True)

        # Per-game download cache so the same URL is not fetched twice
        download_cache = {}
        seen_basenames = set()

        for url, basename in artwork_tasks:
            # De-duplicate basenames (e.g. boxArt and banner -> same portrait file)
            if basename in seen_basenames:
                continue
            seen_basenames.add(basename)

            # Check whether a file already exists (with any extension)
            already_exists = False
            for ext in ('.png', '.jpg', '.jpeg', '.webp'):
                if os.path.exists(os.path.join(grid_dir, basename + ext)):
                    already_exists = True
                    count += 1
                    break

            if already_exists:
                continue

            saved = False

            # Tier 1: local cache
            if not saved and url in local_images:
                img_data = local_images[url]
                ext = _detect_image_format(img_data) or '.jpg'
                dest = os.path.join(grid_dir, basename + ext)
                try:
                    with open(dest, 'wb') as f:
                        f.write(img_data)
                    saved = True
                    count += 1
                except Exception:
                    pass

            # Tier 2: download from the NVIDIA CDN
            if not saved and url:
                # Reuse an earlier download of the same URL
                if url in download_cache:
                    img_data = download_cache[url]
                    ext = _detect_image_format(img_data) or '.jpg'
                    dest = os.path.join(grid_dir, basename + ext)
                    try:
                        with open(dest, 'wb') as f:
                            f.write(img_data)
                        saved = True
                        count += 1
                    except Exception:
                        pass
                else:
                    # Infer the extension from the URL
                    url_path = url.lower().split('?')[0]
                    if url_path.endswith('.png'):
                        ext = '.png'
                    elif url_path.endswith('.webp'):
                        ext = '.webp'
                    else:
                        ext = '.jpg'

                    dest = os.path.join(grid_dir, basename + ext)
                    if download_file(url, dest):
                        try:
                            with open(dest, 'rb') as f:
                                img_data = f.read()

                            # Validate that the file is a real image
                            detected_ext = _detect_image_format(img_data)
                            if not detected_ext or len(img_data) < 100:
                                # Empty, corrupt, or not an image
                                os.remove(dest)
                                continue

                            download_cache[url] = img_data

                            # Fix the extension if the real format differs
                            if detected_ext != ext:
                                new_dest = os.path.join(grid_dir, basename + detected_ext)
                                os.rename(dest, new_dest)
                        except Exception:
                            # Clean up on error
                            if os.path.exists(dest):
                                try:
                                    os.remove(dest)
                                except OSError:
                                    pass
                            continue
                        saved = True
                        count += 1

        if count > 0:
            total_count += count
            print(f" ✓ ({count} images)")
        else:
            missing_art_games.add(app_name)
            print(" ✗ (download failed)")

    if no_url_count > 0:
        print(f"  [~] {no_url_count} game(s) without image URLs in the GFN cache")

    return total_count, missing_art_games
