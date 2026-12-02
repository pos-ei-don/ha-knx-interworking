"""Tests for the climate restore-state file patch (patches/knx_climate_restore_patch.py). No Home Assistant needed.

The target is a trimmed copy of the places in homeassistant/components/knx/climate.py the patch edits, in the form of
the releases 2026.11 / 2026.12 and of dev (#195817 added ClimateServiceArgument to the climate imports).
Python 3.14 (Home Assistant's own): the patched code uses `except KeyError, ValueError:` and must compile.

    python -m pytest tests/test_climate_restore_patch.py
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.version_info < (3, 14), reason="the patched code is Python 3.14 (Home Assistant 2026.11+)"
)

PATCHES = Path(__file__).resolve().parent.parent / "custom_components" / "knx_interworking" / "patches"
SCRIPT = PATCHES / "knx_climate_restore_patch.py"

RELEASE = '''"""Support for KNX climate entities."""

from typing import Any, override

from xknx.devices import (
    Climate as XknxClimate,
    ClimateMode as XknxClimateMode,
    Device as XknxDevice,
)
from xknx.dpt.dpt_20 import HVACControllerMode, HVACOperationMode

from homeassistant.components.climate import (
    FAN_HIGH,
    SWING_ON,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, CONF_NAME, Platform, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType

from .const import CONTROLLER_MODES
from .entity import _KnxEntityBase

CONTROLLER_MODES_INV = {value: key for key, value in CONTROLLER_MODES.items()}


def _create_climate_ui(xknx, conf, name):
    return XknxClimate(
        xknx,
        name=name,
    )


class _KnxClimate(ClimateEntity, _KnxEntityBase):
    """Representation of a KNX climate device."""

    _device: XknxClimate
    _last_hvac_mode: HVACMode

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return device specific state attributes."""
        attr: dict[str, Any] = {}
        return attr

    @override
    async def async_added_to_hass(self) -> None:
        """Store register state change callback and start device object."""
        await super().async_added_to_hass()
        if self._device.mode is not None:
            self._device.mode.register_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_add(self._device.mode)

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Disconnect device object when removed."""
        if self._device.mode is not None:
            self._device.mode.unregister_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_remove(self._device.mode)
        await super().async_will_remove_from_hass()

    @override
    def after_update_callback(self, device: XknxDevice) -> None:
        """Call after device was updated."""
        if self._device.mode is not None and self._device.mode.supports_controller_mode:
            hvac_mode = CONTROLLER_MODES.get(
                self._device.mode.controller_mode, self.default_hvac_mode
            )
            if hvac_mode is not HVACMode.OFF:
                self._last_hvac_mode = hvac_mode
        super().after_update_callback(device)


class KnxYamlClimate(_KnxClimate):
    """Representation of a KNX climate device configured from YAML."""
'''

DEV = RELEASE.replace(
    "    ClimateEntityFeature,\n    HVACAction,\n",
    "    ClimateEntityFeature,\n    ClimateServiceArgument,\n    HVACAction,\n",
).replace("from homeassistant.const import ATTR_TEMPERATURE, CONF_NAME,", "from homeassistant.const import CONF_NAME,")


def _module():
    spec = importlib.util.spec_from_file_location("knx_climate_restore_patch_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(PATCHES))
    spec.loader.exec_module(mod)
    return mod


def _root(tmp_path: Path, source: str) -> Path:
    knx = tmp_path / "homeassistant" / "components" / "knx"
    knx.mkdir(parents=True)
    # a package without homeassistant.const: the import probe after writing skips (like a bare core checkout)
    # instead of importing an installed Home Assistant
    (tmp_path / "homeassistant" / "__init__.py").write_text("")
    _file(tmp_path).write_bytes(source.encode())
    return tmp_path


def _file(root: Path) -> Path:
    return root / "homeassistant" / "components" / "knx" / "climate.py"


def _run(root: Path, *args: str) -> tuple[int, str]:
    res = subprocess.run([sys.executable, str(SCRIPT), str(root), *args], capture_output=True, text=True, check=False)
    return res.returncode, res.stdout.strip()


def _status(root: Path) -> str:
    return _run(root, "--status")[1]


def _text(root: Path) -> str:
    return _file(root).read_bytes().decode()


@pytest.mark.parametrize("source", [RELEASE, DEV], ids=["release", "dev"])
def test_apply_status_revert(tmp_path: Path, source: str) -> None:
    root = _root(tmp_path, source)
    assert _status(root) == "missing"
    assert _run(root, "--check")[0] == 0 and _text(root) == source  # --check writes nothing
    assert _run(root)[0] == 0
    assert _status(root) == "applied"
    patched = _text(root)
    compile(patched, "climate.py", "exec")
    for snippet in (
        "from dataclasses import asdict, dataclass\nfrom typing import Any, Self, override\n",
        "from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity\n",
        "@dataclass\nclass KNXClimateExtraStoredData(ExtraStoredData):",
        "class _KnxClimate(ClimateEntity, _KnxEntityBase, RestoreEntity):",
        "last_state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE)",
        "def _restore_controller_mode(mode: XknxClimateMode, hvac_mode: HVACMode) -> None:",
        "            self._restore_last_state(last_state, last_hvac_mode)\n        await super().async_added_to_hass()\n",
        "    def extra_restore_state_data(self) -> KNXClimateExtraStoredData:",
        "    def _set_last_hvac_mode(self, mode: XknxClimateMode, hvac_mode: HVACMode) -> None:",
        "            if not self._device.supports_on_off and mode.controller_modes\n",
        "            and operation_mode in mode.gather_operation_modes(only_writable=False)\n",
        "                        mode.remote_value_operation_mode_standby,\n",
    ):
        assert snippet in patched
    # placed before ClimateServiceArgument on dev, before HVACAction in the releases - alphabetical in both
    follower = "ClimateServiceArgument" if source is DEV else "HVACAction"
    assert f"    ClimateEntityFeature,\n    ClimateEntityStateAttribute,\n    {follower}," in patched
    assert "            if hvac_mode is not HVACMode.OFF:\n                self._last_hvac_mode = hvac_mode\n" not in patched
    assert _run(root)[1].endswith("already patched")
    assert _run(root, "--revert")[0] == 0
    assert _text(root) == source  # byte-identical
    assert _status(root) == "missing"


def test_previous_version_is_replaced(tmp_path: Path) -> None:
    mod = _module()
    previous, problems = mod._anchor.apply_hunks(RELEASE, [list(e) for e in mod.PREVIOUS_EDITS])
    assert not problems and "self._restore_last_state(last_state)\n" in previous
    fresh = _root(tmp_path / "fresh", RELEASE)
    _run(fresh)
    root = _root(tmp_path / "upgrade", previous)
    assert _status(root) == "partial"
    rc, out = _run(root)
    assert rc == 0 and "replaces the previous version" in out
    assert _status(root) == "applied"
    assert _text(root) == _text(fresh)
    assert "ATTR_PRESET_MODE" not in _text(root)
    backup = _file(root).with_name("climate.py.knxrestore.bak")
    assert backup.read_bytes().decode() == RELEASE  # the unpatched file, not the previous version
    assert _run(root, "--revert")[0] == 0 and _text(root) == RELEASE


def test_revert_takes_back_the_previous_version(tmp_path: Path) -> None:
    mod = _module()
    previous, _ = mod._anchor.apply_hunks(RELEASE, [list(e) for e in mod.PREVIOUS_EDITS])
    root = _root(tmp_path, previous)
    assert _run(root, "--revert")[0] == 0
    assert _text(root) == RELEASE


def test_revert_keeps_other_edits_of_the_same_file(tmp_path: Path) -> None:
    root = _root(tmp_path, RELEASE)
    _run(root)
    other = "        attr: dict[str, Any] = {}\n"
    _file(root).write_bytes(_text(root).replace(other, other + "        attr['status_text'] = None\n").encode())
    assert _status(root) == "applied"
    assert _run(root, "--revert")[0] == 0
    assert _text(root) == RELEASE.replace(other, other + "        attr['status_text'] = None\n")


def test_unknown_restore_method_writes_nothing(tmp_path: Path) -> None:
    source = RELEASE.replace(
        "    @override\n    async def async_added_to_hass",
        "    def _restore_last_state(self, state):\n        pass\n\n    @override\n    async def async_added_to_hass",
    )
    root = _root(tmp_path, source)
    assert _status(root) == "partial"
    rc, out = _run(root)
    assert rc == 2 and "cannot be taken back" in out
    assert _text(root) == source


def test_changed_code_reports_anchors_missing(tmp_path: Path) -> None:
    source = RELEASE.replace("            if hvac_mode is not HVACMode.OFF:\n", "            if hvac_mode:\n")
    root = _root(tmp_path, source)
    assert _status(root) == "anchors-missing"
    assert _run(root)[0] == 2
    assert _text(root) == source


def test_previous_version_with_another_restore_method_writes_nothing(tmp_path: Path) -> None:
    """Taking back the previous version must leave no restore method; one still there is unknown code - keep out."""
    mod = _module()
    previous, _ = mod._anchor.apply_hunks(RELEASE, [list(e) for e in mod.PREVIOUS_EDITS])
    extra = "    def _restore_last_state(self, state):\n        pass\n\n"
    yaml_class = '    """Representation of a KNX climate device configured from YAML."""\n'
    source = previous.replace(yaml_class, yaml_class + "\n" + extra)
    assert source.count(mod.MARKER) == 2
    base, why = mod.unpatched_base(source)
    assert base is None and "marker left" in why
    root = _root(tmp_path, source)
    rc, out = _run(root)
    assert rc == 2 and "cannot be taken back" in out
    assert _text(root) == source
    rc, out = _run(root, "--revert")
    assert rc == 2 and "NOT reverted" in out
    assert _text(root) == source


@pytest.mark.parametrize("source", [RELEASE, DEV], ids=["release", "dev"])
def test_version_0102_is_replaced(tmp_path: Path, source: str) -> None:
    mod = _module()
    v0102, problems = mod._anchor.apply_hunks(source, [list(e) for e in mod.EDITS_0102])
    assert not problems and "mode.controller_modes or mode.gather_controller_modes(" in v0102
    fresh = _root(tmp_path / "fresh", source)
    _run(fresh)
    root = _root(tmp_path / "upgrade", v0102)
    assert _status(root) == "partial"
    rc, out = _run(root)
    assert rc == 0 and "replaces the previous version" in out
    assert _status(root) == "applied"
    assert _text(root) == _text(fresh)
    backup = _file(root).with_name("climate.py.knxrestore.bak")
    assert backup.read_bytes().decode() == source  # the unpatched file, not the 0.10.2 version
    assert _run(root, "--revert")[0] == 0 and _text(root) == source


@pytest.mark.parametrize("source", [RELEASE, DEV], ids=["release", "dev"])
def test_revert_takes_back_version_0102(tmp_path: Path, source: str) -> None:
    mod = _module()
    v0102, _ = mod._anchor.apply_hunks(source, [list(e) for e in mod.EDITS_0102])
    root = _root(tmp_path, v0102)
    assert _run(root, "--revert")[0] == 0
    assert _text(root) == source


def test_versions_differ_only_in_two_blocks() -> None:
    mod = _module()
    changed = [n for n, (a, b) in enumerate(zip(mod.EDITS, mod.EDITS_0102, strict=True)) if a != b]
    assert len(changed) == 2
    assert mod.RESTORE_METHOD != mod.RESTORE_METHOD_0102
    assert mod.AFTER_UPDATE_NEW != mod.AFTER_UPDATE_NEW_0102
