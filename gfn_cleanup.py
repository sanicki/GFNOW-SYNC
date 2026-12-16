#!/usr/bin/env python3
"""
gfn_cleanup.py — Remove GeForce NOW game shortcuts from Steam.

Features:
- Finds GFN Sync game shortcuts: tagged "GeForce NOW" AND launched with
  `--direct-start <digits>`. A bare gfn-electron launcher, any untagged
  shortcut, and any non-GFN shortcut are never touched.
- Interactive selection (individual or bulk) via kdialog or terminal
- Removes the selected shortcuts and their artwork in grid/
- Timestamped backup before any change; refuses to write while Steam runs

Requires gfn_common.py and gfn_config.py in the same directory.
"""

import os
import sys

from gfn_common import (
    get_steam_user_dirs,
    get_grid_dir,
    parse_binary_vdf,
    write_binary_vdf,
    backup_file,
    gfn_game_cms_id,
    sc_get,
    gui_info,
    gui_error,
    gui_yesno,
    gui_checklist_cleanup,
    is_steam_running,
    request_steam_shutdown,
    start_steam,
)


def find_gfn_shortcuts(shortcuts):
    """
    Find every GFN Sync GAME shortcut (tag "GeForce NOW" + --direct-start <digits>).
    Returns a list of (index_key, app_name, appid, cms_id).
    """
    found = []
    for idx, shortcut in shortcuts.items():
        cms_id = gfn_game_cms_id(shortcut)
        if not cms_id:
            continue
        app_name = sc_get(shortcut, "AppName", f"Unknown ({idx})")
        found.append((idx, app_name, sc_get(shortcut, "appid", 0) or 0, cms_id))
    return found


def delete_artworks(grid_dir, appid):
    """Delete the artwork files belonging to an appid."""
    if not appid:
        return 0
    appid_unsigned = appid & 0xFFFFFFFF
    deleted = 0
    for suffix in ("", "_hero", "_logo", "_icon", "p"):
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            filepath = os.path.join(grid_dir, f"{appid_unsigned}{suffix}{ext}")
            if os.path.exists(filepath):
                os.remove(filepath)
                deleted += 1
    return deleted


def remove_shortcuts(shortcuts, keys):
    """Return a new shortcuts dict without `keys`, renumbered 0..n-1 in original order."""
    kept = [sc for idx, sc in sorted(shortcuts.items(),
                                     key=lambda x: (not str(x[0]).isdigit(),
                                                    int(x[0]) if str(x[0]).isdigit() else 0,
                                                    str(x[0])))
            if idx not in set(keys)]
    return {str(i): sc for i, sc in enumerate(kept)}


def process_user_dir(user_dir):
    """Process one Steam user directory."""
    shortcuts_file = os.path.join(user_dir, "config", "shortcuts.vdf")
    if not os.path.exists(shortcuts_file):
        print(f"  [!] No shortcuts.vdf in {user_dir}")
        return 0

    with open(shortcuts_file, "rb") as f:
        vdf = parse_binary_vdf(f.read())
    if not vdf or "shortcuts" not in vdf:
        print("  [!] shortcuts.vdf is empty or could not be parsed; leaving it alone.")
        return 0

    shortcuts = vdf["shortcuts"]
    gfn_list = find_gfn_shortcuts(shortcuts)
    if not gfn_list:
        print("  [✓] No GeForce NOW game shortcuts found.")
        return 0

    print(f"  [*] Found {len(gfn_list)} GeForce NOW game shortcut(s).\n")
    selected_keys = gui_checklist_cleanup([(idx, name) for idx, name, _a, _c in gfn_list])
    if not selected_keys:
        print("  [!] No shortcuts selected. Cancelled.")
        return 0
    if not gui_yesno("Confirmation",
                     f"Remove {len(selected_keys)} GeForce NOW shortcut(s)?\n"
                     "Their artwork will be removed too."):
        print("  [!] Operation cancelled.")
        return 0

    if is_steam_running():
        if not (gui_yesno("Steam is running",
                          "Steam must be closed before shortcuts.vdf can be written.\n"
                          "Ask Steam to exit now?") and request_steam_shutdown()):
            gui_error("Steam is still running", "Close Steam and try again. Nothing was changed.")
            return 0

    backup_path = backup_file(shortcuts_file)
    print(f"  [*] Backup: {backup_path}")

    grid_dir = get_grid_dir(user_dir)
    valid = {idx for idx, _n, _a, _c in gfn_list}
    to_remove = [k for k in selected_keys if k in valid]
    art_deleted = 0
    for idx in to_remove:
        sc = shortcuts[idx]
        art_count = delete_artworks(grid_dir, sc_get(sc, "appid", 0) or 0)
        art_deleted += art_count
        print(f"  [-] Removed: {sc_get(sc, 'AppName', '?')} (+ {art_count} artwork file(s))")

    vdf["shortcuts"] = remove_shortcuts(shortcuts, to_remove)
    with open(shortcuts_file, "wb") as f:
        f.write(write_binary_vdf(vdf))

    print(f"\n  [✓] Removed {len(to_remove)} shortcut(s) and {art_deleted} artwork file(s).")
    return len(to_remove)


def main():
    print("╔══════════════════════════════════════════════════╗")
    print("║  GeForce NOW — Shortcut Cleanup                  ║")
    print("╚══════════════════════════════════════════════════╝\n")

    user_dirs = get_steam_user_dirs()
    if not user_dirs:
        gui_error("Steam not found", "No Steam user profile found.")
        sys.exit(1)

    total_deleted = 0
    for user_dir in user_dirs:
        print(f"[*] Steam profile: {os.path.basename(user_dir)}")
        total_deleted += process_user_dir(user_dir)
        print()

    if total_deleted > 0:
        gui_info("Cleanup complete", f"Removed {total_deleted} GeForce NOW shortcut(s).")
        if gui_yesno("Start Steam?", "Start Steam now?"):
            start_steam()
    else:
        gui_info("Cleanup complete", "No shortcuts were removed.")

    print("\n[✓] Done.")


if __name__ == "__main__":
    main()
