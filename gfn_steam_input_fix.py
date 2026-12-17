#!/usr/bin/env python3
"""
gfn_steam_input_fix.py — Steam Input permission fix for GeForce NOW.

Lets you use peripherals GFN does not support natively
(e.g. a Turtle Beach yoke) through Steam Input -> XInput translation.

Features:
- Auto-detects the installed GFN Flatpak
- Applies udev permissions
- GUI (kdialog) with terminal fallback
- Reminds you of the remaining manual steps

Requires gfn_common.py in the same directory.
"""

import subprocess
import sys

import gfn_config
from gfn_common import (
    gui_info,
    gui_error,
    gui_yesno,
)


def udev_already_granted(flatpak_id):
    """True if the Flatpak already has read access to /run/udev."""
    try:
        out = subprocess.run(["flatpak", "info", "--show-permissions", flatpak_id],
                             capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return False
    return "/run/udev" in out


def apply_udev_permission(flatpak_id):
    """Grant the GFN Flatpak read access to udev."""
    try:
        subprocess.run(
            ["flatpak", "override", "--user", "--filesystem=/run/udev:ro", flatpak_id],
            check=True,
            capture_output=True,
        )
        return True
    except Exception as e:
        return False


def main():
    print("╔══════════════════════════════════════════════════╗")
    print("║  GeForce NOW — Fix Steam Input / Yoke           ║")
    print("╚══════════════════════════════════════════════════╝\n")

    # Backend detection
    flatpak_id, _userdata = gfn_config.detect_backend()
    if not flatpak_id:
        gui_error("gfn-electron not found",
                  "The GeForce NOW Electron Flatpak is not installed.\n"
                  f"Install it with: flatpak install flathub {gfn_config.FLATPAK_APP_IDS[0]}")
        sys.exit(1)

    print(f"[✓] gfn-electron Flatpak: {flatpak_id}\n")

    if udev_already_granted(flatpak_id):
        print("[✓] This Flatpak already has read access to /run/udev.")
        if not gui_yesno("Already granted",
                         f"'{flatpak_id}' already has read access to /run/udev,\n"
                         "so this fix is probably not needed.\n\nApply it anyway?"):
            sys.exit(0)

    # Confirmation
    if not gui_yesno(
        "Apply the Steam Input fix?",
        f"This script will grant device access permissions\n"
        f"(udev) to the '{flatpak_id}' Flatpak.\n\n"
        f"This lets Steam Input translate input from\n"
        f"special peripherals (yokes, HOTAS, wheels...)\n"
        f"into a standard Xbox controller for GeForce NOW.\n\n"
        f"Apply?",
    ):
        print("[!] Operation cancelled.")
        sys.exit(0)

    # Apply
    print("[*] Applying udev permissions...")
    if apply_udev_permission(flatpak_id):
        print("[✓] Permissions applied successfully!\n")

        next_steps = (
            "Permissions applied successfully!\n\n"
            "Remaining steps (in Steam, Game Mode):\n\n"
            "1. Select a GFN game in your library\n"
            "2. Click the controller icon (next to the Play button)\n"
            "3. Apply the \"Gamepad\" template\n"
            "4. Map your yoke / HOTAS axes to the\n"
            "   virtual sticks and buttons\n\n"
            "Steam will translate your input to XInput for GFN."
        )
        gui_info("Fix applied", next_steps)
        print(next_steps)
    else:
        error_msg = (
            f"Could not apply the permissions.\n\n"
            f"Try it manually in a terminal:\n"
            f"flatpak override --user --filesystem=/run/udev:ro {flatpak_id}"
        )
        gui_error("Error", error_msg)
        print(f"[✗] {error_msg}")
        sys.exit(1)


if __name__ == "__main__":
    main()
