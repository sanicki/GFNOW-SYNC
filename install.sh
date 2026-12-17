#!/bin/bash
# ═══════════════════════════════════════════════
#  GFN Sync — Installer for SteamOS / Linux
# ═══════════════════════════════════════════════
# Installs GFN Sync from this folder, wherever you cloned it, and adds a
# "GFN Sync" entry to the app menu that runs it from here. Nothing is copied,
# so there is one folder: update it with `git pull`, then run this again.
#
# Usage:
#   git clone https://github.com/sanicki/GFNOW-SYNC.git
#   cd GFNOW-SYNC
#   bash install.sh
#
# If you move this folder, run install.sh again from its new place.
# Older versions copied the program to ~/gfn-sync/; this offers to remove
# that copy (it only ever held program files).
# ═══════════════════════════════════════════════
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
DESKTOP_DIR="$HOME/.local/share/applications"
OLD_COPY="$HOME/gfn-sync"

ask() {  # ask "Title" "Question" -> 0 for yes
    if command -v kdialog &>/dev/null; then
        kdialog --title "$1" --yesno "$2" 2>/dev/null
    else
        echo ""
        printf '%b\n' "  $2" | sed 's/^/  /'
        read -r -p "  (y/n): " reply
        [[ "$reply" =~ ^[yY] ]]
    fi
}

# ── Check: Linux / SteamOS ──
if [[ "$(uname)" != "Linux" ]]; then
    echo "❌ This installer is designed for SteamOS / Linux."
    exit 1
fi

# ── Check: required files present ──
REQUIRED_FILES=("gfn_config.py" "gfn_common.py" "gfn_collections.py" "gfn_steam_art.py" "gfn_sync_library.py" "gfn_cleanup.py" "gfn_steam_input_fix.py" "gfn-sync.sh" "gfn-sync.desktop" "vdf/__init__.py" "vdf/vdict.py")
for f in "${REQUIRED_FILES[@]}"; do
    if [[ ! -f "$SCRIPT_DIR/$f" ]]; then
        echo "❌ Missing file: $f"
        echo "   Make sure you run this script from the GFNOW-SYNC directory."
        exit 1
    fi
done

# ── Check: the folder path can go into a menu entry ──
# The desktop entry spec gives these characters special meaning inside Exec.
if [[ "$SCRIPT_DIR" =~ [\"\`\$\\%|] ]]; then
    echo "❌ This folder's path contains a character the app menu can't handle (\" \` \$ \\ % |):"
    echo "   $SCRIPT_DIR"
    echo "   Move or clone GFN Sync to a simpler path (e.g. ~/GFNOW-SYNC) and run install.sh there."
    exit 1
fi

# ── Confirmation ──
ask "GFN Sync — Install" "Install GFN Sync?\n\nThis will add a 'GFN Sync' entry to the app menu that runs it from:\n$SCRIPT_DIR\n\nContinue?" || exit 0

# ── Make the scripts runnable (already so in git; this covers zip downloads) ──
chmod +x "$SCRIPT_DIR/gfn-sync.sh" "$SCRIPT_DIR/"gfn_*.py 2>/dev/null || true

# ── Menu entry pointing at this folder ──
echo "[*] Installing menu shortcut ..."
mkdir -p "$DESKTOP_DIR"
SED_DIR="${SCRIPT_DIR//&/\\&}"   # "&" means "the match" in a sed replacement
sed "s|^Exec=.*|Exec=bash \"$SED_DIR/gfn-sync.sh\"|" "$SCRIPT_DIR/gfn-sync.desktop" \
    > "$DESKTOP_DIR/gfn-sync.desktop"
chmod +x "$DESKTOP_DIR/gfn-sync.desktop"
update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true

# ── Old copy from earlier versions ──
OLD_NOTE=""
if [[ -d "$OLD_COPY" && "$(cd "$OLD_COPY" && pwd -P)" != "$SCRIPT_DIR" ]]; then
    if [[ -e "$OLD_COPY/.git" ]]; then
        OLD_NOTE="Note: $OLD_COPY is another git clone of GFN Sync; it is no longer used by the menu."
    elif [[ -f "$OLD_COPY/gfn_sync_library.py" && -f "$OLD_COPY/gfn-sync.sh" ]]; then
        if ask "GFN Sync — Old copy" "Earlier versions copied GFN Sync to:\n$OLD_COPY\n\nIt only holds program files (your settings, backups and Steam data are elsewhere) and the menu no longer uses it.\n\nRemove it?"; then
            rm -rf -- "$OLD_COPY"
            OLD_NOTE="Removed the old copy in $OLD_COPY."
        else
            OLD_NOTE="Kept the old copy in $OLD_COPY (unused; you can delete it)."
        fi
    fi
fi

# ── Success ──
echo ""
echo "  ✅ GFN Sync installed successfully!"
echo ""
echo "  📁 Runs from: $SCRIPT_DIR/"
echo "  🖥️  Menu:      Search for 'GFN Sync' in your app launcher"
echo "  🔄 Update:    cd \"$SCRIPT_DIR\" && git pull && bash install.sh"
[[ -n "$OLD_NOTE" ]] && echo "  🧹 $OLD_NOTE"
echo ""
echo "  ⚠️  Prerequisites:"
echo "     • gfn-electron must be installed: flatpak install flathub io.github.hmlendea.geforcenow-electron"
echo "     • Open it, sign in, browse your Library, then close it"
echo ""

if command -v kdialog &>/dev/null; then
    kdialog --title "GFN Sync — Installed!" \
        --msgbox "Installation complete!\n\n✅ Runs from: $SCRIPT_DIR\n✅ Menu shortcut added\n${OLD_NOTE:+🧹 $OLD_NOTE\n}\nSearch for 'GFN Sync' in your app menu.\n\n⚠️ Make sure gfn-electron (GeForce NOW Flatpak)\nis installed and signed in." 2>/dev/null
fi

exit 0
