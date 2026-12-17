"""Dev-only tests for tools/gfn_recon.py against synthetic on-disk fixtures.

The fixtures are built from the documented formats (Chromium Simple Cache,
LevelDB table/log, V8 ValueSerializer); they are not copies of real user data.
"""
import gzip
import json
import os
import struct
import subprocess
import sys
import zlib

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gfn_recon as R  # noqa: E402

APP_ID = "io.github.hmlendea.geforcenow-electron"
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlLWJ5dGVz"


# ── format builders ─────────────────────────────
def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def simple_cache_entry(key, body, headers):
    key_b = key.encode()
    eof = lambda size: struct.pack("<QIIII", R.SC_FINAL, 0, 0, size, 0)
    return (struct.pack("<QIIII", R.SC_INITIAL, 9, len(key_b), 0, 0) + key_b + body
            + eof(0) + headers + eof(len(headers)))


def snappy_literal_with_copy(data):
    """Snappy stream: first half as a literal, then copies of 4..11 bytes."""
    out = bytearray(varint(len(data)))
    half = max(len(data) // 2, 1)
    lit = data[:half]
    n = len(lit) - 1
    if n < 60:
        out.append(n << 2)
    else:
        out.append(61 << 2)
        out += n.to_bytes(2, "little")
    out += lit
    pos = half
    while pos < len(data):
        # emit literal of 1 byte to keep it simple and correct
        out.append(0)
        out.append(data[pos])
        pos += 1
    return bytes(out)


def ldb_block(entries):
    out = bytearray()
    for k, v in entries:
        out += varint(0) + varint(len(k)) + varint(len(v)) + k + v
    out += struct.pack("<I", 0) + struct.pack("<I", 1)
    return bytes(out)


def ldb_table(entries, compress=True):
    data = bytearray()
    raw = ldb_block([(k + b"\x01" * 8, v) for k, v in entries])
    blk = snappy_literal_with_copy(raw) if compress else raw
    off = len(data)
    data += blk + bytes([1 if compress else 0]) + b"\0\0\0\0"
    handle = varint(off) + varint(len(blk))
    idx = ldb_block([(b"zzzz" + b"\x01" * 8, handle)])
    ioff = len(data)
    data += idx + b"\0" + b"\0\0\0\0"
    footer = varint(0) + varint(0) + varint(ioff) + varint(len(idx))
    footer += b"\0" * (40 - len(footer))
    data += footer + struct.pack("<Q", R.LDB_MAGIC)
    return bytes(data)


def ldb_log(entries):
    batch = struct.pack("<QI", 1, len(entries))
    for k, v in entries:
        batch += b"\x01" + varint(len(k)) + k + varint(len(v)) + v
    return struct.pack("<IHB", 0, len(batch), 1) + batch


def v8_string(s):
    b = s.encode("latin-1")
    return b'"' + varint(len(b)) + b


def v8_obj(d):
    out = b"o"
    for k, v in d.items():
        out += v8_string(k)
        if isinstance(v, bool):
            out += b"T" if v else b"F"
        elif isinstance(v, str):
            out += v8_string(v)
        elif isinstance(v, list):
            out += b"A" + varint(len(v)) + b"".join(v8_obj(x) for x in v) + b"$" + varint(0) + varint(len(v))
        elif isinstance(v, dict):
            out += v8_obj(v)
    return out + b"{" + varint(len(d))


def game(gid, title, variants):
    return {"__typename": "GameItem", "id": gid, "title": title,
            "images": {"TV_BANNER": f"https://img.nvidiagrid.net/apps/{gid}/TV_BANNER.jpg"},
            "variants": variants}


def variant(cms, store, selected):
    return {"id": cms, "appStore": store, "shortName": f"s{cms}",
            "gfn": {"library": {"selected": selected, "status": "MANUAL"}}}


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    ud = tmp_path / ".var/app" / APP_ID / "config" / "GeForce NOW"
    cs = ud / "Service Worker/CacheStorage/origin/cacheid"
    cs.mkdir(parents=True)
    panel = {"data": {"panels": [{"sections": [{"items": [
        {"__typename": "GameItem", "app": game("11111111-2222-3333-4444-555555555555", "Owned Game", [
            variant("100001", "STEAM", True), variant("100002", "EPIC", False)])},
        {"__typename": "GameItem", "app": game("66666666-2222-3333-4444-555555555555", "Not Owned", [
            variant("100003", "STEAM", False)])},
    ]}]}]}, "userId": "secret-user-123", "email": "someone@example.com", "auth": FAKE_JWT}
    body = json.dumps(panel).encode()
    (cs / "aaaa_0").write_bytes(simple_cache_entry(
        "https://games.geforce.com/graphql?requestType=panels&huId=abcdef", body,
        b"\0content-type\0application/json\0"))
    http = ud / "Cache/Cache_Data"
    http.mkdir(parents=True)
    gz = gzip.compress(json.dumps({"variants": [variant("200001", "UBISOFT", True)],
                                   "title": "Gz Game", "id": "g-gz"}).encode())
    (http / "bbbb_0").write_bytes(simple_cache_entry(
        "1/0/_dk_https://geforcenow.com https://geforcenow.com https://games.geforce.com/graphql?x=1",
        gz, b"HTTP/1.1 200\0content-encoding: gzip\0content-type: application/json\0"))
    ls = ud / "Local Storage/leveldb"
    ls.mkdir(parents=True)
    ls_val = b"\x00" + json.dumps({"lastCmsId": "cmsId=300001", "token": FAKE_JWT}).encode("utf-16-le")
    (ls / "000003.log").write_bytes(ldb_log([(b"_https://play.geforcenow.com\x00\x01gfn-state", ls_val)]))
    (ls / "000005.ldb").write_bytes(ldb_table([(b"_https://play.geforcenow.com\x00\x01tbl",
                                                b"\x01" + b'{"note":"cmsId=400001 padding padding"}')]))
    idb = ud / "IndexedDB/https_play.geforcenow.com_0.indexeddb.leveldb"
    idb.mkdir(parents=True)
    v8 = b"\xff\x11\xff\x0f" + v8_obj(game("77777777-2222-3333-4444-555555555555", "Idb Game",
                                           [variant("500001", "XBOX", True)]))
    (idb / "000003.log").write_bytes(ldb_log([(b"\x00\x01\x01\x01key", v8)]))
    # A credential store containing a marker: must never be opened.
    (ud / "Cookies").write_bytes(b'cmsId variants "selected" COOKIE_SECRET')
    (ud / "Network").mkdir()
    (ud / "Network/Cookies").write_bytes(b"variants COOKIE_SECRET")
    (ud / "config.json").write_text('{"crashCount":0}')
    steam = tmp_path / ".local/share/Steam/userdata/123/config"
    steam.mkdir(parents=True)
    vdf = (b"\x00shortcuts\x00\x000\x00\x02appid\x00" + struct.pack("<i", -5) +
           b"\x01AppName\x00Owned Game\x00\x01Exe\x00\"/usr/bin/flatpak\"\x00"
           b"\x01LaunchOptions\x00run x --direct-start 100001\x00"
           b"\x00tags\x00\x010\x00GeForce NOW\x00\x08\x08\x08\x08")
    (steam / "shortcuts.vdf").write_bytes(vdf)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(R, "HOME", str(tmp_path))
    return tmp_path


def run_recon(tmp_path):
    out = tmp_path / "report.txt"
    env = dict(os.environ, HOME=str(tmp_path))
    subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tools", "gfn_recon.py"),
                    "--out", str(out)], check=True, env=env, cwd=str(tmp_path),
                   capture_output=True)
    return out.read_text()


# ── unit tests ──────────────────────────────────
def test_snappy_roundtrip_with_overlapping_copy():
    # literal "ab" then copy len 6 offset 2 -> "abababab"
    stream = varint(8) + bytes([1 << 2]) + b"ab" + bytes([((6 - 4) << 2) | 1, 2])
    assert R.snappy_decompress(stream) == b"abababab"


def test_simple_cache_layout():
    e = simple_cache_entry("https://x/y?z=1", b"BODY", b"HDRS")
    sc = R.parse_simple_cache(e)
    assert sc["key"] == "https://x/y?z=1" and sc["body"] == b"BODY" and sc["meta"] == b"HDRS"


def test_redaction():
    s = R.redact(f'{FAKE_JWT} a@b.co https://h/p?huId=XYZ&cmsId=123 "userId":"u1" '
                 + "Q" * 50 + " https://cdn/" + "A" * 50 + ".jpg")
    assert FAKE_JWT not in s and "a@b.co" not in s and "XYZ" not in s and "u1" not in s
    assert "cmsId=123" in s and "Q" * 50 not in s and "A" * 50 in s


def test_report(fake_home):
    rep = run_recon(fake_home)
    assert len(rep.encode()) <= R.REPORT_CAP
    # owned detection: exactly the selected=true variants, from all stores
    for cms in ("100001", "200001", "500001"):
        assert f"  {cms} |" in rep
    for cms in ("100002", "100003"):
        assert f"  {cms} |" not in rep
    assert "gfn.library.selected" in rep
    assert "Local Storage" in rep and "gfn-state" in rep
    assert "enc=gzip" in rep
    # redaction and credential stores
    for secret in (FAKE_JWT, "someone@example.com", "secret-user-123", "COOKIE_SECRET", "abcdef",
                   str(fake_home)):
        assert secret not in rep, secret
    assert "Cookies  bytes=" in rep and "(not opened)" in rep
    assert "1 GFN-related" in rep and "'direct-start': 1" in rep


def test_excerpt_redacts_telemetry_ids():
    # Shape of the IndexedDB telemetry value that leaked ids in the first real report.
    blob = (b'\x0a\xac\x06o"\x08clientId"\x1193289439828086895"\x08serverId"\x09NP-PHX-02'
            b'"\x09sessionId"$6271c758-406a-4e32-8278-873f722e1b2b"\x05cmsId"\x00'
            b'"\x09requestId"$e8b9962b-3c61-40f5-8aa6-a8b023584ff9')
    out = "\n".join(R.strings_excerpt(blob))
    for leaked in ("93289439828086895", "NP-PHX-02", "6271c758", "e8b9962b"):
        assert leaked not in out
    assert "cmsId" in out


def test_cachestorage_bodies_are_read_as_decoded():
    body, note = R.decode_body(b'{"variants":[]}', 'br"', already_decoded=True)
    assert body == b'{"variants":[]}' and note.startswith("stored decoded")
    body, note = R.decode_body(gzip.compress(b"x"), "gzip", already_decoded=True)
    assert body == b"x"
