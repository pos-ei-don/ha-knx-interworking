#!/usr/bin/env python3
"""KNX climate: restore the last state after a Home Assistant restart, until the bus answers.

After every restart all KNX climate entities reported hvac_mode `off` and preset `standby` for minutes - until the
state sync of a large bus had read them (6 minutes measured). Cause: `_KnxClimate` has no RestoreEntity part; before
the first telegram `xknx.Climate.on.value` is None (so `is_on` is False and the mode OFF) and
`ClimateMode.operation_mode` holds the xknx default STANDBY. The same issue existed for the KNX switch and is fixed
there by home-assistant/core#176352 (restore the last state). This patch does the same for climate: on/off,
controller mode and preset (operation mode) are pre-filled from the last state - internally only (RemoteValue.value
and the ClimateMode attributes send no telegram), before the device is registered on the bus; the first real
telegram overwrites them. The target temperature is deliberately not restored (inconsistent with setpoint shift).

Since 0.10.2 the code is that of home-assistant/core#187417 after the code owner's review: the last non-off HVAC mode
is stored as extra restore data (`KNXClimateExtraStoredData`), so an entity that was switched off by its on/off address
comes back with the mode it had before, and `turn_on` only remembers controller modes it can write. The edits are the
lines of the pull request; the import of `ClimateEntityStateAttribute` is placed so it fits both the releases
(2026.11, 2026.12) and `dev`.

Anchors are matched tolerantly and the result is checked before writing (see _anchor.py). Coexists with the
status-text patch on the same file: --revert takes back exactly these edits (reverse replacement, no backup copy),
so the other patch stays untouched. A backup (.knxrestore.bak) is still written when applying.

Since 0.10.3 it also follows the bot review of the pull request: with an on/off address any reported controller mode is
remembered (turn_on doesn't write it then), the preset is restored like a value received from the bus - with binary
operation mode addresses only if a readable DPT 20.102 or controller status address is there (binary objects can all
answer 0, which xknx ignores).

An older version of this patch (0.10.2: EDITS_0102; 0.8.3 - 0.10.1: PREVIOUS_EDITS) counts as `partial`. Applying takes
it back first and writes the current one; --revert takes back whichever version is there.

    python3 knx_climate_restore_patch.py <ROOT> [--check|--revert|--status|--orphans]
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _anchor  # noqa: E402  (tolerant anchors + safety check, see there)

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
MODE = next((a for a in sys.argv[2:] if a.startswith("--")), "")
KNX = ROOT / "homeassistant" / "components" / "knx"
REL = "climate.py"
SUFFIX = ".knxrestore.bak"
MARKER = "def _restore_last_state("

EXTRA_DATA_CLASS = '''@dataclass
class KNXClimateExtraStoredData(ExtraStoredData):
    """Last non-off HVAC mode of a KNX climate entity, stored for restoring."""

    last_hvac_mode: HVACMode

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return asdict(self)

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize stored data from a dict."""
        try:
            last_hvac_mode = HVACMode(restored["last_hvac_mode"])
        except KeyError, ValueError:
            return None
        if last_hvac_mode is HVACMode.OFF:
            return None
        return cls(last_hvac_mode=last_hvac_mode)


'''

RESTORE_METHOD = '''    def _restore_last_state(
        self, last_state: State, last_hvac_mode: HVACMode | None
    ) -> None:
        """Restore on/off and modes until they are updated from the bus."""
        if (mode := self._device.mode) is not None and last_hvac_mode is not None:
            # the controller keeps this mode while turned off by the on/off address
            self._restore_controller_mode(mode, last_hvac_mode)
            self._set_last_hvac_mode(mode, last_hvac_mode)
        try:
            hvac_mode = HVACMode(last_state.state)
        except ValueError:  # unknown, unavailable or invalid
            return
        if self._device.supports_on_off:
            self._device.on.value = hvac_mode != HVACMode.OFF
        if mode is None:
            return
        if hvac_mode != HVACMode.OFF or not self._device.supports_on_off:
            self._restore_controller_mode(mode, hvac_mode)
        # a mode turn_on can't use doesn't replace the stored last hvac mode
        self._set_last_hvac_mode(mode, hvac_mode)

        # the preset_mode state attribute only exists when operation modes are writable
        # inverse of the preset_mode property: operation_mode.name.lower()
        operation_mode = HVACOperationMode.__members__.get(
            str(
                last_state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE)
            ).upper()
        )
        if (
            operation_mode is not None
            and operation_mode in mode.gather_operation_modes(only_writable=False)
            # binary operation mode addresses can answer all zero (eg. standby without
            # standby address), which xknx ignores - the preset would never update
            and (
                mode.remote_value_operation_mode.readable
                or mode.remote_value_controller_status.readable
                or not any(
                    remote_value.initialized
                    for remote_value in (
                        mode.remote_value_operation_mode_comfort,
                        mode.remote_value_operation_mode_economy,
                        mode.remote_value_operation_mode_protection,
                        mode.remote_value_operation_mode_standby,
                    )
                )
            )
        ):
            mode.operation_mode = operation_mode

    @staticmethod
    def _restore_controller_mode(mode: XknxClimateMode, hvac_mode: HVACMode) -> None:
        """Restore the controller mode like a value received from the bus.

        hvac_mode shows any mode the state addresses can report, even if it is
        not writable.
        """
        if (
            knx_controller_mode := CONTROLLER_MODES_INV.get(hvac_mode)
        ) in mode.gather_controller_modes(only_writable=False):
            mode.controller_mode = knx_controller_mode

'''

EXTRA_DATA_PROPERTY = '''    @property
    @override
    def extra_restore_state_data(self) -> KNXClimateExtraStoredData:
        """Return the last non-off HVAC mode to be restored."""
        return KNXClimateExtraStoredData(last_hvac_mode=self._last_hvac_mode)

'''

AFTER_UPDATE_OLD = '''        """Call after device was updated."""
        if self._device.mode is not None and self._device.mode.supports_controller_mode:
            hvac_mode = CONTROLLER_MODES.get(
                self._device.mode.controller_mode, self.default_hvac_mode
            )
            if hvac_mode is not HVACMode.OFF:
                self._last_hvac_mode = hvac_mode
        super().after_update_callback(device)
'''

AFTER_UPDATE_NEW = '''        """Call after device was updated."""
        if self._device.mode is not None and self._device.mode.supports_controller_mode:
            self._set_last_hvac_mode(
                self._device.mode,
                CONTROLLER_MODES.get(
                    self._device.mode.controller_mode, self.default_hvac_mode
                ),
            )
        super().after_update_callback(device)

    def _set_last_hvac_mode(self, mode: XknxClimateMode, hvac_mode: HVACMode) -> None:
        """Remember the last non-off HVAC mode.

        Without on/off address, turn_on writes it as controller mode, so only writable
        modes are kept if there are any. With on/off address, turn_on doesn't change
        the controller mode and any mode the state addresses can report is kept.
        """
        known_modes = (
            mode.controller_modes
            if not self._device.supports_on_off and mode.controller_modes
            else mode.gather_controller_modes(only_writable=False)
        )
        if (
            hvac_mode is not HVACMode.OFF
            and CONTROLLER_MODES_INV.get(hvac_mode) in known_modes
        ):
            self._last_hvac_mode = hvac_mode
'''

ADDED_DOC = '        """Store register state change callback and start device object."""\n'


def _edits(restore_method: str, after_update_new: str) -> list[tuple[str, str]]:
    """The edits of a version of this patch (the versions since 0.10.2 differ only in these two blocks)."""
    return [
        ("from typing import Any, override\n",
         "from dataclasses import asdict, dataclass\nfrom typing import Any, Self, override\n"),
        # right after ClimateEntityFeature: fits 2026.11/2026.12 (HVACAction follows) and dev (ClimateServiceArgument)
        ("    ClimateEntity,\n    ClimateEntityFeature,\n",
         "    ClimateEntity,\n    ClimateEntityFeature,\n    ClimateEntityStateAttribute,\n"),
        ("from homeassistant.core import HomeAssistant\n",
         "from homeassistant.core import HomeAssistant, State\n"),
        ("from homeassistant.helpers.typing import ConfigType\n",
         "from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity\n"
         "from homeassistant.helpers.typing import ConfigType\n"),
        ("class _KnxClimate(ClimateEntity, _KnxEntityBase):",
         EXTRA_DATA_CLASS + "class _KnxClimate(ClimateEntity, _KnxEntityBase, RestoreEntity):"),
        # before super(): the device is not registered on the bus yet, nothing received gets overwritten
        (ADDED_DOC + "        await super().async_added_to_hass()\n",
         ADDED_DOC
         + "        if (last_state := await self.async_get_last_state()) is not None:\n"
         "            last_hvac_mode = None\n"
         "            if (extra_data := await self.async_get_last_extra_data()) is not None and (\n"
         "                stored := KNXClimateExtraStoredData.from_dict(extra_data.as_dict())\n"
         "            ) is not None:\n"
         "                last_hvac_mode = stored.last_hvac_mode\n"
         "            self._restore_last_state(last_state, last_hvac_mode)\n"
         "        await super().async_added_to_hass()\n"),
        ("    @override\n    async def async_added_to_hass(self) -> None:\n" + ADDED_DOC,
         restore_method + "    @override\n    async def async_added_to_hass(self) -> None:\n" + ADDED_DOC),
        ("        await super().async_will_remove_from_hass()\n\n"
         "    @override\n    def after_update_callback(self, device: XknxDevice) -> None:\n",
         "        await super().async_will_remove_from_hass()\n\n"
         + EXTRA_DATA_PROPERTY
         + "    @override\n    def after_update_callback(self, device: XknxDevice) -> None:\n"),
        ("    def after_update_callback(self, device: XknxDevice) -> None:\n" + AFTER_UPDATE_OLD,
         "    def after_update_callback(self, device: XknxDevice) -> None:\n" + after_update_new),
    ]


EDITS = _edits(RESTORE_METHOD, AFTER_UPDATE_NEW)

# --- the version shipped in 0.10.2 (before the bot review of home-assistant/core#187417) ---
# Only used to recognise and take back that version; never written.
RESTORE_METHOD_0102 = '''    def _restore_last_state(
        self, last_state: State, last_hvac_mode: HVACMode | None
    ) -> None:
        """Restore on/off and modes until they are updated from the bus."""
        if (mode := self._device.mode) is not None and last_hvac_mode is not None:
            # the controller keeps this mode while turned off by the on/off address
            self._restore_controller_mode(mode, last_hvac_mode)
            self._set_last_hvac_mode(mode, last_hvac_mode)
        try:
            hvac_mode = HVACMode(last_state.state)
        except ValueError:  # unknown, unavailable or invalid
            return
        if self._device.supports_on_off:
            self._device.on.value = hvac_mode != HVACMode.OFF
        if mode is None:
            return
        if hvac_mode != HVACMode.OFF or not self._device.supports_on_off:
            self._restore_controller_mode(mode, hvac_mode)
        # a mode that is not writable doesn't replace the stored last hvac mode
        self._set_last_hvac_mode(mode, hvac_mode)

        # the preset_mode state attribute only exists when operation modes are writable
        # inverse of the preset_mode property: operation_mode.name.lower()
        operation_mode = HVACOperationMode.__members__.get(
            str(
                last_state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE)
            ).upper()
        )
        if operation_mode is not None and operation_mode in mode.operation_modes:
            mode.operation_mode = operation_mode

    @staticmethod
    def _restore_controller_mode(mode: XknxClimateMode, hvac_mode: HVACMode) -> None:
        """Restore the controller mode like a value received from the bus.

        hvac_mode shows any mode the state addresses can report, even if it is
        not writable.
        """
        if (
            knx_controller_mode := CONTROLLER_MODES_INV.get(hvac_mode)
        ) in mode.gather_controller_modes(only_writable=False):
            mode.controller_mode = knx_controller_mode

'''

AFTER_UPDATE_NEW_0102 = '''        """Call after device was updated."""
        if self._device.mode is not None and self._device.mode.supports_controller_mode:
            self._set_last_hvac_mode(
                self._device.mode,
                CONTROLLER_MODES.get(
                    self._device.mode.controller_mode, self.default_hvac_mode
                ),
            )
        super().after_update_callback(device)

    def _set_last_hvac_mode(self, mode: XknxClimateMode, hvac_mode: HVACMode) -> None:
        """Remember a non-off HVAC mode to be used by turn_on.

        turn_on can only set writable controller modes. Without writable controller
        modes, the last mode is only listed in hvac_modes (with an on/off address).
        """
        if hvac_mode is not HVACMode.OFF and CONTROLLER_MODES_INV.get(hvac_mode) in (
            mode.controller_modes or mode.gather_controller_modes(only_writable=False)
        ):
            self._last_hvac_mode = hvac_mode
'''

EDITS_0102 = _edits(RESTORE_METHOD_0102, AFTER_UPDATE_NEW_0102)


# --- the version shipped in 0.8.3 - 0.10.1 (before the review of home-assistant/core#187417) ---
# Only used to recognise and take back that version; never written.
PREVIOUS_RESTORE_METHOD = '''    def _restore_last_state(self, last_state: State) -> None:
        """Restore on/off and modes until they are updated from the bus."""
        try:
            hvac_mode = HVACMode(last_state.state)
        except ValueError:  # unknown, unavailable or invalid
            return
        if self._device.supports_on_off and self._device.on.value is None:
            self._device.on.value = hvac_mode != HVACMode.OFF
        if (mode := self._device.mode) is None:
            return
        # only restore modes supported by the current configuration
        # read-only modes support all values of their state addresses
        controller_modes = mode.controller_modes or mode.gather_controller_modes(
            only_writable=False
        )
        knx_controller_mode = CONTROLLER_MODES_INV.get(hvac_mode)
        if (
            knx_controller_mode is not None
            and knx_controller_mode in controller_modes
            and (hvac_mode != HVACMode.OFF or not self._device.supports_on_off)
        ):
            mode.controller_mode = knx_controller_mode
            if hvac_mode != HVACMode.OFF:
                self._last_hvac_mode = hvac_mode

        # preset_mode is only available if operation modes are writable
        # inverse of the preset_mode property: operation_mode.name.lower()
        operation_mode = HVACOperationMode.__members__.get(
            str(last_state.attributes.get(ATTR_PRESET_MODE)).upper()
        )
        if operation_mode is not None and operation_mode in mode.operation_modes:
            mode.operation_mode = operation_mode

'''

PREVIOUS_EDITS: list[tuple[str, str]] = [
    ("from homeassistant.components.climate import (\n    FAN_HIGH,",
     "from homeassistant.components.climate import (\n    ATTR_PRESET_MODE,\n    FAN_HIGH,"),
    ("from homeassistant.core import HomeAssistant\n",
     "from homeassistant.core import HomeAssistant, State\n"),
    ("from homeassistant.helpers.typing import ConfigType\n",
     "from homeassistant.helpers.restore_state import RestoreEntity\nfrom homeassistant.helpers.typing import ConfigType\n"),
    ("class _KnxClimate(ClimateEntity, _KnxEntityBase):",
     "class _KnxClimate(ClimateEntity, _KnxEntityBase, RestoreEntity):"),
    (ADDED_DOC + "        await super().async_added_to_hass()\n",
     ADDED_DOC
     + "        if (last_state := await self.async_get_last_state()) is not None:\n"
     "            self._restore_last_state(last_state)\n"
     "        await super().async_added_to_hass()\n"),
    ("    @override\n    async def async_added_to_hass(self) -> None:\n" + ADDED_DOC,
     PREVIOUS_RESTORE_METHOD + "    @override\n    async def async_added_to_hass(self) -> None:\n" + ADDED_DOC),
]

# older versions, newest first: taken back before applying the current one, and by --revert
OLDER_VERSIONS: list[list[tuple[str, str]]] = [EDITS_0102, PREVIOUS_EDITS]

KNOWN_MODES = ("", "--check", "--revert", "--status", "--orphans")


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


def revert_text(text: str, edits: list[tuple[str, str]] = EDITS) -> tuple[str | None, str]:
    """Take back exactly these edits, matched as tolerantly as when applying (reverse order).

    Returns (text, "") or (None, reason) - all or nothing."""
    if all(new in text for _, new in edits):
        out = text  # unchanged since applying: exact reverse replacement, byte-identical
        for old, new in reversed(edits):
            out = out.replace(new, old, 1)
        return out, ""
    out = text  # cosmetically drifted upstream code: as tolerant as apply_hunks
    for n, (old, new) in reversed(list(enumerate(edits))):
        head, mid_old, mid_new, tail = _anchor._split_lines(old, new)
        hit = _anchor.locate(out, head, _anchor.adapt(mid_new, out), tail)
        if not isinstance(hit, _anchor.Hit):
            return None, f"edit #{n}: {hit}"
        code = _anchor.adapt(mid_old, out)
        if code and not code.endswith("\n"):
            code += "\n"  # the span always covers whole lines, as in apply_hunks
        out = out[: hit.start] + code + out[hit.end :]
    return out, ""


def _current_method_applied(text: str) -> bool:
    """Whether the restore method of the current version is in the file (then any rest is just `partial`)."""
    method = next(e for e in EDITS if e[1].startswith(RESTORE_METHOD))
    return _anchor.hunk_state(text, list(method))[0] == _anchor.STATE_APPLIED


def unpatched_base(text: str) -> tuple[str | None, str]:
    """The text to apply the current edits to: an older version of this patch is taken back first.

    Returns (text, "") or (None, reason) when a restore method is there that is neither the current one nor a
    complete previous version - then nothing may be written."""
    if MARKER not in text or _current_method_applied(text):
        return text, ""
    base, why = _revert_older(text)
    if base is None:
        return None, f"an older or unknown version of this patch is applied and cannot be taken back ({why})"
    return base, ""


def _revert_older(text: str) -> tuple[str | None, str]:
    """Take back the first older version that comes off completely (no restore method left)."""
    why = ""
    for edits in OLDER_VERSIONS:
        base, why = revert_text(text, edits)
        if base is not None and MARKER not in base:
            return base, ""
        why = why or "marker left"
    return None, why


def plan() -> tuple[str | None, str | None, list[str], list[str]]:
    """(before, after, anchor problems, safety problems) - nothing is written here."""
    f = KNX / REL
    if not f.exists():
        return None, None, [f"{REL}: file missing"], []
    before = f.read_text(encoding="utf-8")
    base, why = unpatched_base(before)
    if base is None:
        return before, None, [f"{REL}: {why}"], []
    after, problems = _anchor.apply_hunks(base, [list(e) for e in EDITS])
    anchors = [f"{REL}: {p}" for p in problems]
    unsafe = _anchor.check_source(REL, base, after) if not problems and after != before else []
    return before, after, anchors, unsafe


def status() -> str:
    """One word, rc always 0: applied | partial | missing | anchors-missing | incompatible | file-missing."""
    f = KNX / REL
    if not f.exists():
        return "file-missing"
    t = f.read_text(encoding="utf-8")
    states = [_anchor.hunk_state(t, list(e))[0] for e in EDITS]
    if all(st == _anchor.STATE_APPLIED for st in states):
        return "applied"
    if MARKER in t or _anchor.STATE_APPLIED in states:
        return "partial"  # also an older version of this patch: applying replaces it
    if _anchor.STATE_GONE in states:
        return "anchors-missing"
    _b, _a, anchors, unsafe = plan()
    if anchors:
        return "anchors-missing"
    return "incompatible" if unsafe else "missing"


def main() -> int:
    if MODE not in KNOWN_MODES:
        print(f"unknown mode: {MODE}  (allowed: {' '.join(m or '<empty>=apply' for m in KNOWN_MODES)})")
        return 1
    f = KNX / REL
    if MODE == "--status":
        print(status())
        return 0
    if MODE == "--orphans":
        bak = Path(str(f) + SUFFIX)
        print(f"  ORPHAN: {REL}{SUFFIX}" if bak.exists() and not f.exists() else "no orphaned backups")
        return 0
    if MODE == "--revert":
        if not f.exists():
            print(f"  missing: {f}")
            return 2
        t = f.read_text(encoding="utf-8")
        if MARKER not in t:
            print(f"  ~ {REL}: patch not applied")
            return 0
        reverted, why = revert_text(t)
        if reverted is None:  # perhaps an older version
            reverted, _why = _revert_older(t)
        if reverted is None:
            print(f"  ~ {REL}: edits no longer as applied ({why}) - NOT reverted")
            return 2
        unsafe = _anchor.check_source(REL, t, reverted)
        if unsafe:
            print(f"  ~ {REL}: reverted code would not be consistent - NOT reverted:")
            for line in unsafe:
                print(f"      {line}")
            return 3
        _atomic_write(f, reverted)
        print(f"  reverted: {REL} (only these edits) - restart Home Assistant.")
        return 0
    before, after, anchors, unsafe = plan()
    if anchors:
        print("  ANCHORS MISSING - nothing written:")
        for line in anchors:
            print(f"      {line}")
        return 2
    if unsafe:
        print("  INCOMPATIBLE - the place matches, the patch code no longer does; nothing written:")
        for line in unsafe:
            print(f"      {line}")
        return 3
    if after == before:
        print(f"  ~ {REL}: already patched")
        return 0
    base, _why = unpatched_base(before)
    upgrade = base != before
    print(f"  ok {REL}: anchors found, check passed" + (" (replaces the previous version)" if upgrade else ""))
    if MODE == "--check":
        print("--check: nothing written")
        return 0
    bak = Path(str(f) + SUFFIX)
    if upgrade:
        bak.write_text(base, encoding="utf-8")  # the backup holds the unpatched file, not the previous version
    else:
        shutil.copy(f, bak)
    _atomic_write(f, after)
    print(f"  + {REL} (backup: {REL}{SUFFIX})")
    ok, msg = _anchor.import_probe(ROOT, [REL])
    print(f"  {msg}")
    if ok is False:
        _atomic_write(f, before)
        print("INCOMPATIBLE - original restored, no restart needed.")
        return 3
    print("done - restart Home Assistant.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
