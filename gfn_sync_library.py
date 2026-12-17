#!/usr/bin/env python3
"""
gfn_sync_library.py — Sync the GeForce NOW library to Steam (gfn-electron backend).

Features:
- Detects the gfn-electron Flatpak (app ID chosen at runtime, see gfn_config.py)
- Reads the owned games from gfn-electron's Service Worker CacheStorage
- Two-step wizard: pick stores, then pick games
- Writes non-Steam shortcuts tagged "GeForce NOW" that launch with
  `flatpak run <app-id> --direct-start <cmsId>`
- Idempotent: existing GFN shortcuts are matched by tag + cmsId and updated
- Native artwork from the local cache, with the NVIDIA CDN as fallback
- Timestamped backup of shortcuts.vdf; refuses to write while Steam is running

Usage:
  python3 gfn_sync_library.py             # interactive
  python3 gfn_sync_library.py --dry-run   # print the shortcut diff, write nothing
  python3 gfn_sync_library.py --all       # sync every owned game, no wizard

Requires gfn_common.py and gfn_config.py in the same directory.
"""

import argparse
import copy
import os
import sys
import time

import gfn_config
from gfn_collections import update_collection
import gfn_steam_art
from gfn_common import (
    extract_games,
    find_active_steam_user,
    get_grid_dir,
    parse_binary_vdf,
    write_binary_vdf,
    generate_shortcut_appid,
    backup_file,
    list_backups,
    delete_artworks,
    diff_shortcuts,
    build_launch_options,
    merge_launch_options,
    gfn_game_cms_id,
    sc_get,
    sc_set,
    has_gfn_tag,
    gui_info,
    gui_error,
    gui_yesno,
    gui_checklist_stores,
    gui_checklist_games,
    is_steam_running,
    request_steam_shutdown,
    fetch_native_artworks,
)

# Steam is never started from here: on Pocknix, starting it in Desktop Mode and
# then switching to Game Mode made Steam ask for an update.
STEAM_NEXT_STEP = "Switch to Game Mode (or start Steam) to see the changes."

EXE = f'"{gfn_config.FLATPAK_BIN}"'
START_DIR = f'"{os.path.dirname(gfn_config.FLATPAK_BIN)}"'


def group_games_by_store(games, synced=()):
    """Group games by store. Returns { store: [(cms_id, label), ...] }.

    A game owned on several stores appears once per store; its label names the
    other stores, and says so when ticking it would switch a synced shortcut."""
    synced = set(synced)
    by_store = {}
    for cms_id, info in games.items():
        label = info["title"]
        others = [(c, st) for c, st in info.get("stores", []) if c != cms_id]
        if others:
            names = ", ".join(st for _c, st in others)
            switch = cms_id not in synced and any(c in synced for c, _st in others)
            label += f"  (also owned on {names}{'; ticking switches the shortcut to ' + info['store'] if switch else ''})"
        by_store.setdefault(info["store"], []).append((cms_id, label))
    return by_store


def default_versions(games, synced=()):
    """One store version per game, for --all and --dry-run: the version a game
    is already synced as, else the one GeForce NOW has selected."""
    synced = set(synced)
    chosen = {}
    for cms_id, info in games.items():          # 1. the version already synced
        if cms_id in synced:
            chosen.setdefault(info.get("game", cms_id), cms_id)
    for cms_id, info in games.items():          # 2. else GFN's selected version
        if info.get("primary", True):
            chosen.setdefault(info.get("game", cms_id), cms_id)
    return sorted(chosen.values(), key=lambda c: games[c]["title"].lower())


def one_version_per_game(selected, games):
    """Keep one ticked store version per game: GeForce NOW's selected one if it
    was ticked, else the first. Returns (kept, notes)."""
    by_game = {}
    for cms_id in selected:
        by_game.setdefault(games.get(cms_id, {}).get("game", cms_id), []).append(cms_id)
    kept, notes = [], []
    for game, ids in by_game.items():
        pick = next((c for c in ids if games.get(c, {}).get("primary")), ids[0])
        kept.append(pick)
        if len(ids) > 1:
            notes.append(f"{games[pick]['title']}: several store versions ticked; "
                         f"using {games[pick]['store']}")
    return kept, notes


def desired_fields(cms_id, info, app_id):
    """The fields GFN Sync owns on a game shortcut."""
    return {
        "AppName": info["title"],
        "Exe": EXE,
        "StartDir": START_DIR,
        "LaunchOptions": build_launch_options(app_id, cms_id),
        "FlatpakAppID": app_id,
    }


def _ensure_tag(shortcut):
    """Add the GeForce NOW tag, keeping any other tags. Returns True if changed."""
    if has_gfn_tag(shortcut):
        return False
    tags = sc_get(shortcut, "tags")
    if not isinstance(tags, dict):
        tags = {}
    next_idx = max([int(k) for k in tags if str(k).isdigit()] + [-1]) + 1
    tags[str(next_idx)] = gfn_config.SHORTCUT_TAG
    sc_set(shortcut, "tags", tags)
    return True


def plan_sync(vdf, selected_ids, games, app_id):
    """
    Compute the new shortcuts.vdf content without touching disk.

    Returns (new_vdf, changes, created_entries, appid_map):
      changes: [(kind, cms_id, title, details)] with kind in ADD/UPDATE/KEEP
      created_entries: [(title, index_key, cms_id)] for every synced shortcut
      appid_map: { cms_id: unsigned appid }
    """
    new_vdf = copy.deepcopy(vdf) if vdf else {"shortcuts": {}}
    shortcuts = new_vdf.setdefault("shortcuts", {})

    existing = {}
    for idx, shortcut in shortcuts.items():
        cms_id = gfn_game_cms_id(shortcut)
        if cms_id and cms_id not in existing:
            existing[cms_id] = idx
    # A shortcut made for one store version of a game is the shortcut for the
    # game: choosing another version updates its launch options in place.
    game_of = {}
    for cms_id, info in games.items():
        for other, _store in info.get("stores", []):
            game_of[other] = info.get("game")
    existing_game = {}
    for cms_id, idx in existing.items():
        if game_of.get(cms_id) is not None:
            existing_game.setdefault(game_of[cms_id], idx)
    done_games = set()

    indices = [int(k) for k in shortcuts if str(k).isdigit()]
    next_idx = max(indices) + 1 if indices else 0

    changes, created, appid_map = [], [], {}
    for cms_id in selected_ids:
        info = games.get(cms_id)
        if not info or not gfn_config.is_valid_cms_id(cms_id):
            continue
        game = info.get("game")
        if game is not None:
            if game in done_games:
                continue
            done_games.add(game)
        fields = desired_fields(cms_id, info, app_id)
        idx = existing.get(cms_id, existing_game.get(game) if game is not None else None)
        if idx is not None:
            shortcut = shortcuts[idx]
            details = []
            fields["LaunchOptions"] = merge_launch_options(
                str(sc_get(shortcut, "LaunchOptions", "") or ""), fields["LaunchOptions"])
            for name, value in fields.items():
                old = sc_get(shortcut, name)
                if old != value:
                    details.append(f"{name}: {old!r} -> {value!r}")
                    sc_set(shortcut, name, value)
            if _ensure_tag(shortcut):
                details.append(f"tags: + {gfn_config.SHORTCUT_TAG!r}")
            appid = sc_get(shortcut, "appid", 0) or 0
            if not appid:
                appid = generate_shortcut_appid(EXE, info["title"])
                sc_set(shortcut, "appid", appid)
                details.append("appid: generated")
            changes.append(("UPDATE" if details else "KEEP", cms_id, info["title"], details))
        else:
            idx = str(next_idx)
            next_idx += 1
            appid = generate_shortcut_appid(EXE, info["title"])
            shortcut = {"appid": appid}
            shortcut.update(fields)
            shortcut.update({
                "icon": "",
                "ShortcutPath": "",
                "IsHidden": 0,
                "AllowDesktopConfig": 1,
                "AllowOverlay": 1,
                "OpenVR": 0,
                "Devkit": 0,
                "DevkitGameID": "",
                "DevkitOverrideAppID": 0,
                "LastPlayTime": 0,
                "tags": {"0": gfn_config.SHORTCUT_TAG},
            })
            shortcuts[idx] = shortcut
            changes.append(("ADD", cms_id, info["title"],
                            [f"Exe={EXE} LaunchOptions={fields['LaunchOptions']!r} "
                             f"FlatpakAppID={app_id}"]))
        appid_map[cms_id] = appid & 0xFFFFFFFF
        created.append((info["title"], idx, cms_id))
    return new_vdf, changes, created, appid_map


def format_changes(changes, games, untouched_count):
    lines = []
    for kind, cms_id, title, details in changes:
        store = games.get(cms_id, {}).get("store", "?")
        mark = {"ADD": "+", "UPDATE": "~", "KEEP": "="}[kind]
        lines.append(f"  {mark} {kind:<6} {title} [{store}] cmsId={cms_id}")
        for d in details:
            lines.append(f"             {d}")
    counts = {k: sum(1 for c in changes if c[0] == k) for k in ("ADD", "UPDATE", "KEEP")}
    lines.append(f"\n  Summary: {counts['ADD']} to add, {counts['UPDATE']} to update, "
                 f"{counts['KEEP']} unchanged; {untouched_count} other shortcut(s) left as they are.")
    return "\n".join(lines)


def load_shortcuts(shortcuts_file):
    """Return (vdf_dict, error). A missing file is an empty shortcut list."""
    if not os.path.exists(shortcuts_file):
        return {"shortcuts": {}}, None
    with open(shortcuts_file, "rb") as f:
        data = f.read()
    vdf = parse_binary_vdf(data)
    if not vdf or "shortcuts" not in vdf:
        if len(data) > 16:
            return None, "shortcuts.vdf exists but could not be parsed"
        return {"shortcuts": {}}, None
    return vdf, None


def write_shortcuts_file(shortcuts_file, vdf, make_backup=True, backup_kind="sync"):
    """Back up, write and verify shortcuts.vdf. Returns the backup path (or None)."""
    os.makedirs(os.path.dirname(shortcuts_file), exist_ok=True)
    backup = None
    if make_backup and os.path.exists(shortcuts_file):
        backup = backup_file(shortcuts_file, kind=backup_kind)
    data = write_binary_vdf(vdf)
    tmp = shortcuts_file + ".gfnsync-tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, shortcuts_file)
    with open(shortcuts_file, "rb") as f:
        if parse_binary_vdf(f.read()) != parse_binary_vdf(data):
            raise RuntimeError("shortcuts.vdf did not read back correctly")
    return backup


def ensure_steam_closed():
    """Steam rewrites shortcuts.vdf on exit, so never write while it runs."""
    if not is_steam_running():
        return True
    if not gui_yesno("Steam is running",
                     "Steam must be closed before shortcuts.vdf can be written,\n"
                     "otherwise it overwrites the changes when it exits.\n\n"
                     "Ask Steam to exit now?"):
        return False
    print("[*] Asking Steam to exit...")
    return request_steam_shutdown()


def patch_icons(vdf, created, grid_dir, appid_map):
    """Point empty 'icon' fields of synced shortcuts at their grid image."""
    patched = 0
    shortcuts = vdf["shortcuts"]
    for _title, idx, cms_id in created:
        sc = shortcuts.get(idx)
        if sc is None or sc_get(sc, "icon"):
            continue
        for ext in (".jpg", ".png", ".webp"):
            path = os.path.join(grid_dir, f"{appid_map[cms_id]}{ext}")
            if os.path.exists(path):
                sc_set(sc, "icon", path)
                patched += 1
                break
    return patched


def resolve_profile(args):
    """Find the Steam profile, printing why when it cannot. Returns (user_dir, steam3_id)."""
    user_dir, steam3_id, notes = find_active_steam_user(args.steam_user)
    if not user_dir:
        print("[!] Steam profile lookup:")
        for note in notes:
            print(f"    - {note}")
        gui_error("Steam not found",
                  "No Steam user profile found (details in the terminal).\n"
                  "If you know it, pass the userdata folder number with --steam-user.")
        return None, None
    print(f"[*] Steam profile: {steam3_id} ({notes[-1].split(': ', 1)[-1]})\n")
    return user_dir, steam3_id


def gfn_appid_diff(current, restored):
    """Unsigned appids of GFN shortcuts that restoring `restored` brings back / drops."""
    def ids(vdf):
        return {(sc_get(s, "appid", 0) or 0) & 0xFFFFFFFF
                for s in vdf["shortcuts"].values() if gfn_game_cms_id(s)}
    cur, res = ids(current), ids(restored)
    return res - cur, cur - res


def run_undo(args):
    """Restore shortcuts.vdf from a GFN Sync backup and drop artwork it no longer needs."""
    print("╔══════════════════════════════════════════════════╗")
    print("║  GeForce NOW — Undo                              ║")
    print("╚══════════════════════════════════════════════════╝\n")
    user_dir, _steam3 = resolve_profile(args)
    if not user_dir:
        return 1
    shortcuts_file = os.path.join(user_dir, "config", "shortcuts.vdf")
    backups = [b for b in list_backups(shortcuts_file) if b[1] != "undo"]
    if args.undo == "latest":
        if not backups:
            gui_error("Nothing to undo", f"No GFN Sync backups next to:\n{shortcuts_file}")
            return 1
        backup, kind, stamp = backups[0]
    else:
        backup = os.path.expanduser(args.undo)
        if not os.path.isfile(backup):
            gui_error("Backup not found", backup)
            return 1
        kind, stamp = "given", ""
    print("[*] GFN Sync backups (newest first):")
    for path, k, st in backups[:10]:
        print(f"    {'->' if path == backup else '  '} {os.path.basename(path)}  ({k})")
    print(f"\n[*] Restoring: {backup}")

    current, err = load_shortcuts(shortcuts_file)
    restored, err2 = load_shortcuts(backup)
    if err or err2 or current is None or restored is None:
        gui_error("Cannot read shortcuts", (err or err2 or "parse error") + "\nNothing was changed.")
        return 1
    lines = diff_shortcuts(list(current["shortcuts"].values()), list(restored["shortcuts"].values()))
    print("[*] Undo would change shortcuts.vdf like this:")
    print("\n".join(f"  {l}" for l in lines) if lines else "  (no differences)")
    restored_ids = {(sc_get(s, "appid", 0) or 0) & 0xFFFFFFFF for s in restored["shortcuts"].values()}
    dropped = [s for s in current["shortcuts"].values()
               if gfn_game_cms_id(s) and (sc_get(s, "appid", 0) or 0) & 0xFFFFFFFF not in restored_ids]
    print(f"\n[*] Artwork of {len(dropped)} GFN shortcut(s) that the undo removes will be deleted.")
    col_add, col_remove = gfn_appid_diff(current, restored)
    _c, col_msg = update_collection(user_dir, add=col_add, remove=col_remove, dry_run=True)
    print(f"[*] {col_msg}")
    if args.dry_run:
        print(f"\n[DRY RUN] {shortcuts_file} was not modified.")
        return 0
    if not lines:
        print("[✓] Nothing to undo.")
        return 0
    if not gui_yesno("Undo?", f"Restore shortcuts.vdf from\n{os.path.basename(backup)}?\n\n"
                              f"{len(dropped)} GFN shortcut(s) will be removed with their artwork.\n"
                              "Your current file is backed up first."):
        print("[!] Cancelled; nothing was changed.")
        return 0
    if not ensure_steam_closed() or is_steam_running():
        gui_error("Steam is still running", "Close Steam and try again. Nothing was changed.")
        return 1
    safety = write_shortcuts_file(shortcuts_file, restored, backup_kind="undo")
    print(f"[*] Previous state saved as: {safety}")
    grid_dir = get_grid_dir(user_dir)
    art = sum(delete_artworks(grid_dir, sc_get(s, "appid", 0) or 0) for s in dropped)
    print(f"[✓] Restored shortcuts.vdf; removed {art} artwork file(s).")
    _c, col_msg = update_collection(user_dir, add=col_add, remove=col_remove, backup_kind="undo")
    print(f"[*] {col_msg}")
    print(f"    To revert this undo: python3 gfn_sync_library.py --undo {safety}")
    gui_info("Undo complete", f"Restored shortcuts.vdf from {os.path.basename(backup)}.\n\n{STEAM_NEXT_STEP}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sync the GeForce NOW library to Steam.")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the shortcut diff for all owned games and write nothing")
    parser.add_argument("--all", action="store_true",
                        help="sync every owned game without the selection wizard")
    parser.add_argument("--steam-user", metavar="ID",
                        help="Steam profile to use (userdata folder number or SteamID64)")
    parser.add_argument("--undo", nargs="?", const="latest", metavar="BACKUP",
                        help="restore shortcuts.vdf from the latest sync/cleanup backup "
                             "(or the given backup file) and remove artwork the undo drops; "
                             "with --dry-run, only show what would change")
    parser.add_argument("--no-steam-art", action="store_true",
                        help="use only GeForce NOW's own artwork, never Steam's")
    parser.add_argument("--refresh-art", action="store_true",
                        help="replace existing artwork of the selected games with Steam's "
                             "official artwork (old files are moved to a backup folder)")
    parser.add_argument("--no-collection", action="store_true",
                        help=f'do not add synced games to the Steam collection '
                             f'"{gfn_config.COLLECTION_NAME}"')
    args = parser.parse_args(argv)
    if args.undo:
        return run_undo(args)

    print("╔══════════════════════════════════════════════════╗")
    print("║  GeForce NOW — Library Sync                     ║")
    print("╚══════════════════════════════════════════════════╝\n")
    if args.dry_run:
        print("[DRY RUN] Nothing will be written.\n")

    # ── Step 0: detect gfn-electron ──
    app_id, userdata = gfn_config.detect_backend()
    if not app_id:
        gui_error("gfn-electron not found",
                  "The GeForce NOW Electron Flatpak is not installed.\n"
                  "Install it with:\n"
                  f"flatpak install flathub {gfn_config.FLATPAK_APP_IDS[0]}")
        return 1
    print(f"[✓] gfn-electron Flatpak: {app_id}")
    if not userdata:
        gui_error("No gfn-electron data",
                  "gfn-electron has no data directory yet.\n"
                  "Open it, sign in, browse your Library, then close it and retry.")
        return 1
    print(f"    Data: {userdata}\n")

    # ── Step 1: extract the games ──
    print("[*] Reading the GeForce NOW library cache...")
    all_games = extract_games(userdata, all_versions=True)
    if not all_games:
        gui_error("No games found",
                  "No owned games were found in the gfn-electron cache.\n"
                  "Open gfn-electron, sign in, browse your Library,\n"
                  "then close it and run this script again.")
        return 1
    n_games = len({i.get("game", c) for c, i in all_games.items()})
    extra = len(all_games) - n_games
    print(f"[✓] Found {n_games} owned games"
          + (f" ({extra} also owned on another store)" if extra else "") + ".\n")

    # ── Step 2: detect the active Steam profile ──
    user_dir, steam3_id = resolve_profile(args)
    if not user_dir:
        return 1
    shortcuts_file = os.path.join(user_dir, "config", "shortcuts.vdf")
    vdf, err = load_shortcuts(shortcuts_file)
    if err:
        gui_error("Cannot read shortcuts.vdf", f"{err}:\n{shortcuts_file}\nNothing was changed.")
        return 1
    already_synced = {c for c in (gfn_game_cms_id(s) for s in vdf["shortcuts"].values()) if c}
    if already_synced:
        print(f"[*] {len(already_synced)} game(s) already synced in Steam.\n")

    # ── Steps 3-4: pick stores and games ──
    if args.dry_run or args.all:
        selected_cms_ids = default_versions(all_games, already_synced)
    else:
        by_store = group_games_by_store(all_games, already_synced)
        selected_stores = gui_checklist_stores({s: len(g) for s, g in by_store.items()})
        if not selected_stores:
            gui_info("Cancelled", "No store selected. Operation cancelled.")
            return 0
        filtered = {s: g for s, g in by_store.items() if s in selected_stores}
        selected_cms_ids = gui_checklist_games(filtered, already_synced)
        if not selected_cms_ids:
            gui_info("Cancelled", "No game selected. Operation cancelled.")
            return 0
        selected_cms_ids, notes = one_version_per_game(selected_cms_ids, all_games)
        for note in notes:
            print(f"[!] {note}")
    print(f"[✓] {len(selected_cms_ids)} game(s) selected for sync.\n")

    # ── Step 5: plan and show the diff ──
    new_vdf, changes, created, appid_map = plan_sync(vdf, selected_cms_ids, all_games, app_id)
    touched = {idx for _t, idx, _c in created}
    untouched = sum(1 for idx in vdf["shortcuts"] if idx not in touched)
    print("[*] Shortcut changes:")
    print(format_changes(changes, all_games, untouched))
    col_change = None
    if not args.no_collection:
        col_change, col_msg = update_collection(user_dir, add=appid_map.values(), dry_run=True)
        print(f"[*] {col_msg}")
    print()
    if args.dry_run:
        print(f"[DRY RUN] {shortcuts_file} was not modified.")
        return 0
    pending = sum(1 for c in changes if c[0] != "KEEP")
    if pending == 0 and col_change is None and not args.refresh_art:
        gui_info("Nothing to change", "All selected games are already synced.")
        print("[✓] Nothing to change; shortcuts.vdf was not modified.")
        return 0
    col_line = (f"Add {len(col_change['added'])} game(s) to the Steam collection "
                f"\"{col_change['name']}\".\n" if col_change else "")
    if args.refresh_art:
        col_line += (f"Replace the artwork of {len(created)} game(s) with Steam's where found\n"
                     "(old images are moved to a backup folder).\n")
    if not gui_yesno("Apply these changes?",
                     f"Write {pending} shortcut change(s) to Steam?\n{col_line}"
                     "(The full list is in the terminal.)\n\n"
                     "A backup is made first; undo later with:\n"
                     "python3 gfn_sync_library.py --undo"):
        print("[!] Cancelled; nothing was written.")
        return 0

    # ── Step 6: write (Steam must be closed) ──
    if not ensure_steam_closed():
        gui_error("Steam is still running",
                  "Close Steam and run GFN Sync again. Nothing was written.")
        return 1
    if is_steam_running():  # re-check right before writing
        gui_error("Steam is running", "Steam started again. Nothing was written.")
        return 1
    if pending:
        backup = write_shortcuts_file(shortcuts_file, new_vdf)
        if backup:
            print(f"[*] Backup: {backup}")
        print(f"[✓] Wrote {shortcuts_file}")
        print("    Undo with: python3 gfn_sync_library.py --undo")
    if col_change is not None:
        _c, col_msg = update_collection(user_dir, add=appid_map.values())
        print(f"[✓] {col_msg}")

    # ── Step 7: artwork ──
    grid_dir = get_grid_dir(user_dir)
    if not args.no_steam_art:
        print("\n[*] Looking up Steam's official artwork...")
        entries = [(title, cms, appid_map[cms]) for title, _idx, cms in created]
        steam_count, matches, art_backup = gfn_steam_art.fetch_steam_artworks(
            grid_dir, entries, replace=args.refresh_art, sleep=time.sleep)
        found = sum(1 for a, _h in matches.values() if a)
        print(f"[✓] {steam_count} Steam image(s) written; {found}/{len(entries)} game(s) found on Steam.")
        if art_backup:
            print(f"    Replaced images were moved to: {art_backup}")
    print("\n[*] Filling remaining artwork from GeForce NOW...")
    image_count, _missing = fetch_native_artworks(user_dir, created, appid_map, all_games, userdata)
    print(f"[✓] {image_count} images in place.")
    patched = patch_icons(new_vdf, created, get_grid_dir(user_dir), appid_map)
    if patched and not is_steam_running():
        write_shortcuts_file(shortcuts_file, new_vdf, make_backup=False)
        print(f"[✓] Set {patched} shortcut icon(s).")

    # ── Step 8: summary ──
    added = sum(1 for c in changes if c[0] == "ADD")
    summary = (f"Sync complete!\n\n"
               f"• {len(created)} games synced\n"
               f"• {added} new shortcuts added\n"
               + ("" if args.no_collection else
                  f"• Steam collection: \"{gfn_config.COLLECTION_NAME}\"\n")
               + f"\n{STEAM_NEXT_STEP}")
    gui_info("Sync complete", summary)
    print(f"\n{summary}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
