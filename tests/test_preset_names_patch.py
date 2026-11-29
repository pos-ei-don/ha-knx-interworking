"""Tests for the preset-name file patch (patches/knx_preset_names_patch.py). No Home Assistant needed.

    python -m pytest tests/test_preset_names_patch.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parent.parent / "custom_components" / "knx_interworking" / "patches" / "knx_preset_names_patch.py"
)
NAMES = {"comfort": "Komfort", "standby": "Tag", "economy": "Nacht", "building_protection": "Frost"}


def _root(tmp_path: Path, broken: bool = False) -> Path:
    tr = tmp_path / "homeassistant" / "components" / "knx" / "translations"
    tr.mkdir(parents=True)
    for lang, eco in (("de", "Eco"), ("en", "Eco")):
        state = {"auto": "Auto", "building_protection": "Gebäudeschutz", "comfort": "Komfort", "economy": eco, "standby": "Standby"}
        data = {"entity": {"climate": {"knx_climate": {"state_attributes": {"preset_mode": {"name": "x", "state": state}}}}}}
        if broken:
            data = {"entity": {"climate": {}}}
        (tr / f"{lang}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def _run(root: Path, *args: str, names: dict | None = None) -> str:
    cmd = [sys.executable, str(SCRIPT), str(root), *args, f"--names={json.dumps(names if names is not None else NAMES)}"]
    return subprocess.run(cmd, capture_output=True, text=True, check=False).stdout.strip()


def _state(root: Path, lang: str) -> dict:
    d = json.loads((root / "homeassistant/components/knx/translations" / f"{lang}.json").read_text(encoding="utf-8"))
    return d["entity"]["climate"]["knx_climate"]["state_attributes"]["preset_mode"]["state"]


def test_status_apply_revert(tmp_path: Path) -> None:
    root = _root(tmp_path)
    assert _run(root, "--status") == "partial"  # "Komfort" stands already in de
    assert _run(root) == "applied"
    assert _run(root, "--status") == "applied"
    for lang in ("de", "en"):
        st = _state(root, lang)
        assert st["standby"] == "Tag" and st["economy"] == "Nacht" and st["building_protection"] == "Frost"
        assert st["auto"] == "Auto"  # untouched
    assert _run(root, "--revert").startswith("reverted 2")
    assert _state(root, "de")["economy"] == "Eco" and _state(root, "en")["standby"] == "Standby"


def test_backup_keeps_original_when_names_change(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _run(root)
    _run(root, names={"economy": "Schlafen"})
    assert _state(root, "de")["economy"] == "Schlafen"
    _run(root, "--revert")
    assert _state(root, "de")["economy"] == "Eco"  # the original, not "Nacht"


def test_empty_names_change_nothing(tmp_path: Path) -> None:
    root = _root(tmp_path)
    assert _run(root, names={"standby": "  "}) == "applied"
    assert _state(root, "de")["standby"] == "Standby"


def test_anchors_missing_writes_nothing(tmp_path: Path) -> None:
    root = _root(tmp_path, broken=True)
    assert _run(root, "--status") == "anchors-missing"
    assert _run(root).startswith("not applied")
    assert not list((root / "homeassistant/components/knx/translations").glob("*.bak"))


def test_language_without_block_is_skipped(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "homeassistant/components/knx/translations/xx.json").write_text('{"entity": {}}', encoding="utf-8")
    assert _run(root) == "applied" and _run(root, "--status") == "applied"
    assert json.loads((root / "homeassistant/components/knx/translations/xx.json").read_text()) == {"entity": {}}


def test_file_missing(tmp_path: Path) -> None:
    assert _run(tmp_path, "--status") == "file-missing"
