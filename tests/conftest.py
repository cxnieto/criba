import os

import pytest


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CRIBA_HOME", str(tmp_path / "home"))
    if os.name != "nt":
        monkeypatch.setattr("send2trash.plat_other.HOMETRASH_B", os.fsencode(tmp_path / "trash"))
    return tmp_path
