#!/usr/bin/env python3
"""
gfn_config.py — single source of truth for where gfn-electron lives.

gfn-electron (https://github.com/hmlendea/gfn-electron) is the only supported
GeForce NOW backend. Everything that needs an app ID or a data path imports it
from here; gfn-sync.sh reads it through `python3 gfn_config.py --shell`.

Facts behind these values:
  * App IDs: Flathub ships io.github.hmlendea.geforcenow-electron (confirmed by
    the recon report from a real install). The com.github.* IDs are older names,
    kept as fallbacks.
  * userData: Electron names it after package.json "productName" ("GeForce NOW",
    confirmed by the recon report), or "name" (geforcenow-electron) in some builds.
    Inside the Flatpak, XDG_CONFIG_HOME is ~/.var/app/<id>/config.
  * Launch: gfn-electron accepts `--direct-start <cmsId>` with a numeric cmsId,
    and the Flatpak start script passes arguments through.
"""

import os
import re
import subprocess
import sys

# Newest first; older IDs are fallbacks for legacy installs.
FLATPAK_APP_IDS = [
    "io.github.hmlendea.geforcenow-electron",
    "com.github.hmlendea.geforcenow-electron",
    "com.github.hmlendea.gfn-electron",
]

# Electron userData directory names, most likely first.
USERDATA_DIR_NAMES = ["GeForce NOW", "geforcenow-electron", "gfn-electron"]

# Where a non-Flatpak (AppImage / zip / AUR) install keeps its userData.
NON_FLATPAK_CONFIG_DIR = "~/.config"

FLATPAK_BIN = "/usr/bin/flatpak"
SHORTCUT_TAG = "GeForce NOW"
# Steam collection GFN Sync keeps its shortcuts in (see gfn_collections.py).
COLLECTION_NAME = "GeForce NOW"

# Paths inside userData.
CACHESTORAGE_SUBDIR = os.path.join("Service Worker", "CacheStorage")
HTTP_CACHE_SUBDIR = os.path.join("Cache", "Cache_Data")

_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CMS_ID_RE = re.compile(r"^\d+$")


def is_valid_cms_id(value):
    """Mirror gfn-electron's isValidCmsId: a string of digits only."""
    return isinstance(value, str) and bool(CMS_ID_RE.match(value))


def flatpak_userdata_candidates(app_id):
    base = os.path.expanduser(f"~/.var/app/{app_id}/config")
    return [os.path.join(base, name) for name in USERDATA_DIR_NAMES]


def non_flatpak_userdata_candidates():
    base = os.path.expanduser(NON_FLATPAK_CONFIG_DIR)
    return [os.path.join(base, name) for name in USERDATA_DIR_NAMES]


def flatpak_is_installed(app_id):
    try:
        result = subprocess.run(["flatpak", "info", app_id],
                                capture_output=True, timeout=20)
        return result.returncode == 0
    except Exception:
        return False


def detect_backend(is_installed=flatpak_is_installed):
    """
    Find the installed gfn-electron Flatpak and its userData directory.

    Returns (app_id, userdata_dir). app_id is None when no supported Flatpak is
    installed (shortcuts launch through Flatpak, so one is required).
    userdata_dir is None when no data directory exists yet; the Flatpak one is
    preferred, then the non-Flatpak one.
    """
    for app_id in FLATPAK_APP_IDS:
        if not is_installed(app_id):
            continue
        for path in flatpak_userdata_candidates(app_id) + non_flatpak_userdata_candidates():
            if os.path.isdir(path):
                return app_id, path
        return app_id, None
    return None, None


def shell_exports():
    return "\n".join([
        f'GFN_FLATPAK_APP_IDS="{" ".join(FLATPAK_APP_IDS)}"',
        f'GFN_SHORTCUT_TAG="{SHORTCUT_TAG}"',
    ])


if __name__ == "__main__":
    if sys.argv[1:] == ["--shell"]:
        print(shell_exports())
    else:
        app_id, userdata = detect_backend()
        print(f"app_id={app_id}\nuserdata={userdata}")
