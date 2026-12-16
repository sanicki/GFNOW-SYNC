#!/usr/bin/env python3
"""
gfn_cleanup.py — Remove GeForce NOW shortcuts from Steam.

Features:
- Finds every shortcut tagged "GeForce NOW" in shortcuts.vdf
- Interactive selection (individual or bulk) via kdialog or terminal
- Removes the selected shortcuts
- Removes their artwork from the grid/ directory
- Automatic backup before any change

Requires gfn_common.py in the same directory.
"""

import os
import sys

from gfn_common import (
    get_steam_user_dirs,
    get_grid_dir,
    parse_binary_vdf,
    write_binary_vdf,
    backup_file,
    gui_info,
    gui_error,
    gui_yesno,
    gui_checklist_cleanup,
    is_steam_running,
    restart_steam,
)


def find_gfn_shortcuts(shortcuts):
    """
    Find every GAME shortcut tagged "GeForce NOW".
    Excludes the GFN launcher itself (no cmsId / --direct-start).
    Returns a list of (index_key, app_name, appid).
    """
    gfn_shortcuts = []
    for idx, shortcut in shortcuts.items():
        tags = shortcut.get("tags", {})
        is_gfn = False
        if isinstance(tags, dict):
            for _, tag_val in tags.items():
                if isinstance(tag_val, str) and tag_val.lower() == "geforce now":
                    is_gfn = True
                    break
        # Fallback: check the LaunchOptions
        launch_opts = shortcut.get("LaunchOptions", "")
        if not is_gfn:
            if "--direct-start" in launch_opts and "flatpak" in shortcut.get("exe", ""):
                is_gfn = True

        if is_gfn:
            # Protect the GFN launcher itself (no cmsId = the app, not a game)
            has_game_id = "cmsId=" in launch_opts or "--direct-start" in launch_opts
            if not has_game_id:
                continue
            app_name = shortcut.get("AppName", f"Unknown ({idx})")
            appid = shortcut.get("appid", 0)
            gfn_shortcuts.append((idx, app_name, appid))

    return gfn_shortcuts


def delete_artworks(grid_dir, appid):
    """Delete the artwork files belonging to an appid."""
    if not appid or appid == 0:
        return 0
    appid_unsigned = appid & 0xFFFFFFFF
    patterns = [
        f"{appid_unsigned}.png",
        f"{appid_unsigned}.jpg",
        f"{appid_unsigned}.webp",
        f"{appid_unsigned}_hero.png",
        f"{appid_unsigned}_hero.jpg",
        f"{appid_unsigned}_hero.webp",
        f"{appid_unsigned}_logo.png",
        f"{appid_unsigned}_logo.jpg",
        f"{appid_unsigned}_logo.webp",
        f"{appid_unsigned}_icon.png",
        f"{appid_unsigned}_icon.jpg",
        f"{appid_unsigned}_icon.webp",
        f"{appid_unsigned}p.png",
        f"{appid_unsigned}p.jpg",
        f"{appid_unsigned}p.webp",
    ]
    deleted = 0
    for pattern in patterns:
        filepath = os.path.join(grid_dir, pattern)
        if os.path.exists(filepath):
            os.remove(filepath)
            deleted += 1
    return deleted


def process_user_dir(user_dir):
    """Process one Steam user directory."""
    shortcuts_file = os.path.join(user_dir, "config", "shortcuts.vdf")
    if not os.path.exists(shortcuts_file):
        print(f"  [!] No shortcuts.vdf in {user_dir}")
        return 0

    # Read the file
    with open(shortcuts_file, "rb") as f:
        data = f.read()

    vdf = parse_binary_vdf(data)
    if not vdf or "shortcuts" not in vdf:
        print(f"  [!] shortcuts.vdf is empty or invalid")
        return 0

    shortcuts = vdf["shortcuts"]

    # Find the GFN shortcuts
    gfn_list = find_gfn_shortcuts(shortcuts)
    if not gfn_list:
        print(f"  [✓] No GeForce NOW shortcuts found.")
        return 0

    print(f"  [*] Found {len(gfn_list)} GeForce NOW shortcut(s).\n")

    # Interactive selection
    checklist_items = [(idx, name) for idx, name, _ in gfn_list]
    selected_keys = gui_checklist_cleanup(checklist_items)

    if not selected_keys:
        print("  [!] No shortcuts selected. Cancelled.")
        return 0

    # Confirmation
    if not gui_yesno("Confirmation",
                     f"Remove {len(selected_keys)} GeForce NOW shortcut(s)?\n"
                     "Their artwork will be removed too."):
        print("  [!] Operation cancelled.")
        return 0

    # Backup
    backup_path = backup_file(shortcuts_file)
    print(f"  [*] Backup: {backup_path}")

    # Remove the shortcuts
    grid_dir = get_grid_dir(user_dir)
    deleted_count = 0
    art_deleted = 0

    for idx_key in selected_keys:
        if idx_key in shortcuts:
            app_name = shortcuts[idx_key].get("AppName", "?")
            appid = shortcuts[idx_key].get("appid", 0)

            # Remove the artwork
            art_count = delete_artworks(grid_dir, appid)
            art_deleted += art_count

            # Remove the shortcut
            del shortcuts[idx_key]
            print(f"  [-] Removed: {app_name} (+ {art_count} artwork file(s))")
            deleted_count += 1

    # Renumber the keys so the index stays contiguous
    new_shortcuts = {}
    for new_idx, (_, shortcut) in enumerate(sorted(shortcuts.items(), key=lambda x: x[0])):
        new_shortcuts[str(new_idx)] = shortcut
    vdf["shortcuts"] = new_shortcuts

    # Write
    binary_data = write_binary_vdf(vdf)
    with open(shortcuts_file, "wb") as f:
        f.write(binary_data)

    print(f"\n  [✓] Removed {deleted_count} shortcut(s) and {art_deleted} artwork file(s).")
    return deleted_count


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
        profile_id = os.path.basename(user_dir)
        print(f"[*] Steam profile: {profile_id}")
        total_deleted += process_user_dir(user_dir)
        print()

    if total_deleted > 0:
        # Restart Steam
        if is_steam_running():
            if gui_yesno("Restart Steam?",
                         "Restart Steam to apply the removals?"):
                print("[*] Restarting Steam...")
                if restart_steam():
                    print("[✓] Steam restarted.")
                else:
                    print("[!] Failed. Please restart Steam manually.")
        else:
            print("[!] Remember to restart Steam to apply the changes.")

        gui_info("Cleanup complete",
                 f"Removed {total_deleted} GeForce NOW shortcut(s).")
    else:
        gui_info("Cleanup complete",
                 "No shortcuts were removed.")

    print("\n[✓] Done.")


if __name__ == "__main__":
    main()
