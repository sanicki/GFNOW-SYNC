"""Dev-only tests for gfn_collections.py.

Entry shapes come from a real device's recon report (cloud-storage-namespace-1.json):
live collections {key, timestamp, value, version}, a user-made one with
conflictResolutionMethod/strMethodId, deleted ones {key, timestamp, version, is_deleted}.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import gfn_collections as G  # noqa: E402

NOW = 1797500000
DIV2 = -2053471049                  # signed, as in shortcuts.vdf
DIV2_U = 2241496247


def entry(key, value=None, version="1", deleted=False, **extra):
    e = {"key": key, "timestamp": 1700000000, "version": version}
    if deleted:
        e["is_deleted"] = True
    else:
        e["value"] = json.dumps(value)
    e.update(extra)
    return [key, e]


def device_like():
    return [
        entry("showcases.2", "opaque", version="1556"),
        entry("user-collections.favorite", {"id": "favorite", "name": "Favorites", "added": [], "removed": []}),
        entry("user-collections.hidden", {"id": "hidden", "name": "Hidden", "added": [622590, 813000],
                                          "removed": []}, version="1547"),
        entry("user-collections.srm-QmF0dGxlLm5ldA==", deleted=True, version="1586"),
        entry("NewContentRollup_503560", "x", version="1582"),
        entry("user-collections.uc-OZLHxmqVM8Ba", {"id": "uc-OZLHxmqVM8Ba", "name": "GFN Probe",
                                                   "added": [503560], "removed": []}, version="1617",
              conflictResolutionMethod="custom", strMethodId="union-collections"),
    ]


def test_collection_id_is_stable_and_safe():
    assert G.collection_id("GeForce NOW") == "gfnsync-R2VGb3JjZSBOT1c"
    assert G.collection_id("a?>") == "gfnsync-YT8-"


def test_create_appends_one_entry_and_keeps_the_rest():
    data = device_like()
    before = json.dumps(data)
    new, change = G.plan_collection(data, add=[DIV2, 5], now=NOW)
    assert json.dumps(data) == before                       # input untouched
    assert new[:-1] == data                                 # every other entry as it was
    key, e = new[-1]
    assert key == "user-collections.gfnsync-R2VGb3JjZSBOT1c"
    assert e == {"key": key, "timestamp": NOW, "value": e["value"], "version": str(NOW),
                 "conflictResolutionMethod": "custom", "strMethodId": "union-collections"}
    assert json.loads(e["value"]) == {"id": "gfnsync-R2VGb3JjZSBOT1c", "name": "GeForce NOW",
                                      "added": [5, DIV2_U], "removed": []}
    assert change["created"] and change["added"] == [5, DIV2_U] and change["members"] == 2


def test_resync_is_a_no_op_and_adds_only_new_members():
    new, _ = G.plan_collection(device_like(), add=[DIV2], now=NOW)
    again, change = G.plan_collection(new, add=[DIV2], now=NOW + 5)
    assert change is None and again is new
    more, change = G.plan_collection(new, add=[DIV2, 7], now=NOW + 5)
    assert change["added"] == [7] and not change["created"]
    assert len(more) == len(new)                            # updated in place, no duplicate
    assert json.loads(more[-1][1]["value"])["added"] == [DIV2_U, 7]
    assert more[-1][1]["version"] == str(NOW + 5)


def test_remove_and_delete_when_empty():
    new, _ = G.plan_collection(device_like(), add=[DIV2, 7], now=NOW)
    less, change = G.plan_collection(new, remove=[7], now=NOW + 1)
    assert change["removed"] == [7] and json.loads(less[-1][1]["value"])["added"] == [DIV2_U]
    gone, change = G.plan_collection(less, remove=[DIV2], now=NOW + 2)
    assert change["deleted"]
    assert gone[-1][1] == {"key": gone[-1][0], "timestamp": NOW + 2, "is_deleted": True,
                           "version": str(NOW + 2)}
    # adding again revives the same key instead of appending a second one
    back, change = G.plan_collection(gone, add=[DIV2], now=NOW + 3)
    assert len(back) == len(gone) and change["created"]
    assert json.loads(back[-1][1]["value"])["added"] == [DIV2_U]


def test_nothing_to_remove_and_no_collection_means_no_change():
    data = device_like()
    assert G.plan_collection(data, remove=[DIV2], now=NOW) == (data, None)


def test_uses_users_own_collection_with_the_same_name():
    data = device_like() + [entry("user-collections.uc-Mine", {"id": "uc-Mine", "name": "geforce now ",
                                                               "added": [1], "removed": [DIV2_U]})]
    new, change = G.plan_collection(data, add=[DIV2], now=NOW)
    assert change["key"] == "user-collections.uc-Mine" and not change["created"]
    assert len(new) == len(data)
    assert json.loads(new[-1][1]["value"]) == {"id": "uc-Mine", "name": "geforce now ",
                                               "added": [1, DIV2_U], "removed": []}
    # emptying a collection the user made never deletes it
    emptied, change = G.plan_collection(new, remove=[1, DIV2], now=NOW + 1)
    assert not change["deleted"] and json.loads(emptied[-1][1]["value"])["added"] == []


def cloud(user_dir, data, namespaces=((1, "1617"),), ns=1):
    cs = os.path.join(user_dir, "config", "cloudstorage")
    os.makedirs(cs, exist_ok=True)
    with open(os.path.join(cs, f"cloud-storage-namespace-{ns}.json"), "w") as f:
        json.dump(data, f)
    with open(os.path.join(cs, "cloud-storage-namespaces.json"), "w") as f:
        json.dump([list(n) for n in namespaces], f)
    return os.path.join(cs, f"cloud-storage-namespace-{ns}.json")


def test_namespace_file_follows_user_collections(tmp_path):
    ud = str(tmp_path)
    cloud(ud, [], namespaces=((3, "0"), (1, "5"), (4, "0")), ns=3)
    path = cloud(ud, device_like(), namespaces=((3, "0"), (1, "5"), (4, "0")), ns=1)
    assert G.namespace_file(ud) == path
    cloud(ud, device_like(), namespaces=((3, "0"), (1, "5")), ns=3)
    assert G.namespace_file(ud).endswith("cloud-storage-namespace-3.json")


def test_update_writes_backup_and_dry_run_writes_nothing(tmp_path):
    ud = str(tmp_path)
    path = cloud(ud, device_like())
    before = open(path).read()
    change, msg = G.update_collection(ud, add=[DIV2], dry_run=True, now=NOW)
    assert change["created"] and open(path).read() == before
    assert sorted(os.listdir(os.path.dirname(path))) == ["cloud-storage-namespace-1.json",
                                                        "cloud-storage-namespaces.json"]
    change, msg = G.update_collection(ud, add=[DIV2], now=NOW)
    assert "created, +1 -0 game(s), 1 in total" in msg and "backup:" in msg
    assert json.load(open(path))[-1][0] == "user-collections.gfnsync-R2VGb3JjZSBOT1c"
    backups = [f for f in os.listdir(os.path.dirname(path)) if ".gfnsync-sync-" in f]
    assert len(backups) == 1
    assert open(os.path.join(os.path.dirname(path), backups[0])).read() == before
    assert G.update_collection(ud, add=[DIV2], now=NOW + 1)[0] is None


def test_missing_or_bad_file_is_reported_not_raised(tmp_path):
    change, msg = G.update_collection(str(tmp_path), add=[DIV2])
    assert change is None and "has not created" in msg
    assert not (tmp_path / "config").exists()
    path = cloud(str(tmp_path), {"not": "a list"})
    change, msg = G.update_collection(str(tmp_path), add=[DIV2])
    assert change is None and "cannot read" in msg
    assert json.load(open(path)) == {"not": "a list"}
