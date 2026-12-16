#!/usr/bin/env python3
"""
shortcuts_diff.py — field-level diff of two Steam shortcuts.vdf files.

Steam re-saves shortcuts.vdf on exit (field order, LastPlayTime, wrappers that
plugins add), so comparing bytes says little. This matches shortcuts by appid
(then by name) and prints what was added, removed or changed.

Usage:
  python3 tools/shortcuts_diff.py OLD.vdf NEW.vdf
Exit code: 0 if there are no differences, 1 otherwise.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gfn_common import parse_binary_vdf, has_gfn_tag, sc_get  # noqa: E402


def load(path):
    with open(path, "rb") as f:
        vdf = parse_binary_vdf(f.read())
    if not vdf or "shortcuts" not in vdf:
        sys.exit(f"cannot parse {path}")
    return list(vdf["shortcuts"].values())


def ident(sc):
    appid = sc_get(sc, "appid", 0) or 0
    return ("appid", appid & 0xFFFFFFFF) if appid else ("name", sc_get(sc, "AppName", ""))


def label(sc):
    gfn = " [GeForce NOW]" if has_gfn_tag(sc) else ""
    return f"{sc_get(sc, 'AppName', '?')}{gfn}"


def diff(old, new):
    old_by = {ident(s): s for s in old}
    new_by = {ident(s): s for s in new}
    removed = sorted(f"- removed: {label(old_by[k])}" for k in old_by.keys() - new_by.keys())
    added = sorted(f"+ added:   {label(new_by[k])}" for k in new_by.keys() - old_by.keys())
    changed = []
    for key in sorted(old_by.keys() & new_by.keys(), key=str):
        a, b = old_by[key], new_by[key]
        la = {k.lower(): v for k, v in a.items()}
        lb = {k.lower(): v for k, v in b.items()}
        fields = [f"    {k}: {la.get(k)!r} -> {lb.get(k)!r}"
                  for k in sorted(la.keys() | lb.keys()) if la.get(k) != lb.get(k)]
        if fields:
            changed += [f"~ changed: {label(b)}"] + fields
    return removed + added + changed


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    old, new = load(argv[0]), load(argv[1])
    out = diff(old, new)
    print(f"{len(old)} shortcut(s) in {argv[0]}, {len(new)} in {argv[1]}")
    print("\n".join(out) if out else "no differences")
    return 1 if out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
