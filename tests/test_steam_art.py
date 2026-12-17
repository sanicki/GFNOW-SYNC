"""Dev-only tests for gfn_steam_art.py and tools/steam_art_recon.py.

Titles are real (device recon); search results and asset lists are made up in
the shape the module expects, which the device recon is there to confirm.
"""
import json
import os
import struct
import sys
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gfn_steam_art as A  # noqa: E402
import steam_art_recon as R  # noqa: E402


def app(i, name, type_="app"):
    return {"type": type_, "name": name, "id": i}


def test_normalize():
    assert A.normalize_title("Diablo® IV") == "diablo iv"
    assert A.normalize_title("Tom Clancy’s The Division® 2") == "tom clancys the division 2"
    assert A.normalize_title("Baldur's Gate 3") == "baldurs gate 3"
    assert A.normalize_title("Pokémon™: Café & Co.") == "pokemon cafe and co"
    assert A.search_term("Diablo® IV ") == "Diablo IV"


def test_exact_match_wins_even_if_not_first():
    items = [app(1, "Diablo IV - Vessel of Hatred"), app(2344520, "Diablo® IV")]
    assert A.choose_app("Diablo® IV", items) == (2344520, "exact")


def test_special_edition_is_not_confused_with_the_base_game():
    items = [app(72850, "The Elder Scrolls V: Skyrim"),
             app(489830, "The Elder Scrolls V: Skyrim Special Edition")]
    assert A.choose_app("The Elder Scrolls V: Skyrim Special Edition", items) == (489830, "exact")
    assert A.choose_app("The Elder Scrolls V: Skyrim", items) == (72850, "exact")


def test_loose_match_only_when_unique():
    assert A.choose_app("Tom Clancy's The Division 2", [app(5, "Tom Clancy's Division 2 PC Edition")]) \
        == (5, "loose")
    two = [app(5, "Game Standard Edition"), app(6, "Game Steam Edition")]
    assert A.choose_app("Game", two) == (None, "ambiguous (2 loose matches)")


def test_no_match_cases():
    assert A.choose_app("X", []) == (None, "no search results")
    assert A.choose_app("X", [app(1, "X Soundtrack", "dlc"), {"name": "X"}]) == (None, "no search results")
    assert A.choose_app("Halo", [app(1, "Halo Wars")]) == (None, "no matching name")
    assert A.choose_app("Deluxe Game", [app(1, "Game")]) == (None, "no matching name")


def test_overrides(tmp_path):
    p = tmp_path / "o.json"
    p.write_text(json.dumps({"102348311": 2344520, "1": 0, "bad": 3, "2": -1, "3": "x"}))
    assert A.load_overrides(str(p)) == {"102348311": 2344520, "1": 0}
    assert A.load_overrides(str(tmp_path / "none.json")) == {}


def test_asset_urls_new_format_then_legacy():
    assets = {"asset_url_format": "steam/apps/489830/abc123/${FILENAME}?t=1",
              "library_capsule": "library_600x900.jpg", "library_capsule_2x": "library_600x900_2x.jpg",
              "header": "header.jpg", "library_hero": "library_hero.jpg"}
    urls = dict(A.asset_urls(489830, assets))
    base = A.ASSET_BASE_URL
    assert urls["p"] == [base + "steam/apps/489830/abc123/library_600x900_2x.jpg?t=1",
                         base + "steam/apps/489830/abc123/library_600x900.jpg?t=1",
                         base + "steam/apps/489830/library_600x900.jpg"]
    assert urls["_logo"] == [base + "steam/apps/489830/logo.png"]
    assert dict(A.asset_urls(7, None))[""] == [base + "steam/apps/7/header.jpg"]


def png(w, h):
    return b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", w, h) + b"\0" * 8


def jpeg(w, h):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
    sof = b"\xff\xc0" + struct.pack(">HBHH", 11, 8, h, w) + b"\0" * 4
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9" + b"\0" * 10


def test_image_size():
    assert A.image_size(png(600, 900)) == (600, 900)
    assert A.image_size(jpeg(460, 215)) == (460, 215)
    assert A.image_size(b"nope") is None


def fake_get(routes):
    calls = []

    def get(url, **kw):
        calls.append(url)
        for prefix, resp in routes:
            if url.startswith(prefix):
                return resp(url) if callable(resp) else resp
        return 404, b""
    get.calls = calls
    return get


def test_clients_parse_and_survive_errors():
    get = fake_get([(A.STORE_SEARCH_URL, (200, json.dumps({"total": 1, "items": [app(9, "G")]}).encode()))])
    assert A.store_search("G®", get=get) == ([app(9, "G")], 200)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(get.calls[0]).query)
    assert q["term"] == ["G"]
    assert A.store_search("G", get=fake_get([]))[0] is None
    assert A.store_search("G", get=fake_get([(A.STORE_SEARCH_URL, (200, b"<html>"))])) == (None, "bad json")

    body = {"response": {"store_items": [{"appid": 9, "name": "G", "assets": {"header": "h.jpg"}},
                                         {"id": "junk"}]}}
    get = fake_get([(A.GET_ITEMS_URL, (200, json.dumps(body).encode()))])
    assert A.get_assets([9], get=get) == ({9: {"name": "G", "assets": {"header": "h.jpg"}}}, 200)
    req = json.loads(urllib.parse.parse_qs(urllib.parse.urlparse(get.calls[0]).query)["input_json"][0])
    assert req["ids"] == [{"appid": 9}] and req["data_request"] == {"include_assets": True}
    assert A.get_assets([9], get=fake_get([])) == ({}, 404)


def test_recon_report(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    games = {"102348311": {"title": "Diablo® IV", "store": "Battle.net"},
             "100247311": {"title": "Tom Clancy’s The Division® 2", "store": "Ubisoft"},
             "1": {"title": "Pinned", "store": "Steam"},
             "2": {"title": "Unknown Thing", "store": "Epic"}}
    monkeypatch.setattr(R.gfn_config, "detect_backend", lambda: ("app.id", str(tmp_path)))
    monkeypatch.setattr(R, "extract_games", lambda ud: games)
    cfg = tmp_path / ".config/gfn-sync"
    cfg.mkdir(parents=True)
    (cfg / "steam_appids.json").write_text('{"1": 42}')
    lc = tmp_path / ".local/share/Steam/appcache/librarycache/2344520"
    lc.mkdir(parents=True)
    (lc / "library_600x900.jpg").write_bytes(jpeg(600, 900))
    (tmp_path / ".local/share/Steam/userdata/5/config").mkdir(parents=True)

    def search(url):
        term = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["term"][0]
        items = {"Diablo IV": [app(2344520, "Diablo® IV")],
                 "Tom Clancy’s The Division 2": [app(2221490, "Tom Clancy's The Division® 2")]}.get(term, [])
        return 200, json.dumps({"total": len(items), "items": items}).encode()

    assets = {"response": {"store_items": [
        {"appid": 2344520, "name": "Diablo® IV",
         "assets": {"asset_url_format": "steam/apps/2344520/h/${FILENAME}", "library_capsule": "lc.jpg"}}]}}
    get = fake_get([(A.STORE_SEARCH_URL, search),
                    (A.GET_ITEMS_URL, (200, json.dumps(assets).encode())),
                    (A.ASSET_BASE_URL + "steam/apps/2344520/h/lc.jpg", (200, jpeg(600, 900)))])
    rep = R.build_report([], get=get, sleep=lambda s: None)
    assert "-> 2344520 (exact)" in rep
    assert "-> 2221490 (exact)" in rep
    assert "-> 42 (override)" in rep
    assert "-> no match (no search results)" in rep
    assert "matched 3/4" in rep
    assert "slot p: 200" in rep and "600x900" in rep
    assert "app 2344520: 2344520/library_600x900.jpg" in rep
    assert not any("Pinned" in c for c in get.calls)     # overridden games are not searched


# ── base-title retry, resolution order, writer ──────────────
def search_router(results):
    """Store search answering by exact term; everything else 404."""
    def get(url, **kw):
        if url.startswith(A.STORE_SEARCH_URL):
            term = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["term"][0]
            items = results.get(term, [])
            return 200, json.dumps({"total": len(items), "items": items}).encode()
        return 404, b""
    return get


def test_base_title_retry_cases_from_the_device_report():
    get = search_router({
        "Dragon Age: Inquisition": [app(1222690, "Dragon Age™ Inquisition")],
        "Pathfinder: Kingmaker": [app(640820, "Pathfinder: Kingmaker - Enhanced Plus Edition"),
                                  app(1, "Pathfinder: Kingmaker - Arcane Unleashed")],
        "The Witcher 3: Wild Hunt": [app(292030, "The Witcher® 3: Wild Hunt"),
                                     app(499450, "The Witcher 3: Wild Hunt - Hearts of Stone")],
        "Life is Strange Remastered": [app(1265920, "Life is Strange Remastered"), app(319630, "Life is Strange")],
    })
    assert A.find_app("Dragon Age™: Inquisition - Game of the Year Edition", get=get)[:2] == (1222690, "base title")
    assert A.find_app("Pathfinder: Kingmaker® - Enhanced Plus Edition", get=get)[:2] == (640820, "base title")
    assert A.find_app("The Witcher® 3: Wild Hunt — Remastered", get=get)[:2] == (292030, "base title")
    assert A.find_app("Diablo II: Resurrected – Infernal Edition", get=get)[:2] == (None, "no search results")
    assert A.find_app("Life is Strange Remastered", get=get)[:2] == (1265920, "exact")
    # the retry never accepts a loose match: a DLC can't stand in for the game
    get = search_router({"Game": [app(9, "Game Steam Edition")]})
    assert A.find_app("Game - Gold Edition", get=get)[:2] == (None, "no matching name")


def test_resolution_order(tmp_path):
    get = search_router({"Found": [app(7, "Found")]})
    entries = [("Found", "1"), ("Pinned", "2"), ("Skipped", "3"), ("Disco Elysium", "100480411"), ("Nope", "4")]
    logs = []
    out = A.resolve_steam_apps(entries, get=get, overrides={"2": 42, "3": 0}, log=logs.append)
    assert out == {"1": (7, "exact"), "2": (42, "your override"), "3": (None, "skipped by you"),
                   "100480411": (632470, "built-in"), "4": (None, "no search results")}
    assert any("Steam app 632470" in l for l in logs)


def art_get(appid, files):
    """Fake Steam: search finds 'Game' -> appid; GetItems lists assets; files maps name -> bytes."""
    assets = {"asset_url_format": f"steam/apps/{appid}/h/${{FILENAME}}?t=1",
              "library_capsule_2x": "library_600x900_2x.jpg", "header": "header.jpg",
              "library_hero_2x": "library_hero_2x.jpg"}

    def get(url, **kw):
        if url.startswith(A.STORE_SEARCH_URL):     # every title is found, as app `appid`
            term = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["term"][0]
            return 200, json.dumps({"items": [app(appid, term)]}).encode()
        if url.startswith(A.GET_ITEMS_URL):
            return 200, json.dumps({"response": {"store_items": [
                {"appid": appid, "name": "Game", "assets": assets}]}}).encode()
        name = urllib.parse.urlparse(url).path.rsplit("/", 1)[-1]
        return (200, files[name]) if name in files else (404, b"")
    return get


def test_fetch_writes_slots_and_falls_back_to_librarycache(tmp_path):
    grid = tmp_path / "grid"
    grid.mkdir()
    cache = tmp_path / "steam/appcache/librarycache/55/abc"
    cache.mkdir(parents=True)
    (cache / "logo.png").write_bytes(png(640, 360) + b"\0" * 100)
    files = {"library_600x900_2x.jpg": jpeg(600, 900) + b"\0" * 100,
             "header.jpg": jpeg(460, 215) + b"\0" * 100,
             "library_hero_2x.jpg": jpeg(3840, 1240) + b"\0" * 100}
    n, matches, backup = A.fetch_steam_artworks(
        str(grid), [("Game", "1", 4000000001), ("Other", "2", 4000000002)], get=art_get(55, files),
        roots=[str(tmp_path / "steam")], overrides={"2": 0}, log=lambda m: None)
    assert n == 4 and backup is None and matches["1"] == (55, "exact")
    assert sorted(os.listdir(grid)) == ["4000000001.jpg", "4000000001_hero.jpg",
                                        "4000000001_logo.png", "4000000001p.jpg"]
    assert (grid / "4000000001p.jpg").read_bytes() == files["library_600x900_2x.jpg"]


def test_fetch_keeps_existing_art_unless_replace(tmp_path):
    grid = tmp_path / "grid"
    grid.mkdir()
    (grid / "4000000001p.png").write_bytes(b"nvidia cover")
    files = {"library_600x900_2x.jpg": jpeg(600, 900) + b"\0" * 100}
    get = art_get(55, files)
    n, _m, backup = A.fetch_steam_artworks(str(grid), [("Game", "1", 4000000001)], get=get,
                                           roots=[], overrides={}, log=lambda m: None)
    assert n == 0 and backup is None and os.listdir(grid) == ["4000000001p.png"]
    n, _m, backup = A.fetch_steam_artworks(str(grid), [("Game", "1", 4000000001)], get=get, replace=True,
                                           roots=[], overrides={}, backup_root=str(tmp_path), log=lambda m: None)
    assert n == 1 and os.listdir(grid) == ["4000000001p.jpg"]
    assert os.listdir(backup) == ["4000000001p.png"]
    assert open(os.path.join(backup, "4000000001p.png"), "rb").read() == b"nvidia cover"
