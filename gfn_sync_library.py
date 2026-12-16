#!/usr/bin/env python3
"""
gfn_sync_library.py — Sync the GeForce NOW library to Steam.

Features:
- Automatic GFN backend detection (official NVIDIA / community)
- Game extraction from the GFN cache (CacheStorage + LevelDB)
- Two-step wizard: pick stores, then pick games
- Writes shortcuts to shortcuts.vdf with the "GeForce NOW" tag
- Direct game launch via --url-route (official client)
- Automatic artwork from the GFN cache and the NVIDIA CDN
- Automatic Steam restart

Requires gfn_common.py in the same directory.
"""

import os
import re
import subprocess
import sys
import time

from gfn_common import (
    detect_gfn_backend,
    extract_games,
    get_active_steam_user_dir,
    get_steam_user_dirs,
    get_grid_dir,
    parse_binary_vdf,
    write_binary_vdf,
    generate_shortcut_appid,
    backup_file,
    gui_info,
    gui_error,
    gui_yesno,
    gui_input,
    gui_checklist_stores,
    gui_checklist_games,
    is_steam_running,
    restart_steam,
    fetch_native_artworks,
    HAS_KDIALOG,
)


def group_games_by_store(games):
    """Group games by store. Returns { store: [(cms_id, title), ...] }."""
    by_store = {}
    for cms_id, info in games.items():
        store = info["store"]
        if store not in by_store:
            by_store[store] = []
        by_store[store].append((cms_id, info["title"]))
    return by_store


def _build_launch_options(cms_id, info, flatpak_id):
    """
    Build the launch command for the data format.
    Official client (CacheStorage): --url-route with cmsId/shortName/parentGameId
    Community clients (LevelDB): --direct-start with cmsId
    """
    if "shortName" in info and "parentGameId" in info:
        # Official NVIDIA client — launch via url-route
        url_route = (
            f"#?cmsId={cms_id}"
            f"&launchSource=External"
            f"&shortName={info['shortName']}"
            f"&parentGameId={info['parentGameId']}"
        )
        return (
            f"run --command=sh {flatpak_id} -c "
            f"\"/app/cef/GeForceNOW --url-route='{url_route}'\""
        )
    else:
        # Community client — direct start
        return f"run {flatpak_id} --direct-start {cms_id}"


def _extract_cms_id_from_shortcut(launch_opts):
    """
    Extract the cmsId from an existing shortcut's LaunchOptions.
    Supports both formats (url-route and direct-start).
    """
    # url-route format (official client)
    match = re.search(r"cmsId=(\d+)", launch_opts)
    if match:
        return match.group(1)
    # direct-start format (community client)
    match = re.search(r"--direct-start\s+(\S+)", launch_opts)
    if match:
        return match.group(1)
    return None


def write_shortcuts(user_dir, selected_games, all_games, flatpak_id):
    """
    Write the shortcuts to shortcuts.vdf.
    Returns the number of games added and the list of (appname, index_key) written.
    """
    config_dir = os.path.join(user_dir, "config")
    os.makedirs(config_dir, exist_ok=True)
    shortcuts_file = os.path.join(config_dir, "shortcuts.vdf")

    # Create the file if it does not exist
    if not os.path.exists(shortcuts_file):
        empty_vdf = write_binary_vdf({"shortcuts": {}})
        with open(shortcuts_file, "wb") as f:
            f.write(empty_vdf)

    # Backup
    backup_path = backup_file(shortcuts_file)
    print(f"[*] Backup: {backup_path}")

    # Read
    with open(shortcuts_file, "rb") as f:
        data = f.read()

    vdf = parse_binary_vdf(data)
    if not vdf or "shortcuts" not in vdf:
        vdf = {"shortcuts": {}}

    shortcuts = vdf["shortcuts"]

    # Find the next free index
    existing_indices = [int(k) for k in shortcuts.keys() if k.isdigit()]
    next_idx = max(existing_indices) + 1 if existing_indices else 0

    # Existing GFN shortcuts indexed by cmsId
    existing_gfn = {}
    for idx, shortcut in shortcuts.items():
        launch_opts = shortcut.get("LaunchOptions", "")
        cms_id_found = _extract_cms_id_from_shortcut(launch_opts)
        if cms_id_found:
            existing_gfn[cms_id_found] = idx

    added_count = 0
    created_entries = []  # (appname, index_key)
    appid_map = {}  # app_name -> appid (unsigned)

    for cms_id in selected_games:
        if cms_id not in all_games:
            continue
        info = all_games[cms_id]
        app_name = info["title"]
        exe = '"/usr/bin/flatpak"'
        launch_options = _build_launch_options(cms_id, info, flatpak_id)

        # Generate a deterministic AppID via CRC32
        appid = generate_shortcut_appid(exe, app_name)

        if cms_id in existing_gfn:
            # Update
            idx = existing_gfn[cms_id]
            shortcuts[idx]["AppName"] = app_name
            shortcuts[idx]["Exe"] = exe
            shortcuts[idx]["StartDir"] = '"/usr/bin"'
            shortcuts[idx]["LaunchOptions"] = launch_options
            shortcuts[idx]["tags"] = {"0": "GeForce NOW"}
            # Keep the existing appid, or use the generated one
            existing_appid = shortcuts[idx].get("appid", 0)
            if existing_appid and existing_appid != 0:
                appid_map[app_name] = existing_appid & 0xFFFFFFFF
            else:
                shortcuts[idx]["appid"] = appid
                appid_map[app_name] = appid
            print(f"  [~] Updated: {app_name}")
            created_entries.append((app_name, idx))
        else:
            # New shortcut
            new_shortcut = {
                "appid": appid,
                "AppName": app_name,
                "Exe": exe,
                "StartDir": '"/usr/bin"',
                "icon": "",
                "ShortcutPath": "",
                "LaunchOptions": launch_options,
                "IsHidden": 0,
                "AllowDesktopConfig": 1,
                "AllowOverlay": 1,
                "OpenVR": 0,
                "Devkit": 0,
                "DevkitGameID": "",
                "DevkitOverrideAppID": 0,
                "LastPlayTime": 0,
                "FlatpakAppID": flatpak_id,
                "tags": {"0": "GeForce NOW"},
            }
            idx_key = str(next_idx)
            shortcuts[idx_key] = new_shortcut
            appid_map[app_name] = appid
            print(f"  [+] Added: {app_name}")
            created_entries.append((app_name, idx_key))
            next_idx += 1
            added_count += 1

    # Write
    binary_data = write_binary_vdf(vdf)
    with open(shortcuts_file, "wb") as f:
        f.write(binary_data)

    print(f"\n[+] Added {added_count} new shortcut(s) to {shortcuts_file}")

    return added_count, created_entries, appid_map




def main():
    print("╔══════════════════════════════════════════════════╗")
    print("║  GeForce NOW — Library Sync                     ║")
    print("╚══════════════════════════════════════════════════╝\n")

    # ── Step 0: detect the GFN backend ──
    flatpak_id, cache_dir, backend_name = detect_gfn_backend()
    if not flatpak_id:
        gui_error("No backend found",
                  "No GeForce NOW application detected.\n"
                  "Install the official NVIDIA client or gfn-electron via Flatpak.")
        sys.exit(1)
    print(f"[✓] Backend detected: {backend_name}")
    print(f"    Flatpak: {flatpak_id}\n")

    # ── Step 1: extract the games ──
    print("[*] Scanning the GFN cache...")
    all_games = extract_games(flatpak_id)
    if not all_games:
        gui_error("No games found",
                  "The GeForce NOW cache is empty.\n"
                  "Open the GFN app, sign in, browse your Library,\n"
                  "then close it and run this script again.")
        sys.exit(1)

    print(f"[✓] Found {len(all_games)} games.\n")

    # ── Step 2: detect the active Steam profile ──
    user_dir, steam3_id = get_active_steam_user_dir()
    if not user_dir:
        gui_error("Steam not found", "No active Steam user profile found.")
        sys.exit(1)
    print(f"[*] Active Steam profile: {steam3_id}\n")

    already_synced = set()
    shortcuts_file = os.path.join(user_dir, "config", "shortcuts.vdf")
    if os.path.exists(shortcuts_file):
        with open(shortcuts_file, "rb") as f:
            existing_vdf = parse_binary_vdf(f.read())
        if existing_vdf and "shortcuts" in existing_vdf:
            for _, shortcut in existing_vdf["shortcuts"].items():
                launch_opts = shortcut.get("LaunchOptions", "")
                found_id = _extract_cms_id_from_shortcut(launch_opts)
                if found_id:
                    already_synced.add(found_id)

    if already_synced:
        print(f"[*] {len(already_synced)} game(s) already synced in Steam.\n")

    # ── Step 3: pick stores ──
    by_store = group_games_by_store(all_games)
    store_counts = {store: len(games) for store, games in by_store.items()}

    selected_stores = gui_checklist_stores(store_counts)
    if not selected_stores:
        gui_info("Cancelled", "No store selected. Operation cancelled.")
        sys.exit(0)

    # Keep only games from the selected stores
    filtered_by_store = {s: g for s, g in by_store.items() if s in selected_stores}
    total_filtered = sum(len(g) for g in filtered_by_store.values())
    print(f"\n[✓] {len(selected_stores)} store(s) selected — {total_filtered} games.\n")

    # ── Step 4: pick games ──
    selected_cms_ids = gui_checklist_games(filtered_by_store, already_synced)
    if not selected_cms_ids:
        gui_info("Cancelled", "No game selected. Operation cancelled.")
        sys.exit(0)

    print(f"\n[✓] {len(selected_cms_ids)} game(s) selected for sync.\n")

    # ── Step 5: close Steam (required before writing) ──
    steam_was_running = is_steam_running()
    if steam_was_running:
        print("[*] Closing Steam (required to write shortcuts.vdf)...")
        # Try a clean shutdown
        subprocess.run(["steam", "-shutdown"], capture_output=True, timeout=5)
        time.sleep(3)
        # Force it if Steam is still running
        if is_steam_running():
            subprocess.run(["killall", "-9", "steam"], capture_output=True)
            time.sleep(2)
        # Wait until it has fully exited
        for _ in range(20):
            if not is_steam_running():
                break
            time.sleep(0.5)
        time.sleep(2)  # Let the filesystem settle
        print("[✓] Steam closed.\n")

    # ── Step 6: write the shortcuts ──

    print(f"[*] Processing Steam profile: {steam3_id}")
    total_added, all_created, all_appid_maps = write_shortcuts(
        user_dir, selected_cms_ids, all_games, flatpak_id
    )

    # Verify
    shortcuts_path = os.path.join(user_dir, "config", "shortcuts.vdf")
    if os.path.exists(shortcuts_path):
        file_size = os.path.getsize(shortcuts_path)
        print(f"[✓] File verified: {shortcuts_path} ({file_size} bytes)")
        # Read it back to check integrity
        with open(shortcuts_path, "rb") as f:
            verify_data = f.read()
        verify_vdf = parse_binary_vdf(verify_data)
        if verify_vdf and "shortcuts" in verify_vdf:
            n = len(verify_vdf["shortcuts"])
            print(f"[✓] {n} shortcut(s) in the file in total.")
        else:
            print("[!] WARNING: the VDF file looks corrupt after writing!")
    else:
        print(f"[!] WARNING: the file was not created: {shortcuts_path}")

    # ── Step 7: native GFN artwork ──
    if all_created:
        print(f"\n[*] Fetching native GFN artwork...")
        native_count, _ = fetch_native_artworks(
            user_dir, all_created, all_appid_maps, all_games, flatpak_id
        )
        print(f"[✓] Fetched {native_count} images.")

        # Fill the 'icon' field in shortcuts.vdf with the grid image
        grid_dir = get_grid_dir(user_dir)
        with open(shortcuts_path, "rb") as f:
            vdf_data = parse_binary_vdf(f.read())
        if vdf_data and "shortcuts" in vdf_data:
            patched = 0
            for _idx, sc in vdf_data["shortcuts"].items():
                sc_appid = sc.get("appid", 0) & 0xFFFFFFFF
                if not sc.get("icon"):
                    # Look for an existing grid image
                    for ext in [".jpg", ".png", ".webp"]:
                        icon_path = os.path.join(grid_dir, f"{sc_appid}{ext}")
                        if os.path.exists(icon_path):
                            sc["icon"] = icon_path
                            patched += 1
                            break
            if patched:
                with open(shortcuts_path, "wb") as f:
                    f.write(write_binary_vdf(vdf_data))
                print(f"[✓] Added {patched} icon(s) to shortcuts.vdf.\n")
            else:
                print()

    # ── Step 8: summary + restart Steam ──
    summary = (
        f"Sync complete!\n\n"
        f"• {len(selected_cms_ids)} games synced\n"
        f"• {total_added} new shortcuts added\n"
        f"• Steam category: \"GeForce NOW\"\n\n"
        f"Steam will now restart."
    )
    gui_info("Sync complete", summary)
    print(f"\n{'='*50}")
    print(summary)
    print(f"{'='*50}\n")

    # Restart Steam and close the terminal
    print("[*] Restarting Steam...")
    subprocess.Popen(
        ["steam"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(1)
    # Close the terminal (kill the parent shell)
    try:
        os.kill(os.getppid(), 15)  # SIGTERM
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
