![GFN Sync Banner](banner.jpg)

# 🎮 GFN Sync

**Automatically sync your GeForce NOW library to Steam on SteamOS and other Linux handhelds.**

GFN games appear as non-Steam shortcuts in your Steam library and launch straight into the stream through the community client [**gfn-electron**](https://github.com/hmlendea/gfn-electron).

[![SteamOS](https://img.shields.io/badge/SteamOS-compatible-1b2838?logo=steam&logoColor=white)](https://store.steampowered.com/steamos)
[![Python 3](https://img.shields.io/badge/Python-3.x-3776ab?logo=python&logoColor=white)](https://python.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-None-brightgreen)]()

> [!IMPORTANT]
> **This fork ([sanicki/GFNOW-SYNC](https://github.com/sanicki/GFNOW-SYNC)) uses gfn-electron as its only backend**
> (Flatpak `io.github.hmlendea.geforcenow-electron`). NVIDIA's official client is no longer supported.
>
> **Tested on:** Retroid Pocket 5 with [Pocknix OS](https://github.com/shuuri-labs/pocknix-os) 0.5.0 (aarch64),
> gfn-electron 3.1.1 from Flathub: game picker, launching from Steam, the "GeForce NOW" collection and Steam artwork.
> It should work on any Linux with Steam and the gfn-electron Flatpak, such as SteamOS on a Steam Deck, but that is untested.
>
> Upstream release archives ([supernebuleux/GFNOW-SYNC](https://github.com/supernebuleux/GFNOW-SYNC/releases)) are the older
> official-client version.

---

## ✨ Features

- 🔍 **Auto-detection** of the gfn-electron Flatpak (newest app ID first, older IDs as fallback)
- 📚 **Library extraction** from gfn-electron's own cache: only games you own, read offline
- 🎯 **Smart selection** — 2-step wizard: filter by store (Steam, Epic, Battle.net, Ubisoft...), then pick individual games
- 🚀 **Direct launch** — `flatpak run <app-id> --direct-start <cmsId>` opens the game's stream directly
- 🧪 **Dry run** — `--dry-run` shows exactly which shortcuts would be added or changed, and writes nothing
- 🖼️ **Steam artwork** — games sold on Steam get Steam's official cover, wide capsule, hero and logo, matched by title (no API key). Other games get GeForce NOW's own images from gfn-electron's cache or NVIDIA's CDN
- 📁 **Steam collection** — synced games go into a **"GeForce NOW"** collection in your Steam library (in TabMaster, filter by *Collection*). Turn it off with `--no-collection`
- 🏷️ **Tagged** — every shortcut also carries a "GeForce NOW" tag in `shortcuts.vdf`. That tag is only GFN Sync's marker for finding its own shortcuts: current Steam clients don't show it as a category or filter
- 🔁 **Idempotent** — re-running updates existing shortcuts; no duplicates
- 🧹 **Cleanup tool** — selectively remove GFN game shortcuts and their artwork
- 🎮 **Steam Input fix** — controller passthrough for special peripherals (Yoke, HOTAS...)
- 🛡️ **Safe writes** — shows the changes and asks before writing, refuses to write while Steam runs, timestamped backup of `shortcuts.vdf` on every write
- ↩️ **Undo** — `--undo` puts back `shortcuts.vdf` as it was before the last sync or cleanup, and removes the artwork that sync added
- 🖥️ **GUI + Terminal** — native KDE dialogs (kdialog) with full terminal fallback
- 📦 **Zero dependencies** — pure Python 3 stdlib, no `pip install` required

---

## 📦 Installation

```bash
git clone https://github.com/sanicki/GFNOW-SYNC.git
cd GFNOW-SYNC
bash install.sh
```

The installer adds a **"GFN Sync"** entry to the app menu that runs GFN Sync from this folder. Nothing is copied
elsewhere, so this is the only folder. If you move it, run `bash install.sh` again from its new place.

**Updating:** `cd ~/GFNOW-SYNC && git pull`, then `bash install.sh` again. Your shortcuts, collection, artwork and
`~/.config/gfn-sync/` settings are kept; none of them live in this folder.

**Upgrading from a version that copied itself to `~/gfn-sync/`:** run the installer from your `GFNOW-SYNC` clone as
above. It offers to remove that old copy, which only ever held program files.

> [!TIP]
> **Where to find the app after installing**
>
> #### Desktop Mode
> Open the **KDE menu** (bottom-left corner) → type **"GFN Sync"** in the search bar → click the app.
>
> #### Game Mode
> The app does not appear in Game Mode. Run it from **Desktop Mode**, then switch back to Game Mode: your GFN games will be in your Steam library under **Non-Steam**.

---

## 📋 Prerequisites

| Requirement | How to check | If missing |
|---|---|---|
| **Python 3** | `python3 --version` | Pre-installed on SteamOS |
| **gfn-electron** (Flatpak) | `flatpak list --app \| grep -i geforce` | `flatpak install flathub io.github.hmlendea.geforcenow-electron` |
| **Signed in to GeForce NOW** | Open gfn-electron and check | Sign in and link your stores |
| **Library cached** | Open the **Library** tab in gfn-electron | Scroll through your games so they are cached locally, then close gfn-electron |

> [!CAUTION]
> **Close Steam** before syncing. Steam rewrites `shortcuts.vdf` when it exits, so GFN Sync will not write while Steam is
> running. It offers to ask Steam to exit cleanly, and stops without writing if Steam is still running.

---

## 🚀 Usage

### From the app menu (recommended)

After installation, open the **KDE app menu** (bottom-left corner) and search for **"GFN Sync"**.

| Option | Description |
|---|---|
| 🔄 **Sync Library** | Interactive wizard to add GFN games to Steam |
| 🧹 **Cleanup** | Remove GFN game shortcuts from Steam |
| ↩️ **Undo** | Restore `shortcuts.vdf` from before the last sync or cleanup |
| 🎮 **Fix Steam Input** | Enable controller passthrough (Yoke, HOTAS...) |

### From the terminal

```bash
cd ~/GFNOW-SYNC
python3 gfn_sync_library.py --dry-run  # Preview: print the shortcut diff, write nothing
python3 gfn_sync_library.py            # Sync (interactive wizard)
python3 gfn_sync_library.py --all      # Sync every owned game, no wizard
python3 gfn_sync_library.py --undo --dry-run  # Preview what an undo would change
python3 gfn_sync_library.py --undo     # Undo the last sync or cleanup
python3 gfn_sync_library.py --steam-user 12345678  # Use this Steam profile (userdata folder number)
python3 gfn_sync_library.py --no-collection         # Sync without touching Steam collections
python3 gfn_sync_library.py --refresh-art           # Replace the selected games' artwork with Steam's
python3 gfn_sync_library.py --no-steam-art          # Use only GeForce NOW's own artwork
python3 gfn_cleanup.py                 # Cleanup
python3 gfn_steam_input_fix.py         # Steam Input fix
```

### Sync wizard walkthrough

1. Detects the gfn-electron Flatpak and its data folder
2. Reads your owned games from gfn-electron's cache
3. Lets you filter by store (Steam, Epic, Battle.net, Ubisoft, Xbox, EA, GOG...)
4. Lets you pick individual games
5. Shows the shortcut changes and asks before applying them (answer no and nothing is written)
6. Checks that Steam is closed, backs up and writes `shortcuts.vdf`
7. Adds artwork and prints the undo command. It never starts Steam: switch to Game Mode (or start Steam yourself) and your games are ready 🎮

### Undoing a sync

Every write first saves a copy next to the file: `shortcuts.vdf.gfnsync-<sync|cleanup|undo>-<date>-<time>.bak`.

- `python3 gfn_sync_library.py --undo` restores the newest sync or cleanup backup. It shows the diff, asks, checks that Steam is closed, and removes artwork for the GFN shortcuts it drops. Your other shortcuts come back exactly as they were in the backup.
- Changes made in Steam after that sync (a shortcut you added or renamed, a Pocknix launch wrapper) are reverted too, since the whole file is restored. The diff shows them before you confirm.
- The undo saves its own `…gfnsync-undo-….bak` first; `--undo <that file>` reverts the undo. A plain `--undo` never picks an undo backup, so running it twice doesn't flip back and forth.
- `--undo <file>` restores a specific backup. To remove only some GFN games and keep the rest, use `gfn_cleanup.py` instead.
- The "GeForce NOW" collection follows along: games the undo removes leave it, games it brings back rejoin it. Only that collection is changed; the rest of Steam's collection file is left as it is (it is backed up too, as `cloud-storage-namespace-1.json.gfnsync-…bak` in `config/cloudstorage/`).

---

## 🔧 How It Works

### Game Extraction

gfn-electron hosts NVIDIA's GeForce NOW web app. The app's service worker caches its GraphQL responses
(`https://apps.gxn.nvidia.com/graphql`) in Chromium's CacheStorage, inside the Flatpak's data folder:

```
~/.var/app/io.github.hmlendea.geforcenow-electron/config/GeForce NOW/
  Service Worker/CacheStorage/
```

GFN Sync reads those cache entries (Chromium Simple Cache format) and parses the JSON. Each game has a list of
`variants`, one per store; a variant's `id` is its **cmsId**. A game is yours when one variant has
`gfn.library.selected == true`: the store version GeForce NOW uses by default. If you own the game on other stores too
(their library status is `PLATFORM_SYNC` or `MANUAL` rather than `NOT_OWNED`), those versions are offered as well.
In the picker the game appears under each of those stores, labelled *(also owned on …)*. A game gets one shortcut, for
the version you tick. Ticking another store version of a game you already synced switches that shortcut to it (same
appid, so artwork and collection stay), which matters when your saves live on one store. `--all` keeps the version a
game is already synced as, otherwise GeForce NOW's default. When a game appears in several cached responses, the newest
one wins.

### Direct Launch

gfn-electron accepts `--direct-start <cmsId>` (digits only) and opens
`https://play.geforcenow.com/mall/#/streamer?launchSource=GeForceNOW&cmsId=<cmsId>`. Its Flatpak start script passes
arguments through, so each shortcut is:

| Field | Value |
|---|---|
| `Exe` | `"/usr/bin/flatpak"` |
| `StartDir` | `"/usr/bin"` |
| `LaunchOptions` | `run <app-id> --direct-start <cmsId>` |
| `FlatpakAppID` | `<app-id>` (detected at runtime) |
| `tags` | `GeForce NOW` (GFN Sync's own marker; Steam no longer turns it into a collection, and tag filters such as TabMaster's match Steam store tags, not this field) |

### Artwork (zero API key)

GeForce NOW's data has no Steam app number, so each game is looked up on Steam by title:

1. **Steam store search** (`store.steampowered.com/api/storesearch`). A result counts only if its name equals the
   game's title once ™/®, accents and punctuation are ignored, or, failing that, if exactly one result differs only by
   words like *PC Edition*. Steam's search returns nothing for some long edition titles, so the title cut at a spaced
   dash is tried next (*Dragon Age™: Inquisition - Game of the Year Edition* → *Dragon Age Inquisition*). No match
   means no Steam art: it never guesses. A few known cases are built in (*Disco Elysium* → *The Final Cut*,
   *Tomb Raider* 2013).
2. **Steam's image list** (`api.steampowered.com/IStoreBrowseService/GetItems`) gives the file names; images come from
   `shared.steamstatic.com`: cover `library_600x900_2x` (600×900), wide `header_2x`/`header`, hero
   `library_hero_2x` (3840×1240), and `logo.png`. If a download fails, Steam's own cached copy in
   `appcache/librarycache/<appid>/` is used.
3. **GeForce NOW art** fills every slot still empty: images carved from gfn-electron's HTTP cache (`Cache/Cache_Data`),
   else NVIDIA's CDN. Blizzard games that aren't sold on Steam get only this.

Existing images are never overwritten, except with `--refresh-art`, which moves them to
`userdata/<id>/config/gfnsync-art-backup-<time>/` first (copy them back into `grid/` to undo).
Only game titles and appids are sent to Steam.

**Fix a match:** create `~/.config/gfn-sync/steam_appids.json` mapping a game's cmsId (shown in `--dry-run`) to a Steam
appid, or to `0` for no Steam art, then sync again with `--refresh-art`:

```json
{ "100480411": 632470, "17940911": 0 }
```

### Steam Integration

Shortcuts are written to `shortcuts.vdf` using **signed int32** appids (unsigned values make Steam reject the file),
through the bundled `vdf/` module. Existing GFN Sync shortcuts are found by their **GeForce NOW tag + `--direct-start <digits>`**,
so re-syncing updates them in place; other shortcuts, including a plain gfn-electron launcher, are never modified.
Steam spells some keys differently on different systems (`AppName` / `appname`), so keys are matched case-insensitively.

### Steam Collection

Steam keeps collections in `userdata/<id>/config/cloudstorage/cloud-storage-namespace-1.json`, a list of
`["user-collections.<id>", {key, timestamp, value, version, ...}]` entries whose `value` is
`{"id", "name", "added": [appids], "removed": []}`. Steam also keeps a device-only copy of non-Steam members in
`localconfig.vdf`. GFN Sync writes it the same way [Steam ROM Manager](https://github.com/SteamGridDB/steam-rom-manager)
does: it updates one entry, `user-collections.gfnsync-R2VGb3JjZSBOT1c` (base64 of "GeForce NOW"), in place with
`version` and `timestamp` set to the current time, lists shortcuts by their unsigned 32-bit appid, leaves every other
entry alone, and lets Steam update `localconfig.vdf` itself. If you already have a collection named "GeForce NOW",
that one is used instead. Cleanup and undo remove games from it, and GFN Sync's own collection is marked deleted once
it is empty. Steam must be closed while this is written, like `shortcuts.vdf`.

The `tags` field is still written, but only as GFN Sync's marker: Steam no longer turns it into a collection.

---

## 🗂️ Project Structure

```
GFNOW-SYNC/
├── gfn_config.py            # Backend config: Flatpak IDs, data folder names, paths
├── gfn_common.py            # Shared backend: extraction, cache parser, VDF, GUI, Steam checks
├── gfn_collections.py       # The "GeForce NOW" Steam collection
├── gfn_steam_art.py         # Steam app matching and Steam artwork
├── gfn_sync_library.py      # Main sync wizard (--dry-run, --all)
├── gfn_cleanup.py           # Shortcut removal tool
├── gfn_steam_input_fix.py   # Controller passthrough fix
├── gfn-sync.sh              # Bash launcher menu
├── gfn-sync.desktop         # KDE app menu entry
├── install.sh               # Installer
├── Install GFN Sync.desktop # Double-click installer (for archives)
├── vdf/                     # Embedded binary VDF module (zero dependencies)
│   ├── __init__.py
│   └── vdict.py
├── tools/
│   ├── gfn_recon.py         # Read-only gfn-electron storage recon (diagnostics)
│   ├── steam_collections_recon.py  # Read-only look at where Steam stores collections
│   ├── steam_art_recon.py   # Read-only check of the Steam artwork lookup
│   ├── gfn_library_check.py # Why a game is (not) in the list: its status in the cache
│   └── shortcuts_diff.py    # Field-level diff of two shortcuts.vdf files
├── tests/                   # pytest suite and fixtures (dev-only, not installed)
├── LICENSE                  # MIT License
└── README.md
```

---

## ❓ Troubleshooting

| Problem | Solution |
|---|---|
| *"GFN Sync" doesn't appear in menu, or does nothing* | Run `bash install.sh` again from your `GFNOW-SYNC` folder (needed after moving the folder), then log out/in, or search "GFN" in the KDE menu |
| *"gfn-electron not found"* | `flatpak install flathub io.github.hmlendea.geforcenow-electron` |
| *"No games found"* | Open gfn-electron, open the **Library** tab and scroll through it, close it, retry. Check your stores are linked in GFN |
| *Fewer games than in GFN* | Only the games in gfn-electron's cache are found; scroll the whole Library in gfn-electron, then re-sync |
| *"Steam not found"* | The terminal lists the Steam folders and profiles it checked. Pass your profile with `--steam-user <number>` (the folder name under `userdata/`) |
| *"Steam is still running"* | Exit Steam completely (in Game Mode: switch to Desktop Mode and quit Steam), then retry |
| *Shortcuts don't appear in Steam* | Restart Steam. Compare with the backup: `python3 tools/shortcuts_diff.py shortcuts.vdf.gfnsync-sync-<date>-<time>.bak shortcuts.vdf` |
| *No "GeForce NOW" collection in Steam* | Was Steam closed during the sync? Did it say `Steam collection not written`? If Steam has never created its collections file, start Steam once and sync again. In TabMaster, use a **Collection** filter; its *Tags* filter matches Steam store tags, which non-Steam shortcuts never have |
| *A game I have on GeForce NOW is missing from the list* | GFN Sync lists only games gfn-electron has cached as yours (a store version with `selected: true`). Open gfn-electron, scroll through your whole **Library**, close it and try again. If it's still missing, run `python3 tools/gfn_library_check.py <part of the title>`: it shows how the game is marked in the cache, without changing anything |
| *A game launches the wrong store version (e.g. Epic, but your save is on Steam)* | Run the sync, open that store (e.g. **Steam**) in the store step and tick the game there: it is labelled *(also owned on …; ticking switches the shortcut to …)*. The existing shortcut is updated to launch that version |
| *Synced the wrong games* | `python3 gfn_sync_library.py --undo` (see *Undoing a sync*), or `gfn_cleanup.py` to remove a few |
| *A game opens the GFN home page instead of the game* | The cmsId may have changed; re-sync to refresh the launch options |
| *Launch wrappers (`... %command%`)* | Plugins such as Pocknix Control prefix shortcuts with `pocknix-game-launch %command%`; you can add `gamemoderun %command%` yourself. Re-syncing keeps any prefix ending in `%command%` and only updates what follows it |
| *Missing or wrong game artwork* | The terminal lists each game's Steam match. Pin or skip a game in `~/.config/gfn-sync/steam_appids.json` (see *Artwork*), then sync with `--refresh-art`. Games synced before Steam artwork existed keep their old images until you run `--refresh-art`. You can also add images yourself in `userdata/<id>/config/grid/` |
| *Controller not working in GFN* | Run `gfn_steam_input_fix.py`, then configure the controller mapping in Steam's controller settings for the game |
| *"Permission denied"* | Run `bash install.sh` again from your `GFNOW-SYNC` folder (it makes the scripts runnable) |
| *kdialog not available* | Normal on non-KDE systems. The terminal fallback works identically |

---

## 🔄 Re-syncing

The sync script is **idempotent** — run it as many times as you want:
- Existing games are **updated** (matched by tag + cmsId, no duplicates)
- New games are **added**
- Synced games are added to the "GeForce NOW" collection if they aren't in it yet (games you took out of it by hand are put back when you re-sync them)
- Games you no longer own stay as shortcuts (use `gfn_cleanup.py` to remove them)

Run `--dry-run` first to see exactly what will change.

---

## 🗺️ Roadmap

| Version | Status | Highlights |
|---|---|---|
| **v1.0** | ✅ Done (upstream) | Full sync, direct launch, interactive wizard, installer |
| **v1.1** | ✅ Done (upstream) | Native artworks (zero API key), double-click installer |
| **v2.0** (this fork) | ✅ Works on device | gfn-electron as the only backend, `--direct-start` launch, dry run, undo, English UI |
| **v2.1** (this fork) | ✅ Works on device | "GeForce NOW" Steam collection (usable in TabMaster with a Collection filter) |
| **v2.2** (this fork) | ✅ Works on device | Official Steam artwork for games sold on Steam |

---

## 🧪 Development

Runtime code uses only the Python 3 standard library. Tests are dev-only:

```bash
python3 -m pip install pytest
python3 -m pytest -q
```

The tests use fixtures built from a real (redacted) recon report: owned-game extraction, exact launch strings,
idempotent re-sync, cleanup leaving other shortcuts alone, a byte-identical `shortcuts.vdf` round trip, dry run
writing nothing, and refusal to write while Steam runs.

### gfn-electron recon

[`tools/gfn_recon.py`](tools/gfn_recon.py) is a read-only, stdlib-only diagnostic for the machine where gfn-electron is
installed and signed in. It finds the Flatpak and its data folder, decodes the Chromium stores (CacheStorage, IndexedDB,
Local Storage, HTTP cache), lists the owned games and the ownership field, and writes a redacted report of about 50 KB at most:

```bash
# Browse your Library in gfn-electron first, then close it
python3 tools/gfn_recon.py        # writes ./gfn_recon_report.txt
```

It never opens credential stores (Cookies, Login Data, Web Data, Local State, Preferences, `Network/`), and it redacts
e-mails, tokens, JWTs, URL query values and user/session identifiers. Skim the report before sharing it;
`gfn_recon_report.txt` is git-ignored.

### Steam collections recon

[`tools/steam_collections_recon.py`](tools/steam_collections_recon.py) shows where and how this Steam client stores
collections, so the planned collection support writes the same format. In Steam, create a collection named
**GFN Probe** holding one or two GFN shortcuts and one ordinary Steam game, exit Steam completely, then:

```bash
python3 tools/steam_collections_recon.py   # writes ./steam_collections_report.txt
```

It only reads. For `config/cloudstorage/*.json` it prints collection entries (name, id, members) and, for every other
entry, just the key, metadata and value size. From `localconfig.vdf` it reads only a `user-collections` value. In
`htmlcache` it reads only the `Local Storage/leveldb` files and summarizes only keys about collections; credential
stores such as Cookies are never opened. `steam_collections_report.txt` is git-ignored.

### Steam artwork recon

[`tools/steam_art_recon.py`](tools/steam_art_recon.py) checks the planned Steam-artwork lookup without writing any
artwork. For each owned GFN game it searches the Steam store by title and prints the match decision, asks Steam for the
matched apps' artwork list, test-downloads the images of the first few matches into memory, and lists what Steam already
cached in `appcache/librarycache`. It sends only game titles and appids to Steam.

```bash
python3 tools/steam_art_recon.py   # writes ./steam_art_report.txt
```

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
gfn-electron is a separate project by Horațiu Mlendea, licensed GPL-3.0; GFN Sync only launches it and reads its cache.

---

## 🇫🇷 En français

GFN Sync synchronise automatiquement ta bibliothèque GeForce NOW avec Steam sur SteamOS et d'autres consoles portables Linux.
Tes jeux GFN apparaissent comme raccourcis non-Steam, catégorisés « GeForce NOW », et se lancent directement dans le jeu.

**Ce fork** ([sanicki/GFNOW-SYNC](https://github.com/sanicki/GFNOW-SYNC)) utilise uniquement le client communautaire
[gfn-electron](https://github.com/hmlendea/gfn-electron) (Flatpak `io.github.hmlendea.geforcenow-electron`) ; le client officiel NVIDIA
n'est plus pris en charge. Chaque jeu se lance avec `flatpak run <app-id> --direct-start <cmsId>`. La bibliothèque est lue dans le cache
de gfn-electron (seulement les jeux que tu possèdes). Testé sur une Retroid Pocket 5 sous Pocknix OS 0.5.0.

**Installation :** `git clone https://github.com/sanicki/GFNOW-SYNC.git`, puis `cd GFNOW-SYNC` et `bash install.sh`. Le menu lance GFN Sync depuis ce dossier, sans copie ailleurs ; l'installateur propose de supprimer l'ancienne copie `~/gfn-sync` des versions précédentes. Pour mettre à jour : `cd ~/GFNOW-SYNC && git pull`, puis `bash install.sh` à nouveau.
Ouvre gfn-electron, parcours ta Bibliothèque, ferme-le, ferme Steam, puis lance « GFN Sync » depuis le menu KDE.
`python3 gfn_sync_library.py --dry-run` affiche les changements sans rien écrire ; sans `--dry-run`, le script les affiche et demande confirmation avant d'écrire.
`python3 gfn_sync_library.py --undo` remet `shortcuts.vdf` comme avant la dernière synchronisation ou le dernier nettoyage.
Les jeux synchronisés sont rangés dans une collection Steam « GeForce NOW » (`--no-collection` pour ne pas y toucher).
Les jeux vendus sur Steam reçoivent les visuels officiels de Steam (`--refresh-art` remplace les anciens, `--no-steam-art` garde ceux de GeForce NOW). L'interface de l'application est en anglais.

---

*Made with ❤️ for the Steam Deck community*
