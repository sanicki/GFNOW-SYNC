![GFN Sync Banner](banner.jpg)

# 🎮 GFN Sync

**Automatically sync your GeForce NOW library to Steam on SteamOS.**

GFN games appear as non-Steam shortcuts in your Steam library, categorized under "GeForce NOW", and launch directly into the game via the official NVIDIA client.

> [!IMPORTANT]
> **This fork ([sanicki/GFNOW-SYNC](https://github.com/sanicki/GFNOW-SYNC)) is being moved to the community client [gfn-electron](https://github.com/hmlendea/gfn-electron).**
> The goal is for gfn-electron (Flatpak `io.github.hmlendea.geforcenow-electron`) to become the only supported backend, with games launched via
> `flatpak run <app-id> --direct-start <cmsId>`. That work is **in progress** on the `claude/blissful-fermat-h063o2` branch:
>
> - ✅ **Phase 1:** read-only recon tool ([`tools/gfn_recon.py`](tools/gfn_recon.py)) that finds where gfn-electron stores your library
> - ⏳ **Phase 2:** new library extraction and `--direct-start` launching, based on the recon report from a real install
> - ⏳ **Phase 3:** verification on a Steam Deck, then removal of the official-client code paths
>
> Until Phase 2 lands, the sync code below still behaves as in upstream v1.0 (official NVIDIA client). The interface is now fully in English.
> See [Development](#-development) for how to help with the recon step.

[![SteamOS](https://img.shields.io/badge/SteamOS-compatible-1b2838?logo=steam&logoColor=white)](https://store.steampowered.com/steamos)
[![Python 3](https://img.shields.io/badge/Python-3.x-3776ab?logo=python&logoColor=white)](https://python.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-None-brightgreen)]()

---

## ✨ Features

- 🔍 **Auto-detection** of GeForce NOW clients (official NVIDIA Flatpak + community Electron clients)
- 📚 **Library extraction** from GFN's CacheStorage (official) and LevelDB (community)
- 🎯 **Smart selection** — 2-step wizard: filter by store (Steam, Epic, Ubisoft...), then pick individual games
- 🚀 **Direct launch** — games start directly in GeForce NOW via `--url-route` (no extra clicks)
- 🖼️ **Native artworks** — game covers, heroes & logos extracted directly from the GFN cache and NVIDIA CDN (no API key needed)
- 🏷️ **Categorized** — all shortcuts tagged "GeForce NOW" for easy filtering in Steam
- 🧹 **Cleanup tool** — selectively remove GFN shortcuts and their artworks
- 🎮 **Steam Input fix** — enables controller passthrough for special peripherals (Yoke, HOTAS...)
- 🖥️ **GUI + Terminal** — native KDE dialogs (kdialog) with full terminal fallback
- 📦 **Zero dependencies** — pure Python 3 stdlib, no `pip install` required

---

## 📦 Installation

### Option A — Direct download (no commands)

> [!NOTE]
> Release archives come from upstream ([supernebuleux/GFNOW-SYNC](https://github.com/supernebuleux/GFNOW-SYNC/releases)) and target the official NVIDIA client.
> They do **not** include this fork's gfn-electron work; use Option B for that.

1. Go to [**Releases**](https://github.com/supernebuleux/GFNOW-SYNC/releases) and download `GFNOW-SYNC.tar.gz`
2. **Right-click** the file → **Extract here** (KDE's Ark extractor creates a `gfn-sync/` folder)
3. Open the `gfn-sync/` folder
4. **Double-click** **`Install GFN Sync`** (the terminal icon)
5. The installer runs in Konsole. Done ✅

> [!TIP]
> **Where to find the app after installing**
>
> #### Desktop Mode
> Open the **KDE menu** (bottom-left corner) → type **"GFN Sync"** in the search bar → click the app.
>
> #### Game Mode
> The app does not appear in Game Mode. Run it from **Desktop Mode**, then switch back to Game Mode: your GFN games will be in your Steam library under the **"GeForce NOW"** category.

### Option B — With Git (this fork)

```bash
git clone https://github.com/sanicki/GFNOW-SYNC.git
cd GFNOW-SYNC
git checkout claude/blissful-fermat-h063o2   # gfn-electron work in progress
bash install.sh
```

---

## 📋 Prerequisites

| Requirement | How to check | If missing |
|---|---|---|
| **Python 3** | `python3 --version` | Pre-installed on SteamOS |
| **GeForce NOW** (Flatpak) | `flatpak list \| grep -i geforce` | Today: the official client from [nvidia.com](https://www.nvidia.com/geforce-now/download/). Target backend: `flatpak install flathub io.github.hmlendea.geforcenow-electron` |
| **GFN account signed in** | Open the GFN app and verify | Sign in and link your stores |
| **GFN library cached** | Browse "Library" tab in GFN app | Scroll through your games to cache them locally |

> [!CAUTION]
> **Close Steam AND GeForce NOW** before running the sync script.
> Steam overwrites `shortcuts.vdf` when it closes — if Steam is running, your changes will be lost.

---

## 🚀 Usage

### From the app menu (recommended)

After installation, open the **KDE app menu** (bottom-left corner) and search for **"GFN Sync"**.

A menu will appear with three options:

| Option | Description |
|---|---|
| 🔄 **Sync Library** | Interactive wizard to add GFN games to Steam |
| 🧹 **Cleanup** | Remove GFN shortcuts from Steam |
| 🎮 **Fix Steam Input** | Enable controller passthrough (Yoke, HOTAS...) |

### From the terminal

```bash
cd ~/gfn-sync
python3 gfn_sync_library.py   # Sync
python3 gfn_cleanup.py         # Cleanup
python3 gfn_steam_input_fix.py # Steam Input fix
```

### Sync wizard walkthrough

1. Detects your GeForce NOW client
2. Extracts your game library from the GFN cache
3. Lets you filter by store (Steam, Epic, Ubisoft, Xbox, EA, GOG...)
4. Lets you pick individual games
5. Closes Steam, writes the shortcuts, downloads artworks automatically
6. Restarts Steam — your games are ready 🎮

---

## 🔧 How It Works

### Game Extraction

*(Current upstream behavior; being replaced for gfn-electron in Phase 2.)*

The official GeForce NOW client stores your library in the **CacheStorage** of its Service Worker (CEF engine):

```
~/.var/app/com.nvidia.geforcenow/.local/state/NVIDIA/GeForceNOW/
  CefCache/Default/Service Worker/CacheStorage/
```

GFN Sync scans these binary files, extracts JSON game data, and filters for games with `"selected": true` (= in your library).

### Native Artworks (zero API key)

Game covers are retrieved automatically in two stages:

1. **Local cache extraction** — images are carved directly from the Chromium Simple Cache binary files (100% offline)
2. **NVIDIA CDN download** — image URLs extracted from the GFN data are fetched from NVIDIA's servers (free, no account needed)

No SteamGridDB API key, no developer account — it just works.

### Direct Launch

Games are launched using a method discovered via reverse-engineering:

```bash
flatpak run --command=sh com.nvidia.geforcenow -c \
  "/app/cef/GeForceNOW --url-route='#?cmsId=XXX&launchSource=External&shortName=YYY&parentGameId=ZZZ'"
```

> **Note:** `--direct-start` (the documented method) does NOT work with the official Flatpak.

**gfn-electron (target backend):** gfn-electron's own launch contract is `--direct-start <cmsId>` with a numeric `cmsId`, which it turns into
`https://play.geforcenow.com/mall/#/streamer?launchSource=GeForceNOW&cmsId=<cmsId>`. Its Flatpak start script passes arguments through, so the
shortcuts will use `Exe=/usr/bin/flatpak`, `LaunchOptions=run <app-id> --direct-start <cmsId>` and `FlatpakAppID=<app-id>`, with the app ID detected at runtime.

### Steam Integration

Shortcuts are written to `shortcuts.vdf` using **signed int32** encoding (critical — unsigned int32 causes Steam to reject the file). The bundled `vdf/` module handles this correctly with zero external dependencies.

---

## 🗂️ Project Structure

```
gfn-sync/
├── gfn_common.py            # Shared backend: extraction, VDF, GUI, Steam management
├── gfn_sync_library.py      # Main sync wizard
├── gfn_cleanup.py           # Shortcut removal tool
├── gfn_steam_input_fix.py   # Controller passthrough fix
├── gfn-sync.sh              # Bash launcher menu
├── gfn-sync.desktop         # KDE app menu entry
├── install.sh               # SteamOS installer
├── Install GFN Sync.desktop # Double-click installer (for archives)
├── vdf/                     # Embedded binary VDF module (zero dependencies)
│   ├── __init__.py
│   └── vdict.py
├── tools/
│   └── gfn_recon.py         # Read-only gfn-electron storage recon (dev/diagnostics)
├── tests/                   # pytest suite (dev-only, not installed)
│   └── test_recon.py
├── LICENSE                  # MIT License
└── README.md
```

---

## ❓ Troubleshooting

| Problem | Solution |
|---|---|
| *"GFN Sync" doesn't appear in menu* | Run `chmod +x ~/.local/share/applications/gfn-sync.desktop` then log out/in, or search "GFN" in the KDE menu |
| *"GeForce NOW cache not found"* | Open GFN app, browse your Library tab, close it, retry |
| *"No games found"* | Check that your stores are linked in GFN (Settings → Connections) |
| *Shortcuts don't appear in Steam* | Make sure Steam was closed before running the script. Restart Steam |
| *Missing game artwork* | Artworks are downloaded automatically from GFN cache/CDN. If some are missing, you can add custom images manually in `~/.steam/steam/userdata/<id>/config/grid/` |
| *Controller not working in GFN* | Run `gfn_steam_input_fix.py`, then configure the controller mapping in Steam's controller settings for the game |
| *"Permission denied"* | Run `chmod +x ~/gfn-sync/*.py ~/gfn-sync/gfn-sync.sh` |
| *kdialog not available* | Normal on non-KDE systems. The terminal fallback works identically |

---

## 🔄 Re-syncing

The sync script is **idempotent** — run it as many times as you want:
- Existing games are **updated** (no duplicates)
- New games are **added**
- Removed games stay as shortcuts (use `gfn_cleanup.py` to remove them)

---

## 🗺️ Roadmap

| Version | Status | Highlights |
|---|---|---|
| **v1.0** | ✅ Done | Full sync, direct launch, interactive wizard, installer |
| **v1.1** | ✅ Done | Native artworks (zero API key), double-click installer |
| **v1.2** | 🔜 Next | Game Mode launcher, incremental sync, uninstaller |
| **v2.0** (this fork) | 🚧 In progress | gfn-electron as the only backend, `--direct-start` launch, dry-run mode, English UI ✅ |

---

## 🧪 Development

Runtime code uses only the Python 3 standard library. Tests are dev-only:

```bash
python3 -m pip install pytest
python3 -m pytest -q
```

### gfn-electron recon (Phase 1)

[`tools/gfn_recon.py`](tools/gfn_recon.py) is a read-only, stdlib-only diagnostic you run on the machine where gfn-electron is installed and signed in.
It finds the gfn-electron Flatpak and its Electron data directory, decodes the Chromium stores (Service Worker CacheStorage, IndexedDB,
Local Storage, HTTP cache), lists the owned games and the field that marks ownership, and writes a redacted report capped at about 50 KB:

```bash
# Browse your Library in gfn-electron first, then close it
python3 tools/gfn_recon.py        # writes ./gfn_recon_report.txt
```

It never opens credential stores (Cookies, Login Data, Web Data, Local State, Preferences, `Network/`), and it redacts e-mails, tokens,
JWTs, URL query values and user identifiers. Skim the report before sharing it; `gfn_recon_report.txt` is git-ignored.

---

## 🤝 Contributing

Contributions are welcome! Feel free to:

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/my-feature`)
3. Commit your changes (`git commit -m 'Add my feature'`)
4. Push to the branch (`git push origin feature/my-feature`)
5. Open a Pull Request

---

## 📄 License

[MIT](LICENSE) — open source, simple, permissive. Forked from [supernebuleux/GFNOW-SYNC](https://github.com/supernebuleux/GFNOW-SYNC).

---

## 🇫🇷 En français

GFN Sync synchronise automatiquement ta bibliothèque GeForce NOW avec Steam sur SteamOS.
Tes jeux GFN apparaissent comme raccourcis non-Steam, catégorisés « GeForce NOW », et se lancent directement dans le jeu.

**Ce fork** ([sanicki/GFNOW-SYNC](https://github.com/sanicki/GFNOW-SYNC)) passe au client communautaire [gfn-electron](https://github.com/hmlendea/gfn-electron) (Flatpak `io.github.hmlendea.geforcenow-electron`), qui deviendra le seul client pris en charge, avec un lancement via `--direct-start <cmsId>`. Ce travail est en cours sur la branche `claude/blissful-fermat-h063o2` : l'outil de diagnostic en lecture seule `tools/gfn_recon.py` est prêt ; l'extraction de la bibliothèque et le lancement gfn-electron arrivent ensuite. En attendant, le code de synchronisation fonctionne encore comme la v1.0 d'origine (client officiel NVIDIA). L'interface de l'application est désormais entièrement en anglais.

**Installation sans ligne de commande (version d'origine, client officiel) :** télécharge l'archive depuis [Releases](https://github.com/supernebuleux/GFNOW-SYNC/releases), extrais, double-clique sur « Install GFN Sync ». Ensuite, cherche « GFN Sync » dans le menu KDE (coin bas-gauche).

**Installation de ce fork :** `git clone https://github.com/sanicki/GFNOW-SYNC.git`, puis `git checkout claude/blissful-fermat-h063o2` et `bash install.sh`.

---

*Made with ❤️ for the Steam Deck community*
