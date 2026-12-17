"""Shared test setup: no test ever reaches the network."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import gfn_steam_art  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(gfn_steam_art, "http_get", lambda url, **kw: (0, b""))
    monkeypatch.setattr(gfn_steam_art, "SEARCH_DELAY", 0)
