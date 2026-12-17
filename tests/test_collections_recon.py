"""Dev-only tests for tools/steam_collections_recon.py.

The cloudstorage layout below is an ASSUMPTION (what Steam is believed to
write); the recon exists to confirm or correct it on a real device.
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gfn_common as C  # noqa: E402
import steam_collections_recon as R  # noqa: E402

APP = "io.github.hmlendea.geforcenow-electron"
GFN_APPID = -1234567890            # signed, as stored in shortcuts.vdf
GFN_UNSIGNED = GFN_APPID & 0xFFFFFFFF
SECRET = "do-not-print-this-value"


def gfn_shortcut(name, appid, cms):
    return {"appname": name, "appid": appid, "exe": '"/usr/bin/flatpak"',
            "LaunchOptions": f"run {APP} --direct-start {cms}", "tags": {"0": "GeForce NOW"}}


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(R, "is_steam_running", lambda: False)
    cfg = tmp_path / ".local/share/Steam/userdata/42/config"
    (cfg / "cloudstorage").mkdir(parents=True)
    (cfg / "shortcuts.vdf").write_bytes(C.write_binary_vdf({"shortcuts": {
        "0": gfn_shortcut("Baldur's Gate 3", GFN_APPID, "100358911"),
        "1": {"appname": "Other", "appid": 5, "exe": "/bin/x", "LaunchOptions": ""},
    }}))
    probe = {"id": "uc-AbCdEf", "name": "GFN Probe", "added": [GFN_UNSIGNED, 620], "removed": []}
    entries = [
        ["user-collections.uc-AbCdEf", {"key": "user-collections.uc-AbCdEf", "timestamp": 1765000000,
                                        "value": json.dumps(probe), "version": "12"}],
        ["showcases.xyz", {"key": "showcases.xyz", "timestamp": 1, "value": SECRET, "version": "3"}],
    ]
    (cfg / "cloudstorage/cloud-storage-namespace-1.json").write_text(json.dumps(entries))
    (cfg / "cloudstorage/cloud-storage-namespaces.json").write_text(json.dumps([[1, "12"]]))
    (cfg / "localconfig.vdf").write_text('"UserLocalConfigStore"\n{\n\t"secret"\t"' + SECRET + '"\n}\n')
    return cfg


def test_report_summarizes_probe_collection(profile):
    rep = R.build_report()
    assert "1 GFN shortcut(s), 1 other shortcut(s)" in rep
    assert f"unsigned {GFN_UNSIGNED}" in rep
    assert "name: 'GFN Probe'" in rep
    assert f"{GFN_UNSIGNED} = unsigned appid of \"Baldur's Gate 3\"" in rep
    assert "added numbers >= 2^31 (non-Steam style): 1" in rep
    assert "'GFN Probe' collection found: True" in rep
    assert 'small list, verbatim: [[1, "12"]]' in rep
    assert "no user-collections key" in rep


def test_report_never_prints_other_values(profile):
    rep = R.build_report()
    assert SECRET not in rep
    assert "value: str, 23 chars (not shown)" in rep


def test_redaction_in_collection_names():
    lines = R.describe_collection(json.dumps(
        {"id": "uc-1", "name": "me@example.com " + "A" * 45, "added": []}), {})
    text = "\n".join(lines)
    assert "example.com" not in text and "A" * 45 not in text


def test_appid_forms():
    f = R.appid_forms(-1)
    assert f == {"unsigned": 0xFFFFFFFF, "signed": -1, "gameid64": (0xFFFFFFFF << 32) | 0x02000000}


def test_main_writes_report(profile, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert R.main([]) == 0
    assert "GFN Probe" in (tmp_path / R.REPORT_NAME).read_text()


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def leveldb_log(puts):
    """A one-block LevelDB log with one write batch of Put records."""
    batch = bytearray(b"\0" * 8) + len(puts).to_bytes(4, "little")
    for k, v in puts:
        batch += b"\x01" + _varint(len(k)) + k + _varint(len(v)) + v
    return b"\0\0\0\0" + len(batch).to_bytes(2, "little") + b"\x01" + bytes(batch)


def ls_key(name):
    return b"_https://steamloopback.host\x00\x01" + name.encode()


@pytest.fixture()
def htmlcache(profile, tmp_path):
    hc = tmp_path / ".local/share/Steam/config/htmlcache"
    ls = hc / "Local Storage/leveldb"
    ls.mkdir(parents=True)
    col = {"id": "uc-X", "name": "GFN Probe", "added": [GFN_UNSIGNED, 503560], "removed": []}
    ns = [["user-collections.uc-X", {"key": "user-collections.uc-X", "timestamp": 2,
                                     "value": json.dumps(col), "version": "9"}]]
    (ls / "000003.log").write_bytes(leveldb_log([
        (ls_key("U42-cloud-storage-namespace-1"), b"\x01" + json.dumps(ns).encode("latin-1")),
        (ls_key("U42-other"), b"\x01" + SECRET.encode()),
    ]))
    # a denied store with a matching key must never be read
    ck = hc / "Cookies"
    ck.mkdir()
    (ck / "000001.log").write_bytes(leveldb_log([(ls_key("user-collections.leak"), b"\x01" + SECRET.encode())]))
    nested = ck / "Local Storage/leveldb"
    nested.mkdir(parents=True)
    (nested / "000001.log").write_bytes(leveldb_log([(ls_key("user-collections.leak"), b"\x01x")]))
    return ls


def test_htmlcache_collection_keys_are_summarized(htmlcache):
    rep = R.build_report()
    part = rep.split("== 4.")[1]
    assert "U42-cloud-storage-namespace-1" in part
    assert f"{GFN_UNSIGNED} = unsigned appid of \"Baldur's Gate 3\"" in part
    assert "2 record(s) read in total" in part
    assert SECRET not in rep and "leak" not in rep


def test_localconfig_escaped_json_is_decoded(profile):
    value = json.dumps({"uc-Y": {"id": "uc-Y", "name": "Old", "added": [GFN_UNSIGNED], "removed": []}})
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    (profile / "localconfig.vdf").write_text(
        '"UserLocalConfigStore"\n{\n\t"WebStorage"\n\t{\n\t\t"user-collections"\t\t"' + escaped + '"\n\t}\n}\n')
    rep = R.build_report()
    assert "at UserLocalConfigStore/WebStorage/user-collections" in rep
    assert "JSON object with 1 key(s)" in rep
    assert "name: 'Old'" in rep
