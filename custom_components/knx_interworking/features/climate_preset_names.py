"""Own names for the KNX climate operation modes — via file patch.

Why
---
KNX names its four operation modes Comfort, Standby, Economy and Building protection. Installations often
use them differently: a user's "Standby" is the daytime setback, "Economy" is the night setback. Home
Assistant shows the KNX names, and they cannot be renamed per entity. This feature writes the names you
choose into the KNX integration's translation files. Only the displayed text changes; the preset values
(``comfort``, ``standby``, ``economy``, ``building_protection``) stay the same, so automations, scripts
and services keep working.

Why a file patch
----------------
The names come from the KNX integration's translations, loaded once at startup. There is no supported way
to override another integration's translation from outside.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.helpers import selector

from ._file_patch import FilePatchFeature

CONF_PRESET_NAMES: dict[str, str] = {
    "comfort": "preset_name_comfort",
    "standby": "preset_name_standby",
    "economy": "preset_name_economy",
    "building_protection": "preset_name_building_protection",
}


class ClimatePresetNamesPatch(FilePatchFeature):
    """Keep the preset-name patch applied with the configured names."""

    key = "patch_climate_preset_names"
    script_name = "knx_preset_names_patch.py"
    title = "Climate preset names"
    revert_note = "After the next restart, KNX climate entities show the original operation mode names again."

    @classmethod
    def options_schema(cls, options: Mapping[str, Any]) -> dict[Any, Any]:
        """The shared file-patch switch plus one name per operation mode (empty = keep the shipped name)."""
        fields = dict(super().options_schema(options))
        for opt in CONF_PRESET_NAMES.values():
            fields[vol.Optional(opt, default=options.get(opt, ""))] = selector.TextSelector()
        return fields

    def _names(self) -> dict[str, str]:
        opts = self.entry.options
        return {p: str(opts.get(o, "")).strip() for p, o in CONF_PRESET_NAMES.items() if str(opts.get(o, "")).strip()}

    async def _run(self, *args: str, timeout: float = 60.0) -> tuple[int, str]:
        """Pass the configured names to the script on every call (status compares against them)."""
        names = json.dumps(self._names(), ensure_ascii=False)
        return await super()._run(*args, f"--names={names}", timeout=timeout)
