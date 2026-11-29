#!/usr/bin/env python3
"""KNX climate: show your own names for the operation modes (preset_mode).

The KNX climate entity names its presets through the KNX integration's translation files
(``entity.climate.knx_climate.state_attributes.preset_mode.state.<preset>``). This script writes the
chosen names into every ``translations/*.json`` of ``homeassistant/components/knx``. Only the
*displayed* text changes: the preset values (``comfort``, ``standby``, ``economy``,
``building_protection``) stay what they are, so automations, scripts and services keep working.

    python3 knx_preset_names_patch.py <ROOT> --names='{"standby": "Day"}' [--status|--revert]

    ROOT      directory that contains ``homeassistant/components/knx/``
    --names   JSON object preset -> name; an empty name leaves that preset as shipped
    --status  print exactly one word: applied | missing | partial | anchors-missing | file-missing
    --revert  restore the backups (``*.json.presetnames.bak``)

Backups are written once, before the first change, so a later change of names never overwrites the
original. Takes effect after a restart (translations are loaded once).
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

PRESETS = ("comfort", "standby", "economy", "building_protection")
PATH = ("entity", "climate", "knx_climate", "state_attributes", "preset_mode", "state")
SUFFIX = ".presetnames.bak"


def _args(argv: list[str]) -> tuple[Path, str, dict[str, str]]:
    root = Path(argv[1] if len(argv) > 1 else ".")
    mode, names = "", {}
    for a in argv[2:]:
        if a.startswith("--names="):
            raw = json.loads(a.split("=", 1)[1] or "{}")
            names = {k: str(v).strip() for k, v in raw.items() if k in PRESETS and str(v).strip()}
        elif a.startswith("--"):
            mode = a
    return root, mode, names


def _states(data: dict) -> dict | None:
    node = data
    for key in PATH:
        node = node.get(key) if isinstance(node, dict) else None
        if node is None:
            return None
    return node if isinstance(node, dict) else None


def _files(root: Path) -> list[Path]:
    return sorted((root / "homeassistant" / "components" / "knx" / "translations").glob("*.json"))


def _ziele(root: Path) -> list[tuple[Path, dict, dict]] | None:
    """Translation files that carry the preset_mode states. Languages without the block fall back to English in
    Home Assistant, so they are left alone; ``en.json`` must have it (None = anchors missing)."""
    out = []
    for f in _files(root):
        data = json.loads(f.read_text(encoding="utf-8"))
        states = _states(data)
        if states is None:
            if f.name == "en.json":
                return None
            continue
        out.append((f, data, states))
    return out


def status(root: Path, names: dict[str, str]) -> str:
    if not _files(root):
        return "file-missing"
    ziele = _ziele(root)
    if ziele is None:
        return "anchors-missing"
    fertig = offen = 0
    for _f, _data, states in ziele:
        for preset, name in names.items():
            if states.get(preset) == name:
                fertig += 1
            else:
                offen += 1
    if offen == 0:
        return "applied"
    return "missing" if fertig == 0 else "partial"


def apply(root: Path, names: dict[str, str]) -> int:
    if status(root, names) in ("anchors-missing", "file-missing"):
        print("not applied: translation files or preset_mode states not found")
        return 2
    for f, data, states in _ziele(root) or []:
        if all(states.get(p) == n for p, n in names.items()):
            continue
        bak = f.with_name(f.name + SUFFIX)
        if not bak.exists():
            shutil.copy2(f, bak)
        states.update(names)
        f.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("applied")
    return 0


def revert(root: Path) -> int:
    n = 0
    for f in _files(root):
        bak = f.with_name(f.name + SUFFIX)
        if bak.exists():
            shutil.copy2(bak, f)
            bak.unlink()
            n += 1
    print(f"reverted {n} file(s)")
    return 0


def main(argv: list[str]) -> int:
    root, mode, names = _args(argv)
    if mode == "--status":
        print(status(root, names))
        return 0
    if mode == "--revert":
        return revert(root)
    if not names:
        print("applied")  # nothing to rename
        return 0
    return apply(root, names)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
