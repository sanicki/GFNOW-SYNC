"""Dev-only tests for install.sh: installs in place, menu entry points at the clone."""
import os
import shlex
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

pytestmark = pytest.mark.skipif(shutil.which("kdialog", path="/usr/bin:/bin") is not None,
                                reason="kdialog present: the installer would open dialogs")


def clone(dest):
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns(".git", "tests", "__pycache__",
                                                               ".pytest_cache", "*.txt"))
    return dest


def install(home, repo, answers):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    return subprocess.run(["bash", os.path.join(repo, "install.sh")], input=answers, text=True,
                          capture_output=True, env=env, cwd=str(home))


def exec_argv(home):
    entry = (home / ".local/share/applications/gfn-sync.desktop").read_text()
    line = next(l for l in entry.splitlines() if l.startswith("Exec="))
    return shlex.split(line[len("Exec="):])


def old_copy(home):
    d = home / "gfn-sync"
    (d / "vdf").mkdir(parents=True)
    for f in ("gfn_sync_library.py", "gfn-sync.sh", "gfn_common.py"):
        (d / f).write_text("# old copy\n")
    return d


def test_installs_in_place_and_removes_old_copy(tmp_path):
    repo = clone(str(tmp_path / "GFNOW-SYNC"))
    old = old_copy(tmp_path)
    r = install(tmp_path, repo, "y\ny\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert exec_argv(tmp_path) == ["bash", f"{repo}/gfn-sync.sh"]
    assert not old.exists()
    assert "Removed the old copy" in r.stdout
    assert os.access(os.path.join(repo, "gfn_sync_library.py"), os.X_OK)
    assert sorted(os.listdir(tmp_path)) == [".local", "GFNOW-SYNC"]     # nothing copied anywhere


def test_keeps_old_copy_when_asked_and_never_touches_a_clone(tmp_path):
    repo = clone(str(tmp_path / "GFNOW-SYNC"))
    old = old_copy(tmp_path)
    r = install(tmp_path, repo, "y\nn\n")
    assert r.returncode == 0 and old.exists() and "Kept the old copy" in r.stdout
    (old / ".git").mkdir()
    r = install(tmp_path, repo, "y\n")
    assert r.returncode == 0 and old.exists() and "another git clone" in r.stdout


def test_reinstall_from_gfn_sync_folder_itself(tmp_path):
    repo = clone(str(tmp_path / "gfn-sync"))
    r = install(tmp_path, repo, "y\n")
    assert r.returncode == 0 and os.path.isdir(repo) and "old copy" not in r.stdout
    assert exec_argv(tmp_path) == ["bash", f"{repo}/gfn-sync.sh"]


def test_path_with_space_and_ampersand(tmp_path):
    repo = clone(str(tmp_path / "My Games & Stuff" / "GFNOW-SYNC"))
    r = install(tmp_path, repo, "y\n")
    assert r.returncode == 0, r.stderr
    assert exec_argv(tmp_path) == ["bash", f"{repo}/gfn-sync.sh"]


def test_refuses_paths_the_menu_cant_hold(tmp_path):
    repo = clone(str(tmp_path / "price$1" / "GFNOW-SYNC"))
    r = install(tmp_path, repo, "y\n")
    assert r.returncode == 1 and "can't handle" in r.stdout
    assert not (tmp_path / ".local").exists()


def test_declining_changes_nothing(tmp_path):
    repo = clone(str(tmp_path / "GFNOW-SYNC"))
    old = old_copy(tmp_path)
    r = install(tmp_path, repo, "n\n")
    assert r.returncode == 0 and old.exists() and not (tmp_path / ".local").exists()
