"""Dev-only tests for tools/gfn_library_check.py."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import builders as B  # noqa: E402
import gfn_library_check as L  # noqa: E402

URL = "https://apps.gxn.nvidia.com/graphql?requestType=panels%2FLibrary&huid=secret-user"


def game(gid, title, *variants):
    return {"id": gid, "title": title, "images": {},
            "variants": [{"id": cms, "appStore": store,
                          "gfn": {"library": {"status": status, "selected": sel,
                                              "playStatus": "PLAYABLE", "subscription": None}}}
                         for cms, store, status, sel in variants]}


def test_report_explains_missing_games(tmp_path, monkeypatch):
    ud = str(tmp_path)
    older = [game("a", "Owned Game", ("1", "STEAM", "PLATFORM_SYNC", True)),
             game("b", "Flipped Game", ("2", "EPIC", "MANUAL", True))]
    newer = [game("b", "Flipped Game", ("2", "EPIC", "MANUAL", False)),
             game("c", "Manual Game", ("3", "STEAM", "MANUAL", False)),
             game("d", "Store Game", ("4", "STEAM", "NOT_OWNED", False))]
    B.write_cachestorage(ud, [("e1", URL, B.json_bytes(B.graphql_response(older)), 1000),
                              ("e2", "https://apps.gxn.nvidia.com/graphql?operationName=Search",
                               B.json_bytes(B.graphql_response(newer)), 2000)])
    monkeypatch.setattr(L.gfn_config, "detect_backend", lambda: ("app.id", ud))
    rep = L.build_report(["flipped", "nothing here"])
    assert "games seen in cached replies: 4   included by GFN Sync: 1" in rep
    flagged = rep.split("== Not included, but possibly yours ==")[1].split("== Search ==")[0]
    assert "'Flipped Game': selected in an older reply, not in the newest one; library status MANUAL" in flagged
    assert "newest reply (Search): EPIC 2: status=MANUAL selected=False" in flagged
    assert "'Manual Game': library status MANUAL" in flagged
    assert "Store Game" not in flagged and "Owned Game" not in flagged
    assert "panelsLibrary: EPIC 2: status=MANUAL selected=True" in rep
    assert "'nothing here': 0 game(s)" in rep and "not in gfn-electron's cache at all" in rep
    assert "secret-user" not in rep and "huid" not in rep


def test_nothing_flagged(tmp_path, monkeypatch):
    ud = str(tmp_path)
    B.write_cachestorage(ud, [("e1", URL, B.json_bytes(B.graphql_response(
        [game("d", "Store Game", ("4", "STEAM", "NOT_OWNED", False))])), 1000)])
    monkeypatch.setattr(L.gfn_config, "detect_backend", lambda: ("app.id", ud))
    assert "none: every game not included is marked NOT_OWNED" in L.build_report([])
