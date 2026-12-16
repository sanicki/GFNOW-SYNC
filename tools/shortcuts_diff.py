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
from gfn_common import parse_binary_vdf, diff_shortcuts  # noqa: E402


def load(path):
    with open(path, "rb") as f:
        vdf = parse_binary_vdf(f.read())
    if not vdf or "shortcuts" not in vdf:
        sys.exit(f"cannot parse {path}")
    return list(vdf["shortcuts"].values())


def diff(old, new):
    return diff_shortcuts(old, new)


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
