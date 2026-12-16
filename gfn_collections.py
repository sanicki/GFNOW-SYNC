#!/usr/bin/env python3
"""
gfn_collections.py — keep a "GeForce NOW" collection in Steam holding the GFN
Sync shortcuts.

Where Steam keeps collections (seen in a recon report from a real device):
  <profile>/config/cloudstorage/cloud-storage-namespace-1.json is a JSON list of
  [key, entry] pairs. A collection is the pair
    ["user-collections.<id>", {"key": ..., "timestamp": <unix s>,
      "value": "<JSON {id, name, added: [appid...], removed: [...]}>",
      "version": "<str>", "conflictResolutionMethod": "custom",
      "strMethodId": "union-collections"}]
  and a deleted one keeps only key, timestamp, version and "is_deleted": true.
  Steam itself also keeps non-Steam members in localconfig.vdf
  (WebStorage/user-collections), which is local to the device.

How this writes it: the same way Steam ROM Manager does
(src/lib/category-manager.ts, commit a026089): pick the namespace file that
already holds user-collections, update or add one entry in place with
version = timestamp = now, leave every other entry untouched, and let Steam
update localconfig.vdf itself. Members are shortcut appids as unsigned 32-bit
numbers, which is how Steam listed a shortcut in the report.

Steam must be closed while this writes (callers check).
"""

import base64
import copy
import json
import os
import time

import gfn_config
from gfn_common import backup_file

COLLECTION_PREFIX = "user-collections."


def collection_id(name=None):
    """Our collection's id: gfnsync- + URL-safe base64 of its name (like SRM's srm-)."""
    name = name or gfn_config.COLLECTION_NAME
    b64 = base64.urlsafe_b64encode(name.encode("utf-8")).decode("ascii").rstrip("=")
    return f"gfnsync-{b64}"


def namespace_file(user_dir):
    """The cloud-storage namespace file holding user collections (namespace 1 by default)."""
    cs = os.path.join(user_dir, "config", "cloudstorage")
    active = 1
    try:
        with open(os.path.join(cs, "cloud-storage-namespaces.json"), encoding="utf-8") as f:
            namespaces = json.load(f)
        for entry in namespaces:
            nid = entry[0]
            path = os.path.join(cs, f"cloud-storage-namespace-{nid}.json")
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    if '"user-collections.' in f.read():
                        active = nid
                        break
    except (OSError, ValueError, TypeError, IndexError, KeyError):
        pass
    return os.path.join(cs, f"cloud-storage-namespace-{active}.json")


def load_namespace(path):
    """Read a namespace file. Returns the list, or raises ValueError."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list) or not all(
            isinstance(p, list) and len(p) == 2 and isinstance(p[0], str) and isinstance(p[1], dict)
            for p in data):
        raise ValueError("unexpected cloud-storage format")
    return data


def _value(entry):
    if entry.get("is_deleted") or "value" not in entry:
        return None
    try:
        col = json.loads(entry["value"])
    except (ValueError, TypeError):
        return None
    return col if isinstance(col, dict) else None


def find_collection(data, name=None):
    """Find our collection: by our id first, else a live collection with the same
    name (case-insensitive). Returns (index or None, key, collection dict or None)."""
    name = name or gfn_config.COLLECTION_NAME
    own_key = COLLECTION_PREFIX + collection_id(name)
    for i, (key, entry) in enumerate(data):
        if key == own_key:
            return i, key, _value(entry)
    for i, (key, entry) in enumerate(data):
        if key.startswith(COLLECTION_PREFIX):
            col = _value(entry)
            if col and str(col.get("name", "")).strip().upper() == name.strip().upper():
                return i, key, col
    return None, own_key, None


def plan_collection(data, add=(), remove=(), name=None, now=None):
    """Work out the new namespace data.

    add/remove: shortcut appids (any sign; stored unsigned).
    Returns (new_data, change) where change is None when nothing changes, else a
    dict {key, name, added: [...], removed: [...], created, deleted, members}.
    """
    name = name or gfn_config.COLLECTION_NAME
    add = sorted({int(a) & 0xFFFFFFFF for a in add})
    remove = {int(r) & 0xFFFFFFFF for r in remove} - set(add)
    idx, key, col = find_collection(data, name)
    if col is None and not add:
        return data, None
    created = col is None
    original = copy.deepcopy(col) if col else None
    col = copy.deepcopy(col) if col else {"id": key[len(COLLECTION_PREFIX):], "name": name,
                                          "added": [], "removed": []}
    col.setdefault("added", [])
    col.setdefault("removed", [])
    members = list(col["added"])
    present = set(members)
    added_now = [a for a in add if a not in present]
    members += added_now
    removed_now = [m for m in members if m in remove]
    members = [m for m in members if m not in remove]
    col["added"] = members
    col["removed"] = [r for r in col["removed"] if r not in set(add)]
    if not created and col == original:
        return data, None

    now = int(now if now is not None else time.time())
    own = key == COLLECTION_PREFIX + collection_id(name)
    deleted = own and not members
    if deleted:
        entry = {"key": key, "timestamp": now, "is_deleted": True, "version": str(now)}
    else:
        entry = {"key": key, "timestamp": now, "value": json.dumps(col, separators=(",", ":"),
                                                                   ensure_ascii=False),
                 "version": str(now), "conflictResolutionMethod": "custom",
                 "strMethodId": "union-collections"}
    new = list(data)
    if idx is None:
        new.append([key, entry])
    else:
        new[idx] = [key, entry]
    change = {"key": key, "name": col.get("name", name), "added": added_now,
              "removed": removed_now, "created": created, "deleted": deleted,
              "members": len(members)}
    return new, change


def describe(change):
    if change is None:
        return f'Steam collection "{gfn_config.COLLECTION_NAME}": no change'
    what = ("created" if change["created"] else "removed (now empty)" if change["deleted"]
            else "updated")
    return (f'Steam collection "{change["name"]}": {what}, +{len(change["added"])} '
            f'-{len(change["removed"])} game(s), {change["members"]} in total')


def update_collection(user_dir, add=(), remove=(), dry_run=False, backup_kind="sync", now=None):
    """Plan and (unless dry_run) write the collection change.

    Returns (change or None, message). Never raises for a missing or odd file:
    the shortcuts are what matter, so a collection problem is only reported.
    """
    path = namespace_file(user_dir)
    if not os.path.isfile(path):
        return None, ("Steam collection not written: Steam has not created "
                      f"{os.path.basename(path)} yet (start Steam once, then sync again).")
    try:
        data = load_namespace(path)
    except (OSError, ValueError) as e:
        return None, f"Steam collection not written: cannot read {path} ({e})."
    new, change = plan_collection(data, add, remove, now=now)
    if change is None or dry_run:
        return change, describe(change)
    backup = backup_file(path, kind=backup_kind)
    tmp = path + ".gfnsync-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(new, separators=(",", ":"), ensure_ascii=False))
    os.replace(tmp, path)
    return change, describe(change) + f"\n    (backup: {backup})"


if __name__ == "__main__":
    print(collection_id())
