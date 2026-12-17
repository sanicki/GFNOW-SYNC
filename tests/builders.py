"""Builders for synthetic on-disk fixtures (dev-only test helpers)."""
import gzip
import json
import os
import struct

SC_INITIAL = 0xFCFB6D1BA7725C30
SC_FINAL = 0xF4FA6F45970D41D8
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def simple_cache_entry(key, body, meta=b"", key_sha256=False):
    """A Chromium Simple Cache *_0 file: header | key | body | EOF | meta | [sha] | EOF."""
    key_b = key.encode()

    def eof(size, flags=0):
        return struct.pack("<QIIII", SC_FINAL, flags, 0, size, 0)

    sha = b"\x11" * 32 if key_sha256 else b""
    return (struct.pack("<QIIII", SC_INITIAL, 9, len(key_b), 0, 0) + key_b + body
            + eof(0) + meta + sha + eof(len(meta), 2 if key_sha256 else 0))


def recon_games():
    with open(os.path.join(FIXTURES, "gfn_recon_samples.json"), encoding="utf-8") as f:
        return json.load(f)["games"]


def graphql_response(games):
    # Stand-in wrapper; the real wrapper shape was not captured by the recon.
    return {"data": {"panels": [{"sections": [{"items": [
        {"__typename": "GameItem", "app": g} for g in games]}]}]}}


def write_cachestorage(userdata, entries):
    """entries: [(name, key, body_bytes, mtime)] -> files under CacheStorage."""
    d = os.path.join(userdata, "Service Worker", "CacheStorage", "origin", "cache")
    os.makedirs(d, exist_ok=True)
    for name, key, body, mtime in entries:
        path = os.path.join(d, name + "_0")
        with open(path, "wb") as f:
            f.write(simple_cache_entry(key, body, b"content-encoding\x00br"))
        os.utime(path, (mtime, mtime))
    return d


def json_bytes(doc, gz=False):
    raw = json.dumps(doc).encode()
    return gzip.compress(raw) if gz else raw
