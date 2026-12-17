"""Dev-only tests for the gfn-electron backend: extraction, launch, sync, cleanup, VDF."""
import copy
import json
import os
import stat
import struct
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import builders as B  # noqa: E402
import gfn_cleanup  # noqa: E402
import gfn_common as C  # noqa: E402
import gfn_config  # noqa: E402
import gfn_sync_library as S  # noqa: E402

APP_ID = "io.github.hmlendea.geforcenow-electron"
OWNED = {
    "102348311": ("Diablo® IV", "Battle.net"),
    "102332611": ("The Elder Scrolls V: Skyrim Special Edition", "Steam"),
    "100358911": ("Baldur's Gate 3", "Steam"),
}
# Shape of the gfn-electron launcher shortcut seen in the recon report
# (Pocknix OS adds it; lowercase appname/exe keys, wrapper, no tags).
POCKNIX_LAUNCHER = {
    "appid": -123456789,
    "appname": "GeForce NOW",
    "exe": '"/usr/bin/flatpak"',
    "StartDir": '"/var/lib/flatpak/exports/share/applications/"',
    "LaunchOptions": 'pocknix-game-launch %command% "run" "--branch=stable" '
                     '"--arch=aarch64" "io.github.hmlendea.geforcenow-electron"',
    "FlatpakAppID": "",
    "tags": {},
}


# ── library extraction ──────────────────────────
@pytest.fixture()
def userdata(tmp_path):
    ud = tmp_path / "GeForce NOW"
    games = B.recon_games()
    old = copy.deepcopy(games[0])  # Diablo IV, older response: STEAM variant selected
    old["variants"][0]["gfn"]["library"]["selected"] = False
    old["variants"][1]["gfn"]["library"]["selected"] = True
    no_library = copy.deepcopy(games[2])  # newer response without library fields
    for v in no_library["variants"]:
        v["gfn"]["library"] = None
    B.write_cachestorage(str(ud), [
        ("a_old", "https://apps.gxn.nvidia.com/graphql?x", B.json_bytes(B.graphql_response([old])), 1000),
        ("b_main", "https://apps.gxn.nvidia.com/graphql?y", B.json_bytes(B.graphql_response(games[:2])), 2000),
        ("c_gzip", "https://apps.gxn.nvidia.com/graphql?z", B.json_bytes(B.graphql_response(games[2:]), gz=True), 2100),
        ("d_nolib", "https://apps.gxn.nvidia.com/graphql?w", B.json_bytes(B.graphql_response([no_library])), 3000),
        ("e_js", "https://play.geforcenow.com/mall/main.js",
         b'var a={"variants":[],"selected":true,cmsId:1};', 3100),
    ])
    return str(ud)


def test_only_owned_games_are_returned(userdata):
    games = C.extract_games(userdata)
    assert {k: (v["title"], v["store"]) for k, v in games.items()} == OWNED


def test_extracted_images_are_cdn_urls(userdata):
    games = C.extract_games(userdata)
    imgs = games["100358911"]["images"]
    assert set(imgs) == {"TV_BANNER", "HERO_IMAGE"}
    assert all(u.startswith("https://img.nvidiagrid.net/apps/") for u in imgs.values())


def test_clean_title_strips_zero_width_characters():
    assert C.clean_title("Shadow of the Tomb Raider\u200b™  Definitive") == \
        "Shadow of the Tomb Raider™ Definitive"


# ── launch strings ──────────────────────────────
def test_launch_options_exact():
    assert C.build_launch_options(APP_ID, "102348311") == \
        "run io.github.hmlendea.geforcenow-electron --direct-start 102348311"


@pytest.mark.parametrize("bad", ["", "12a", "123; rm -rf ~", " 123", "1 2", None, 123])
def test_launch_options_reject_non_numeric(bad):
    with pytest.raises(ValueError):
        C.build_launch_options(APP_ID, bad)


def test_new_shortcut_fields_exact(userdata):
    games = C.extract_games(userdata)
    vdf, changes, created, appid_map = S.plan_sync({"shortcuts": {}}, ["102348311"], games, APP_ID)
    sc = vdf["shortcuts"]["0"]
    assert sc["Exe"] == '"/usr/bin/flatpak"'
    assert sc["StartDir"] == '"/usr/bin"'
    assert sc["LaunchOptions"] == "run io.github.hmlendea.geforcenow-electron --direct-start 102348311"
    assert sc["FlatpakAppID"] == APP_ID
    assert sc["tags"] == {"0": "GeForce NOW"}
    assert sc["AppName"] == "Diablo® IV"
    assert -2**31 <= sc["appid"] < 0  # signed int32 with the high bit set
    assert appid_map["102348311"] == sc["appid"] & 0xFFFFFFFF
    assert changes[0][0] == "ADD" and created == [("Diablo® IV", "0", "102348311")]


# ── idempotent re-sync ──────────────────────────
def test_resync_is_idempotent(userdata):
    games = C.extract_games(userdata)
    base = {"shortcuts": {"0": copy.deepcopy(POCKNIX_LAUNCHER)}}
    first, _, _, _ = S.plan_sync(base, sorted(games), games, APP_ID)
    second, changes, _, _ = S.plan_sync(first, sorted(games), games, APP_ID)
    assert [c[0] for c in changes] == ["KEEP"] * 3
    assert C.write_binary_vdf(second) == C.write_binary_vdf(first)
    assert len(second["shortcuts"]) == 4
    assert second["shortcuts"]["0"] == POCKNIX_LAUNCHER


def test_existing_lowercase_keys_are_updated_in_place(userdata):
    games = C.extract_games(userdata)
    old = {"appid": -5, "appname": "Old name", "exe": '"/usr/bin/flatpak"',
           "LaunchOptions": "run com.github.hmlendea.gfn-electron --direct-start 100358911",
           "tags": {"0": "Favorites", "1": "geforce now"}}
    vdf, changes, _, appid_map = S.plan_sync({"shortcuts": {"0": old}}, ["100358911"], games, APP_ID)
    sc = vdf["shortcuts"]["0"]
    assert changes[0][0] == "UPDATE" and len(vdf["shortcuts"]) == 1
    assert sc["appname"] == "Baldur's Gate 3" and "AppName" not in sc
    assert sc["LaunchOptions"] == f"run {APP_ID} --direct-start 100358911"
    assert sc["tags"] == {"0": "Favorites", "1": "geforce now"}  # other tags kept
    assert sc["appid"] == -5 and appid_map["100358911"] == (-5) & 0xFFFFFFFF


# ── cleanup ─────────────────────────────────────
def _shortcut(name, launch, tags):
    return {"appid": -1000 - len(name), "AppName": name, "Exe": '"/usr/bin/flatpak"',
            "LaunchOptions": launch, "tags": tags}


def test_cleanup_only_matches_tagged_direct_start_games():
    gfn = {"0": "GeForce NOW"}
    shortcuts = {
        "0": copy.deepcopy(POCKNIX_LAUNCHER),
        "1": _shortcut("Bare launcher", f"run {APP_ID}", gfn),
        "2": _shortcut("No digits", f"run {APP_ID} --direct-start", gfn),
        "3": _shortcut("Not numeric", f"run {APP_ID} --direct-start abc", gfn),
        "4": _shortcut("Untagged game", f"run {APP_ID} --direct-start 111", {}),
        "5": _shortcut("Other game", "-fullscreen", {"0": "Emulators"}),
        "6": _shortcut("Synced game", f"run {APP_ID} --direct-start 102348311", gfn),
        "7": _shortcut("Substring only", f"run {APP_ID} --direct-start=222", gfn),
    }
    found = gfn_cleanup.find_gfn_shortcuts(shortcuts)
    assert [(idx, name, cms) for idx, name, _a, cms in found] == [("6", "Synced game", "102348311")]


def test_cleanup_renumbers_in_numeric_order():
    shortcuts = {str(i): {"AppName": f"s{i}"} for i in range(12)}
    out = gfn_cleanup.remove_shortcuts(shortcuts, ["1"])
    assert [sc["AppName"] for sc in out.values()] == [f"s{i}" for i in range(12) if i != 1]
    assert list(out) == [str(i) for i in range(11)]


# ── VDF ─────────────────────────────────────────
def _vdf_bytes():
    """Hand-written binary shortcuts.vdf: mixed key case, signed appid, nested tags."""
    def s(t, k, v):
        return bytes([t]) + k.encode() + b"\0" + v.encode() + b"\0"

    def i(k, v):
        return b"\x02" + k.encode() + b"\0" + struct.pack("<i", v)

    entry = (b"\x000\0" + i("appid", -1525612341) + s(1, "appname", "Café ™")
             + s(1, "exe", '"/usr/bin/flatpak"') + s(1, "LaunchOptions", "run x --direct-start 1")
             + i("IsHidden", 0) + b"\x00tags\0" + s(1, "0", "GeForce NOW") + b"\x08" + b"\x08")
    return b"\x00shortcuts\0" + entry + b"\x08\x08"


@pytest.mark.parametrize("use_lib", [True, False])
def test_vdf_round_trip_is_byte_identical(monkeypatch, use_lib):
    monkeypatch.setattr(C, "HAS_VDF_LIB", use_lib)
    data = _vdf_bytes()
    parsed = C.parse_binary_vdf(data)
    sc = parsed["shortcuts"]["0"]
    assert sc["appid"] == -1525612341 and sc["appname"] == "Café ™"
    assert sc["tags"] == {"0": "GeForce NOW"}
    assert C.write_binary_vdf(parsed) == data


def test_generated_appid_is_signed_int32():
    appid = C.generate_shortcut_appid('"/usr/bin/flatpak"', "Diablo® IV")
    assert -2**31 <= appid < 0
    data = C.write_binary_vdf({"shortcuts": {"0": {"appid": appid}}})
    assert C.parse_binary_vdf(data)["shortcuts"]["0"]["appid"] == appid


# ── Simple Cache + artwork ──────────────────────
@pytest.mark.parametrize("sha", [False, True])
def test_simple_cache_layout(sha):
    e = B.simple_cache_entry("1/0/https://img.nvidiagrid.net/a.jpg", b"BODY", b"META", sha)
    assert C.parse_simple_cache_bytes(e) == ("1/0/https://img.nvidiagrid.net/a.jpg", b"BODY")


def test_artwork_carver_matches_http_cache_keys(tmp_path):
    jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 2000
    d = tmp_path / "Cache_Data"
    d.mkdir()
    (d / "x_0").write_bytes(B.simple_cache_entry(
        "1/0/_dk_https://geforcenow.com https://geforcenow.com https://img.nvidiagrid.net/apps/g/ZZ/HERO.jpg?w=1",
        jpeg))
    imgs = C._extract_images_from_cache(str(d))
    assert imgs["https://img.nvidiagrid.net/apps/g/ZZ/HERO.jpg?w=1"] == jpeg
    assert imgs["https://img.nvidiagrid.net/apps/g/ZZ/HERO.jpg"] == jpeg


# ── config ──────────────────────────────────────
def test_detect_backend_prefers_newest_installed_id(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ud = tmp_path / ".var/app/com.github.hmlendea.geforcenow-electron/config/geforcenow-electron"
    ud.mkdir(parents=True)
    installed = {"com.github.hmlendea.geforcenow-electron"}
    assert gfn_config.detect_backend(lambda i: i in installed) == \
        ("com.github.hmlendea.geforcenow-electron", str(ud))
    assert gfn_config.detect_backend(lambda i: False) == (None, None)


# ── end to end (fake HOME, fake flatpak) ────────
STEAM64 = 76561198000000001
STEAM3 = str(STEAM64 - 76561197960265728)


@pytest.fixture()
def fake_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    ud = home / ".var/app" / APP_ID / "config" / "GeForce NOW"
    B.write_cachestorage(str(ud), [("main", "https://apps.gxn.nvidia.com/graphql?q",
                                    B.json_bytes(B.graphql_response(B.recon_games())), 1000)])
    steam = home / ".local/share/Steam"
    (steam / "config").mkdir(parents=True)
    (steam / "config/loginusers.vdf").write_text(
        f'"users"\n{{\n\t"{STEAM64}"\n\t{{\n\t\t"AccountName"\t\t"x"\n\t\t"MostRecent"\t\t"1"\n\t}}\n}}\n')
    cfg = steam / "userdata" / STEAM3 / "config"
    cfg.mkdir(parents=True)
    vdf_path = cfg / "shortcuts.vdf"
    vdf_path.write_bytes(C.write_binary_vdf({"shortcuts": {"0": copy.deepcopy(POCKNIX_LAUNCHER)}}))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "flatpak"
    fake.write_text(f'#!/bin/sh\n[ "$1" = info ] && [ "$2" = "{APP_ID}" ] && exit 0\nexit 1\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return vdf_path


def test_dry_run_prints_diff_and_writes_nothing(fake_env):
    before = fake_env.read_bytes()
    listing = sorted(os.listdir(fake_env.parent))
    out = subprocess.run([sys.executable, os.path.join(ROOT, "gfn_sync_library.py"), "--dry-run"],
                         capture_output=True, text=True, env=os.environ.copy(), cwd=ROOT)
    assert out.returncode == 0, out.stderr
    assert "+ ADD    Baldur's Gate 3 [Steam] cmsId=100358911" in out.stdout
    assert f"LaunchOptions='run {APP_ID} --direct-start 102348311'" in out.stdout
    assert "3 to add, 0 to update, 0 unchanged; 1 other shortcut(s) left as they are." in out.stdout
    assert fake_env.read_bytes() == before
    assert sorted(os.listdir(fake_env.parent)) == listing


@pytest.fixture()
def quiet_gui(monkeypatch):
    for mod in (S, gfn_cleanup):
        monkeypatch.setattr(mod, "gui_info", lambda *a: None)
        monkeypatch.setattr(mod, "gui_error", lambda *a: None)
    monkeypatch.setattr(C, "_download_image", lambda url: None)


def answers(**by_title):
    """gui_yesno stub: answer by dialog title; anything else is 'no'."""
    return lambda title, question: by_title.get(title, False)


YES_APPLY = answers(**{"Apply these changes?": True})


def test_sync_refuses_while_steam_runs(fake_env, quiet_gui, monkeypatch):
    before = fake_env.read_bytes()
    monkeypatch.setattr(S, "is_steam_running", lambda: True)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)  # yes to apply, no to closing Steam
    assert S.main(["--all"]) == 1
    assert fake_env.read_bytes() == before
    assert os.listdir(fake_env.parent) == ["shortcuts.vdf"]


def test_real_sync_then_cleanup(fake_env, quiet_gui, monkeypatch):
    original = fake_env.read_bytes()
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    assert S.main(["--all"]) == 0
    backups = [f for f in os.listdir(fake_env.parent) if f.endswith(".bak")]
    assert len(backups) == 1
    assert (fake_env.parent / backups[0]).read_bytes() == original
    synced = C.parse_binary_vdf(fake_env.read_bytes())["shortcuts"]
    assert synced["0"] == POCKNIX_LAUNCHER and len(synced) == 4

    # second run: idempotent
    after_first = fake_env.read_bytes()
    assert S.main(["--all"]) == 0
    assert fake_env.read_bytes() == after_first

    # cleanup everything GFN Sync added -> back to the original shortcuts
    monkeypatch.setattr(gfn_cleanup, "is_steam_running", lambda: False)
    monkeypatch.setattr(gfn_cleanup, "gui_yesno", lambda *a: True)
    monkeypatch.setattr(gfn_cleanup, "gui_checklist_cleanup", lambda items: [k for k, _ in items])
    user_dir = str(fake_env.parent.parent)
    assert gfn_cleanup.process_user_dir(user_dir) == 3
    assert fake_env.read_bytes() == original


# ── Pocknix wrapper and shortcuts diff ──────────
def test_resync_keeps_command_wrapper(userdata):
    games = C.extract_games(userdata)
    first, _, _, _ = S.plan_sync({"shortcuts": {}}, ["102348311"], games, APP_ID)
    # What the Pocknix Control sweep does to every non-Steam shortcut:
    sc = first["shortcuts"]["0"]
    sc["LaunchOptions"] = "pocknix-game-launch %command% " + sc["LaunchOptions"]
    second, changes, _, _ = S.plan_sync(first, ["102348311"], games, APP_ID)
    assert changes[0][0] == "KEEP"
    assert second["shortcuts"]["0"]["LaunchOptions"] == \
        f"pocknix-game-launch %command% run {APP_ID} --direct-start 102348311"
    assert gfn_cleanup.find_gfn_shortcuts(second["shortcuts"])[0][3] == "102348311"


def test_wrapper_kept_when_launch_args_change(userdata):
    games = C.extract_games(userdata)
    old = {"appid": -7, "AppName": "Diablo® IV", "Exe": '"/usr/bin/flatpak"',
           "LaunchOptions": "gamemoderun %command% run com.github.hmlendea.gfn-electron --direct-start 102348311",
           "tags": {"0": "GeForce NOW"}}
    vdf, changes, _, _ = S.plan_sync({"shortcuts": {"0": old}}, ["102348311"], games, APP_ID)
    assert changes[0][0] == "UPDATE"
    assert vdf["shortcuts"]["0"]["LaunchOptions"] == \
        f"gamemoderun %command% run {APP_ID} --direct-start 102348311"


def test_merge_launch_options():
    d = f"run {APP_ID} --direct-start 1"
    assert C.merge_launch_options("", d) == d
    assert C.merge_launch_options("-fullscreen", d) == d
    assert C.merge_launch_options("a %command% b", d) == f"a %command% {d}"


def test_shortcuts_diff_tool(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import shortcuts_diff as D
    launcher = copy.deepcopy(POCKNIX_LAUNCHER)
    game = {"appid": -99, "AppName": "G", "LaunchOptions": f"run {APP_ID} --direct-start 5",
            "tags": {"0": "GeForce NOW"}}
    a, b = tmp_path / "a.vdf", tmp_path / "b.vdf"
    a.write_bytes(C.write_binary_vdf({"shortcuts": {"0": launcher}}))
    launcher2 = dict(launcher, LastPlayTime=123)
    b.write_bytes(C.write_binary_vdf({"shortcuts": {"0": launcher2, "1": game}}))
    out = D.diff(D.load(str(a)), D.load(str(b)))
    assert out == ["+ added:   G [GeForce NOW]", "~ changed: GeForce NOW",
                   "    lastplaytime: None -> 123"]
    assert D.main([str(a), str(a)]) == 0



def test_declining_confirmation_writes_nothing(fake_env, quiet_gui, monkeypatch):
    before = fake_env.read_bytes()
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", answers())
    assert S.main(["--all"]) == 0
    assert fake_env.read_bytes() == before
    assert os.listdir(fake_env.parent) == ["shortcuts.vdf"]


def test_wizard_selection_only_syncs_picked_games(fake_env, quiet_gui, monkeypatch):
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    monkeypatch.setattr(S, "gui_checklist_stores", lambda counts: list(counts))
    monkeypatch.setattr(S, "gui_checklist_games", lambda by_store, synced: ["100358911"])
    assert S.main([]) == 0
    synced = C.parse_binary_vdf(fake_env.read_bytes())["shortcuts"]
    assert [C.gfn_game_cms_id(sc) for sc in synced.values()] == [None, "100358911"]


def _grid(fake_env):
    return fake_env.parent / "grid"


def test_undo_restores_pre_sync_file_and_removes_artwork(fake_env, quiet_gui, monkeypatch):
    original = fake_env.read_bytes()
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 200
    monkeypatch.setattr(C, "_download_image", lambda url: jpeg)
    assert S.main(["--all"]) == 0
    assert len(list(_grid(fake_env).iterdir())) > 0
    after_sync = fake_env.read_bytes()

    # dry run of the undo changes nothing
    assert S.main(["--undo", "--dry-run"]) == 0
    assert fake_env.read_bytes() == after_sync

    # declining changes nothing
    assert S.main(["--undo"]) == 0
    assert fake_env.read_bytes() == after_sync

    monkeypatch.setattr(S, "gui_yesno", answers(**{"Undo?": True}))
    assert S.main(["--undo"]) == 0
    assert fake_env.read_bytes() == original
    assert list(_grid(fake_env).iterdir()) == []
    undo_backups = [b for b in C.list_backups(str(fake_env)) if b[1] == "undo"]
    assert len(undo_backups) == 1
    assert open(undo_backups[0][0], "rb").read() == after_sync

    # --undo again picks the sync backup, not its own safety copy: nothing left to undo
    assert S.main(["--undo"]) == 0
    assert fake_env.read_bytes() == original

    # the undo itself can be reverted with the safety backup it printed
    assert S.main(["--undo", undo_backups[0][0]]) == 0
    assert fake_env.read_bytes() == after_sync


def test_undo_refuses_while_steam_runs(fake_env, quiet_gui, monkeypatch):
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    assert S.main(["--all"]) == 0
    after_sync = fake_env.read_bytes()
    monkeypatch.setattr(S, "is_steam_running", lambda: True)
    monkeypatch.setattr(S, "gui_yesno", answers(**{"Undo?": True}))
    assert S.main(["--undo"]) == 1
    assert fake_env.read_bytes() == after_sync


def test_backup_names_and_order(tmp_path):
    f = tmp_path / "shortcuts.vdf"
    f.write_bytes(b"x")
    for name in ["shortcuts.vdf.gfnsync-sync-20261201-100000.bak",
                 "shortcuts.vdf.gfnsync-cleanup-20261202-100000.bak",
                 "shortcuts.vdf.gfnsync-undo-20261203-100000.bak",
                 "shortcuts.vdf.gfnsync-sync-20261202-100000-1.bak",
                 "shortcuts.vdf.bak", "other.vdf.gfnsync-sync-20261209-100000.bak"]:
        (tmp_path / name).write_bytes(b"y")
    got = [(os.path.basename(p), k) for p, k, _s in C.list_backups(str(f))]
    assert got == [("shortcuts.vdf.gfnsync-undo-20261203-100000.bak", "undo"),
                   ("shortcuts.vdf.gfnsync-sync-20261202-100000-1.bak", "sync"),
                   ("shortcuts.vdf.gfnsync-cleanup-20261202-100000.bak", "cleanup"),
                   ("shortcuts.vdf.gfnsync-sync-20261201-100000.bak", "sync")]
    made = C.backup_file(str(f), kind="cleanup")
    assert ".gfnsync-cleanup-" in made


# ── Steam collection through sync / cleanup / undo ──────────
OWN_KEY = "user-collections.gfnsync-R2VGb3JjZSBOT1c"


def _cloud(fake_env, data=None):
    cs = fake_env.parent / "cloudstorage"
    cs.mkdir()
    path = cs / "cloud-storage-namespace-1.json"
    path.write_text(json.dumps(data if data is not None else [
        ["user-collections.hidden", {"key": "user-collections.hidden", "timestamp": 1, "version": "7",
                                     "value": json.dumps({"id": "hidden", "name": "Hidden",
                                                          "added": [620], "removed": []})}]]))
    (cs / "cloud-storage-namespaces.json").write_text('[[1,"7"]]')
    return path


def _members(path):
    for key, e in json.loads(path.read_text()):
        if key == OWN_KEY:
            return None if e.get("is_deleted") else sorted(json.loads(e["value"])["added"])
    return "absent"


def _gfn_appids(fake_env):
    return sorted((C.sc_get(s, "appid") & 0xFFFFFFFF)
                  for s in C.parse_binary_vdf(fake_env.read_bytes())["shortcuts"].values()
                  if C.gfn_game_cms_id(s))


def test_dry_run_shows_collection_and_writes_nothing(fake_env, capsys):
    path = _cloud(fake_env)
    before = path.read_text()
    assert S.main(["--dry-run"]) == 0
    assert 'Steam collection "GeForce NOW": created, +3 -0 game(s), 3 in total' in capsys.readouterr().out
    assert path.read_text() == before


def test_sync_cleanup_and_undo_keep_the_collection_in_step(fake_env, quiet_gui, monkeypatch):
    path = _cloud(fake_env)
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    assert S.main(["--all"]) == 0
    ids = _gfn_appids(fake_env)
    assert len(ids) == 3 and _members(path) == ids
    assert json.loads(path.read_text())[0][1]["version"] == "7"      # other entries untouched

    # an existing sync with no collection yet: only the collection is written
    assert S.main(["--all"]) == 0
    assert _members(path) == ids

    # cleanup of one game removes it from the collection too
    monkeypatch.setattr(gfn_cleanup, "is_steam_running", lambda: False)
    monkeypatch.setattr(gfn_cleanup, "gui_yesno", lambda *a: True)
    first = gfn_cleanup.find_gfn_shortcuts(C.parse_binary_vdf(fake_env.read_bytes())["shortcuts"])[0]
    monkeypatch.setattr(gfn_cleanup, "gui_checklist_cleanup", lambda items: [first[0]])
    assert gfn_cleanup.process_user_dir(str(fake_env.parent.parent)) == 1
    assert _members(path) == [i for i in ids if i != first[2] & 0xFFFFFFFF]

    # undoing the cleanup brings the game back into the collection
    monkeypatch.setattr(S, "gui_yesno", answers(**{"Undo?": True}))
    assert S.main(["--undo"]) == 0
    assert _members(path) == ids

    # undoing the sync empties our collection, so it is marked deleted
    sync_backup = [p for p, k, _s in C.list_backups(str(fake_env)) if k == "sync"][0]
    assert S.main(["--undo", sync_backup]) == 0
    assert _gfn_appids(fake_env) == [] and _members(path) is None


def test_no_collection_flag(fake_env, quiet_gui, monkeypatch):
    path = _cloud(fake_env)
    before = path.read_text()
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    assert S.main(["--all", "--no-collection"]) == 0
    assert path.read_text() == before


def test_sync_still_works_without_cloudstorage(fake_env, quiet_gui, monkeypatch, capsys):
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    assert S.main(["--all"]) == 0
    assert len(_gfn_appids(fake_env)) == 3
    assert "Steam collection not written" in capsys.readouterr().out


# ── Steam artwork in the sync ──────────
def test_refresh_art_replaces_gfn_art_with_steam_art(fake_env, quiet_gui, monkeypatch):
    import gfn_steam_art as A
    from test_steam_art import art_get, jpeg
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", YES_APPLY)
    nvidia = b"\xff\xd8\xff" + b"N" * 200
    monkeypatch.setattr(C, "_download_image", lambda url: nvidia)
    assert S.main(["--all", "--no-steam-art"]) == 0
    grid = fake_env.parent / "grid"
    before = sorted(os.listdir(grid))
    assert before and all((grid / f).read_bytes() == nvidia for f in before)

    cover = jpeg(600, 900) + b"\0" * 100
    monkeypatch.setattr(A, "http_get", art_get(55, {"library_600x900_2x.jpg": cover}))
    assert S.main(["--all"]) == 0                       # without --refresh-art nothing is replaced
    assert all((grid / f).read_bytes() == nvidia for f in os.listdir(grid))
    assert S.main(["--all", "--refresh-art"]) == 0
    covers = [f for f in os.listdir(grid) if f.endswith("p.jpg")]
    assert len(covers) == 3 and all((grid / f).read_bytes() == cover for f in covers)
    backups = [d for d in os.listdir(fake_env.parent) if d.startswith("gfnsync-art-backup-")]
    assert len(backups) == 1
    assert sorted(os.listdir(fake_env.parent / backups[0])) == sorted(covers)


def test_never_offers_to_start_steam(fake_env, quiet_gui, monkeypatch):
    asked = []
    monkeypatch.setattr(S, "is_steam_running", lambda: False)
    monkeypatch.setattr(S, "gui_yesno", lambda title, q: asked.append(title) or title == "Apply these changes?")
    assert S.main(["--all"]) == 0
    monkeypatch.setattr(gfn_cleanup, "is_steam_running", lambda: False)
    monkeypatch.setattr(gfn_cleanup, "gui_yesno", lambda title, q: asked.append(title) or True)
    monkeypatch.setattr(gfn_cleanup, "gui_checklist_cleanup", lambda items: [k for k, _ in items])
    monkeypatch.setattr(gfn_cleanup, "get_steam_user_dirs", lambda: [str(fake_env.parent.parent)])
    gfn_cleanup.main()
    assert asked and not any("Steam" in t for t in asked)
    assert not hasattr(C, "start_steam")


# ── a game owned on several stores (Hogwarts Legacy, from a device report) ──────────
EPIC_HL, STEAM_HL, XBOX_HL = "102217611", "100283511", "106612651"


def hogwarts(steam_status="PLATFORM_SYNC"):
    def v(cms, store, status, sel):
        return {"id": cms, "appStore": store, "gfn": {"library": {
            "status": status, "selected": sel, "playStatus": "PLAYABLE", "subscription": "NONE"}}}
    return {"id": "hl-uuid", "title": "Hogwarts Legacy", "images": {},
            "variants": [v(EPIC_HL, "EPIC", "MANUAL", True), v(STEAM_HL, "STEAM", steam_status, False),
                         v(XBOX_HL, "XBOX", "NOT_OWNED", False)]}


@pytest.fixture()
def multi_store(tmp_path):
    ud = str(tmp_path / "ud")
    B.write_cachestorage(ud, [("e1", "https://apps.gxn.nvidia.com/graphql?a",
                               B.json_bytes(B.graphql_response(B.recon_games() + [hogwarts()])), 1000)])
    return ud


def test_other_owned_store_versions_are_offered(multi_store):
    assert EPIC_HL in C.extract_games(multi_store) and STEAM_HL not in C.extract_games(multi_store)
    games = C.extract_games(multi_store, all_versions=True)
    assert games[EPIC_HL]["primary"] and not games[STEAM_HL]["primary"]
    assert games[STEAM_HL]["store"] == "Steam" and XBOX_HL not in games
    assert games[STEAM_HL]["stores"] == [(EPIC_HL, "Epic Games"), (STEAM_HL, "Steam")]
    labels = dict(S.group_games_by_store(games)["Steam"])
    assert labels[STEAM_HL] == "Hogwarts Legacy  (also owned on Epic Games)"
    labels = dict(S.group_games_by_store(games, synced={EPIC_HL})["Steam"])
    assert labels[STEAM_HL].endswith("ticking switches the shortcut to Steam)")


def test_newest_reply_decides_other_versions(tmp_path):
    ud = str(tmp_path / "ud")
    B.write_cachestorage(ud, [
        ("e1", "https://x/graphql?a", B.json_bytes(B.graphql_response([hogwarts()])), 1000),
        ("e2", "https://x/graphql?b", B.json_bytes(B.graphql_response([hogwarts("NOT_OWNED")])), 2000)])
    assert sorted(C.extract_games(ud, all_versions=True)) == [EPIC_HL]


def test_switching_store_updates_the_same_shortcut(multi_store):
    games = C.extract_games(multi_store, all_versions=True)
    first, _c, _cr, ids1 = S.plan_sync({"shortcuts": {}}, [EPIC_HL], games, APP_ID)
    second, changes, created, ids2 = S.plan_sync(first, [STEAM_HL], games, APP_ID)
    assert len(second["shortcuts"]) == 1 and created[0][1] == "0"
    assert changes[0][0] == "UPDATE" and any(f"--direct-start {STEAM_HL}" in d for d in changes[0][3])
    assert second["shortcuts"]["0"]["LaunchOptions"] == f"run {APP_ID} --direct-start {STEAM_HL}"
    assert ids2[STEAM_HL] == ids1[EPIC_HL]                     # same appid: art and collection stay
    # ticking both versions in one plan still gives one shortcut
    both, _c, _cr, _i = S.plan_sync({"shortcuts": {}}, [EPIC_HL, STEAM_HL], games, APP_ID)
    assert len(both["shortcuts"]) == 1


def test_all_keeps_the_version_already_synced(multi_store):
    games = C.extract_games(multi_store, all_versions=True)
    assert EPIC_HL in S.default_versions(games) and STEAM_HL not in S.default_versions(games)
    picked = S.default_versions(games, synced={STEAM_HL})
    assert STEAM_HL in picked and EPIC_HL not in picked
    assert len(picked) == len(B.recon_games()) + 1


def test_one_version_per_game(multi_store):
    games = C.extract_games(multi_store, all_versions=True)
    assert S.one_version_per_game([STEAM_HL], games) == ([STEAM_HL], [])
    kept, notes = S.one_version_per_game([STEAM_HL, "100358911", EPIC_HL], games)
    assert kept == [EPIC_HL, "100358911"]
    assert notes == ["Hogwarts Legacy: several store versions ticked; using Epic Games"]
