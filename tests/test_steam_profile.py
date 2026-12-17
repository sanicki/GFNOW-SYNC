"""Dev-only tests for finding the active Steam profile."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import gfn_common as C  # noqa: E402

OFF = C.STEAM3_OFFSET


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def make_profile(home, steam3, root=".local/share/Steam", mtime=None):
    cfg = home / root / "userdata" / str(steam3) / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "shortcuts.vdf").write_bytes(b"\x00shortcuts\x00\x08\x08")
    if mtime:
        os.utime(cfg / "shortcuts.vdf", (mtime, mtime))
    return str(cfg.parent)


def loginusers(home, accounts, root=".local/share/Steam", indent="\t"):
    body = "".join(
        f'{indent}"{OFF + s3}"\n{indent}{{\n'
        + "".join(f'{indent * 2}"{k}"{indent * 2}"{v}"\n' for k, v in kv.items())
        + f"{indent}}}\n" for s3, kv in accounts)
    path = home / root / "config"
    path.mkdir(parents=True, exist_ok=True)
    (path / "loginusers.vdf").write_text(f'"users"\n{{\n{body}}}\n')


def test_most_recent_in_loginusers(home):
    make_profile(home, 111)
    d = make_profile(home, 222)
    loginusers(home, [(111, {"MostRecent": "0", "Timestamp": "9"}),
                      (222, {"MostRecent": "1", "Timestamp": "1"})])
    assert C.find_active_steam_user()[:2] == (d, "222")


def test_lowercase_keys_and_no_most_recent_uses_newest_timestamp(home):
    make_profile(home, 111)
    d = make_profile(home, 222)
    loginusers(home, [(111, {"mostrecent": "0", "timestamp": "100"}),
                      (222, {"mostrecent": "0", "timestamp": "200"})], indent="    ")
    assert C.find_active_steam_user()[:2] == (d, "222")


def test_no_loginusers_single_profile(home):
    d = make_profile(home, 333)
    make_profile(home, 0)  # anonymous profile folder is ignored
    user_dir, steam3, notes = C.find_active_steam_user()
    assert (user_dir, steam3) == (d, "333")
    assert notes[-1] == "chose 333: the only profile folder"


def test_no_loginusers_picks_most_recently_used(home):
    make_profile(home, 111, mtime=1000)
    d = make_profile(home, 222, mtime=5000)
    assert C.find_active_steam_user()[:2] == (d, "222")


def test_loginusers_pointing_at_missing_folder_falls_back(home):
    d = make_profile(home, 444)
    loginusers(home, [(999, {"MostRecent": "1"})])
    assert C.find_active_steam_user()[:2] == (d, "444")


def test_flatpak_steam_root(home):
    d = make_profile(home, 555, root=".var/app/com.valvesoftware.Steam/.local/share/Steam")
    assert C.find_active_steam_user()[:2] == (d, "555")


def test_symlinked_roots_are_not_double_counted(home):
    d = make_profile(home, 666)
    (home / ".steam").mkdir()
    os.symlink(home / ".local/share/Steam", home / ".steam/steam")
    assert len(C.get_steam_user_dirs()) == 1
    assert C.find_active_steam_user()[:2] == (d, "666")


def test_override_accepts_steam3_or_steam64(home):
    make_profile(home, 111)
    d = make_profile(home, 222)
    assert C.find_active_steam_user("222")[:2] == (d, "222")
    assert C.find_active_steam_user(str(OFF + 222))[:2] == (d, "222")
    assert C.find_active_steam_user("999")[:2] == (None, None)


def test_nothing_found_explains_why(home):
    user_dir, steam3, notes = C.find_active_steam_user()
    assert (user_dir, steam3) == (None, None)
    assert notes[0] == "Steam roots with userdata/: none"
