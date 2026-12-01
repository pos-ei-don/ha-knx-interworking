#!/usr/bin/env python3
"""KNX climate: optionaler Diagnose-Statustext (DPT 16.x) als Attribut `status_text`.

Anker-basiert und damit versionsunabhaengig — laeuft sowohl auf einem core-Klon als
auch auf der installierten Instanz im HA-Container (/usr/src/homeassistant).

    python3 apply_patch.py <ROOT> [--check|--revert|--status|--orphans]

    ROOT = Verzeichnis, das `homeassistant/components/knx/` enthaelt.
    --check   nur Anker pruefen, nichts schreiben
    --revert  Backups (.knxstatus.bak) zurueckspielen

Design: zweites xknx-Device (xknx.devices.Sensor, value_type latin_1 = DPT 16.001),
angemeldet wie das bestehende ClimateMode-Sub-Device. Kein xknx-Patch noetig.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _anchor  # noqa: E402  (tolerante Anker + Sicherheitspruefung, s. dort)

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
MODE = next((a for a in sys.argv[2:] if a.startswith("--")), "")
KNX = ROOT / "homeassistant" / "components" / "knx"
SUFFIX = ".knxstatus.bak"

EDITS: dict[str, tuple[str, list]] = {}

EDITS["storage/const.py"] = ("CONF_GA_STATUS_TEXT", [(
    'CONF_GA_HUMIDITY_CURRENT: Final = "ga_humidity_current"',
    'CONF_GA_HUMIDITY_CURRENT: Final = "ga_humidity_current"\n'
    'CONF_GA_STATUS_TEXT: Final = "ga_status_text"',
)])

# Ab HA 2026.11 ist die UI-Konfiguration typisiert (Dataclass `ClimateKnxConfig`, Feldname =
# Speicher-Schluessel). Jede Stelle hat deshalb zwei Fassungen; `requires` waehlt die passende,
# eine 2026.11-Fassung mit old == new ist ein bewusstes "hier nichts zu tun".
_V2611_SCHEMA = "class ClimateKnxConfig:"
_V2610_SCHEMA = "CONF_GA_HUMIDITY_CURRENT"

EDITS["storage/entity_store_schema.py"] = ("ga_status_text", [
    [
        {"requires": [_V2610_SCHEMA],
         "old": "    CONF_GA_SETPOINT_SHIFT,\n",
         "new": "    CONF_GA_SETPOINT_SHIFT,\n    CONF_GA_STATUS_TEXT,\n"},
        {"requires": [_V2611_SCHEMA], "old": "class ClimateKnxConfig:\n", "new": "class ClimateKnxConfig:\n"},
    ],
    # HA 2026.9.x migrated this file from `voluptuous as vol` to `import probatio`
    # (frenck, drop-in compatible) — anchor and inserted selector use probatio.*
    [
        {"requires": [_V2610_SCHEMA],
         "old": """        probatio.Optional(CONF_GA_HUMIDITY_CURRENT): GASelector(
            write=False, valid_dpt="9.007"
        ),""",
         "new": """        probatio.Optional(CONF_GA_HUMIDITY_CURRENT): GASelector(
            write=False, valid_dpt="9.007"
        ),
        probatio.Optional(CONF_GA_STATUS_TEXT): GASelector(
            write=False,
            state_required=True,
            passive=False,
            valid_dpt=("16.000", "16.001"),
        ),"""},
        # HA 2026.12: die Felder tragen zusaetzlich `dpa_state` (KNX-Funktionsbloecke). Diese Fassung muss VOR der
        # 2026.11-Fassung stehen: deren toleranter Anker trifft in 2026.12 sonst `ga_humidity` in WeatherKnxConfig
        # (gleiches Ende) und fuegt das Feld in die falsche Klasse ein (gefunden 2026-12-01 mit der Core-Testsuite).
        {"requires": [_V2611_SCHEMA, "dpa.FB337.HUM_REL_ROOM"],
         "old": """    ga_humidity_current: Annotated[
        GroupAddressConfig | None,
        ga(write=False, valid_dpt="9.007", dpa_state=[dpa.FB337.HUM_REL_ROOM]),
    ] = None""",
         "new": """    ga_humidity_current: Annotated[
        GroupAddressConfig | None,
        ga(write=False, valid_dpt="9.007", dpa_state=[dpa.FB337.HUM_REL_ROOM]),
    ] = None
    ga_status_text: Annotated[
        GroupAddressConfig | None,
        ga(
            write=False,
            state_required=True,
            passive=False,
            valid_dpt=("16.000", "16.001"),
        ),
    ] = None"""},
        {"requires": [_V2611_SCHEMA],
         "old": """    ga_humidity_current: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.007")
    ] = None""",
         "new": """    ga_humidity_current: Annotated[
        GroupAddressConfig | None, ga(write=False, valid_dpt="9.007")
    ] = None
    ga_status_text: Annotated[
        GroupAddressConfig | None,
        ga(
            write=False,
            state_required=True,
            passive=False,
            valid_dpt=("16.000", "16.001"),
        ),
    ] = None"""},
    ],
])

EDITS["schema.py"] = ("CONF_STATUS_TEXT_STATE_ADDRESS", [
    ('    CONF_HUMIDITY_STATE_ADDRESS = "humidity_state_address"',
     '    CONF_HUMIDITY_STATE_ADDRESS = "humidity_state_address"\n'
     '    CONF_STATUS_TEXT_STATE_ADDRESS = "status_text_state_address"\n'
     '    CONF_STATUS_TEXT_TYPE = "status_text_type"'),
    ("                vol.Optional(CONF_HUMIDITY_STATE_ADDRESS): ga_list_validator,\n",
     "                vol.Optional(CONF_HUMIDITY_STATE_ADDRESS): ga_list_validator,\n"
     "                vol.Optional(CONF_STATUS_TEXT_STATE_ADDRESS): ga_list_validator,\n"
     '                vol.Optional(CONF_STATUS_TEXT_TYPE, default="latin_1"): vol.In(\n'
     '                    ("string", "latin_1")\n'
     "                ),\n"),
])

_HELPER_2611 = 'def _create_status_text(\n    xknx: XKNX, name: str, group_address_state: Any, value_type: str\n) -> XknxSensor:\n    """Return a KNX Sensor device for the climate\'s diagnostic status text.\n\n    A separate xknx device, handled like the ClimateMode sub-device: registered in\n    async_added_to_hass and added to xknx.devices there.\n    """\n    return XknxSensor(\n        xknx,\n        name=f"{name} Status Text",\n        group_address_state=group_address_state,\n        always_callback=True,\n        value_type=value_type,\n    )\n\n\n' + (
    "def _create_climate_ui(\n    xknx: XKNX, conf: ClimateKnxConfig, name: str | None\n) -> XknxClimate:"
)

EDITS["climate.py"] = ("ATTR_STATUS_TEXT", [
    ("""from xknx.devices import (
    Climate as XknxClimate,
    ClimateMode as XknxClimateMode,
    Device as XknxDevice,
)""",
     """from xknx.devices import (
    Climate as XknxClimate,
    ClimateMode as XknxClimateMode,
    Device as XknxDevice,
    Sensor as XknxSensor,
)"""),
    [
        {"requires": ["conf: ConfigExtractor"],
         "old": "    CONF_GA_SETPOINT_SHIFT,\n",
         "new": "    CONF_GA_SETPOINT_SHIFT,\n    CONF_GA_STATUS_TEXT,\n"},
        {"requires": ["conf: ClimateKnxConfig"],
         "old": "    ClimateKnxConfig,\n    ClimateSetpointShift,\n",
         "new": "    ClimateKnxConfig,\n    ClimateSetpointShift,\n"},
    ],
    ('ATTR_COMMAND_VALUE = "command_value"',
     'ATTR_COMMAND_VALUE = "command_value"\nATTR_STATUS_TEXT = "status_text"'),
    [
        {"requires": ["conf: ClimateKnxConfig"],
         "old": "def _create_climate_ui(\n    xknx: XKNX, conf: ClimateKnxConfig, name: str | None\n) -> XknxClimate:",
         "new": _HELPER_2611},
        {"requires": ["conf: ConfigExtractor"],
         "old": "def _create_climate_ui(xknx: XKNX, conf: ConfigExtractor, name: str) -> XknxClimate:",
         "new": '''def _create_status_text(
    xknx: XKNX, name: str, group_address_state: Any, value_type: str
) -> XknxSensor:
    """Return a KNX Sensor device for the climate's diagnostic status text.

    A separate xknx device, handled like the ClimateMode sub-device: registered in
    async_added_to_hass and added to xknx.devices there.
    """
    return XknxSensor(
        xknx,
        name=f"{name} Status Text",
        group_address_state=group_address_state,
        always_callback=True,
        value_type=value_type,
    )


def _create_climate_ui(xknx: XKNX, conf: ConfigExtractor, name: str) -> XknxClimate:'''},
    ],
    [
        ("""    _device: XknxClimate
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_translation_key = "knx_climate\"""",
         """    _device: XknxClimate
    _status_text: XknxSensor | None = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_translation_key = "knx_climate\""""),
        # 2026.11: native_temperature_unit
        ("""    _device: XknxClimate
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_translation_key = "knx_climate\"""",
         """    _device: XknxClimate
    _status_text: XknxSensor | None = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_translation_key = "knx_climate\""""),
    ],
    ("""        if self._device.command_value.initialized:
            attr[ATTR_COMMAND_VALUE] = self._device.command_value.value
        return attr""",
     """        if self._device.command_value.initialized:
            attr[ATTR_COMMAND_VALUE] = self._device.command_value.value
        if self._status_text is not None and (
            status_text := self._status_text.resolve_state()
        ) is not None:
            attr[ATTR_STATUS_TEXT] = status_text
        return attr"""),
    ("""        if self._device.mode is not None:
            self._device.mode.register_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_add(self._device.mode)""",
     """        if self._device.mode is not None:
            self._device.mode.register_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_add(self._device.mode)
        if self._status_text is not None:
            self._status_text.register_device_updated_cb(self.after_update_callback)
            self._status_text.xknx.devices.async_add(self._status_text)"""),
    ("""        if self._device.mode is not None:
            self._device.mode.unregister_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_remove(self._device.mode)""",
     """        if self._device.mode is not None:
            self._device.mode.unregister_device_updated_cb(self.after_update_callback)
            self._device.mode.xknx.devices.async_remove(self._device.mode)
        if self._status_text is not None:
            self._status_text.unregister_device_updated_cb(self.after_update_callback)
            self._status_text.xknx.devices.async_remove(self._status_text)"""),
    # YAML-Konstruktor
    ("""        fan_zero_mode: str = config[ClimateConf.FAN_ZERO_MODE]
        self._init_from_device_config(""",
     """        fan_zero_mode: str = config[ClimateConf.FAN_ZERO_MODE]
        if status_text_ga := config.get(ClimateSchema.CONF_STATUS_TEXT_STATE_ADDRESS):
            self._status_text = _create_status_text(
                knx_module.xknx,
                name=config[CONF_NAME],
                group_address_state=status_text_ga,
                value_type=config[ClimateSchema.CONF_STATUS_TEXT_TYPE],
            )
        self._init_from_device_config("""),
    # UI-Konstruktor -- get_state_and_passive() liefert [None] (truthy!), daher get_state.
    # Zwei Fassungen: ab HA 2026.10 bekommt die UI-Entity ein typisiertes
    # KnxEntityData (config.entity.xknx_name), vorher ein dict. Beide Anker sind
    # identisch - welche Fassung passt, entscheidet `requires`.
    [
        {
            # 2026.11: typisierte Konfiguration, Gruppenadresse als GroupAddressConfig
            "requires": ["knx_conf.fan_zero_mode"],
            "old": """        fan_zero_mode = knx_conf.fan_zero_mode
        self._init_from_device_config(""",
            "new": """        fan_zero_mode = knx_conf.fan_zero_mode
        if (
            status_text_conf := knx_conf.ga_status_text
        ) is not None and status_text_conf.state is not None:
            self._status_text = _create_status_text(
                knx_module.xknx,
                name=config.entity.name or unique_id,
                group_address_state=status_text_conf.state,
                value_type=(
                    "string" if status_text_conf.dpt == "16.000" else "latin_1"
                ),
            )
        self._init_from_device_config(""",
        },
        {
            "requires": ["config.entity.xknx_name"],
            "old": """        fan_zero_mode = knx_conf.get(ClimateConf.FAN_ZERO_MODE)
        self._init_from_device_config(""",
            "new": """        fan_zero_mode = knx_conf.get(ClimateConf.FAN_ZERO_MODE)
        if (status_text_ga := knx_conf.get_state(CONF_GA_STATUS_TEXT)) is not None:
            self._status_text = _create_status_text(
                knx_module.xknx,
                name=config.entity.xknx_name,
                group_address_state=status_text_ga,
                value_type=(
                    "string"
                    if knx_conf.get_dpt(CONF_GA_STATUS_TEXT) == "16.000"
                    else "latin_1"
                ),
            )
        self._init_from_device_config(""",
        },
        {
            "requires": ["config[CONF_ENTITY][CONF_NAME]"],
            "old": """        fan_zero_mode = knx_conf.get(ClimateConf.FAN_ZERO_MODE)
        self._init_from_device_config(""",
            "new": """        fan_zero_mode = knx_conf.get(ClimateConf.FAN_ZERO_MODE)
        if (status_text_ga := knx_conf.get_state(CONF_GA_STATUS_TEXT)) is not None:
            self._status_text = _create_status_text(
                knx_module.xknx,
                name=config[CONF_ENTITY][CONF_NAME],
                group_address_state=status_text_ga,
                value_type=(
                    "string"
                    if knx_conf.get_dpt(CONF_GA_STATUS_TEXT) == "16.000"
                    else "latin_1"
                ),
            )
        self._init_from_device_config(""",
        },
    ],
])



# --- 5) Uebersetzungen -------------------------------------------------------
# strings.json ist die Quelle (fuer den PR), translations/*.json ist das, was das
# Frontend tatsaechlich ausliefert (im Container generiert vorhanden, im core-Klon
# nicht). Ohne Label humanisiert das KNX-Panel den Schluessel selbst.
LABEL = {
    "label": "Status text",
    "description": (
        "Diagnostic status text reported by the actuator (DPT 16.001), exposed as "
        "the `status_text` state attribute. Added by the KNX Interworking integration "
        "(remove that integration to revert this field)."
    ),
}

LABEL_DE = {
    "label": "Statustext",
    "description": (
        "Diagnose-Statustext des Aktors (DPT 16.001), verfügbar als Status-Attribut "
        "`status_text`. Hinzugefügt von der Integration KNX Interworking "
        "(zum Entfernen die Integration deinstallieren)."
    ),
}


def _atomic_write(path: Path, text: str) -> None:
    """Write via a temp file + atomic rename, so a crash mid-write can never
    leave a truncated core file behind (and concurrent writers can't interleave)."""
    tmp = path.with_name(path.name + ".knxstatus.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def patch_json(path: Path, label: dict = LABEL) -> None:
    import collections
    import json as _json

    if not path.exists():
        print(f"  ~ {path.name}: nicht vorhanden (uebersprungen)")
        return
    d = _json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=collections.OrderedDict)
    try:
        knx = d["config_panel"]["entities"]["create"]["climate"]["knx"]
    except KeyError:
        print(f"  ~ {path.name}: config_panel-Struktur fehlt (uebersprungen)")
        return
    if "ga_status_text" in knx:
        print(f"  ~ {path.name}: Label schon vorhanden")
        return
    knx["ga_status_text"] = label
    d["config_panel"]["entities"]["create"]["climate"]["knx"] = collections.OrderedDict(
        sorted(knx.items())
    )
    shutil.copy(path, path.with_suffix(path.suffix + SUFFIX))
    _atomic_write(path, _json.dumps(d, ensure_ascii=False, indent=2) + "\n")
    print(f"  + {path.name} (Label ergaenzt)")


KNOWN_MODES = ("", "--check", "--revert", "--status", "--orphans")


def plan() -> tuple[list[tuple[Path, str, str, str]], list[str], list[str]]:
    """Gepatchten Text je Datei im Speicher erzeugen.

    Liefert (aenderungen, anker_probleme, sicherheits_probleme). Geschrieben wird
    hier nichts - status(), --check und Apply benutzen dieselbe Rechnung.
    """
    changes, anchors, unsafe = [], [], []
    for rel, (_marker, hunks) in EDITS.items():
        f = KNX / rel
        if not f.exists():
            anchors.append(f"{rel}: Datei fehlt")
            continue
        before = f.read_text(encoding="utf-8")
        after, problems = _anchor.apply_hunks(before, hunks)
        anchors += [f"{rel}: {p}" for p in problems]
        if not problems and after != before:
            unsafe += _anchor.check_source(rel, before, after)
            changes.append((f, rel, before, after))
    return changes, anchors, unsafe


def status() -> str:
    """Zustand des Patches in ROOT als ein Wort. rc immer 0.

    applied | partial | missing | anchors-missing | incompatible | file-missing

    Verglichen wird gegen den Ersetzungstext (tolerant, s. _anchor.py), nicht
    gegen den Marker - eine veraltete Patch-Variante meldet dadurch `partial`
    statt falsch `applied`. `incompatible`: die Stelle ist gefunden, der Code
    passt aber nicht mehr dazu (Sicherheitspruefung). Geprueft werden nur die
    Code-Dateien; strings.json/translations bleiben aussen vor, weil sie ohne
    gepatchte Quelle definitionsgemaess keine Luecke zeigen und den Status sonst
    zu optimistisch machen wuerden.
    """
    done = gone = total = 0
    for rel, (_marker, hunks) in EDITS.items():
        f = KNX / rel
        if not f.exists():
            return "file-missing"
        t = f.read_text(encoding="utf-8")
        total += 1
        states = [_anchor.hunk_state(t, h)[0] for h in hunks]
        if all(st == _anchor.STATE_APPLIED for st in states):
            done += 1
        elif _anchor.STATE_GONE in states:
            gone += 1
    if done == total:
        return "applied"
    if done:
        return "partial"
    if gone:
        return "anchors-missing"
    _changes, anchors, unsafe = plan()
    if anchors:
        return "anchors-missing"
    return "incompatible" if unsafe else "missing"


def orphans() -> list[str]:
    """Backups, deren Datei der Patch nicht mehr anfasst."""
    known = set(EDITS) | {"strings.json", "translations/en.json", "translations/de.json"}
    return sorted(
        str(b.relative_to(KNX))[: -len(SUFFIX)]
        for b in KNX.rglob("*" + SUFFIX)
        if str(b.relative_to(KNX))[: -len(SUFFIX)] not in known
    )


def main() -> int:
    if MODE not in KNOWN_MODES:
        # Ohne diese Pruefung fiel JEDES unbekannte Flag in den Apply-Pfad.
        print(f"unbekannter Modus: {MODE}  (erlaubt: {' '.join(m or '<leer>=apply' for m in KNOWN_MODES)})")
        return 1

    if MODE == "--status":
        print(status())
        return 0

    if MODE == "--orphans":
        found = orphans()
        for rel in found:
            print(f"  WAISE: {rel}{SUFFIX}")
        if not found:
            print("keine verwaisten Backups")
        return 1 if found else 0

    if MODE == "--revert":
        markers = {rel: m for rel, (m, _) in EDITS.items()}
        for rel in list(EDITS) + ["strings.json", "translations/en.json", "translations/de.json"]:
            bak = KNX / (rel + SUFFIX)
            cur = KNX / rel
            if not bak.exists():
                print(f"  kein Backup: {rel}")
                continue
            # Only restore if the current file is still in OUR patched state. If a
            # core update changed it (our marker gone), restoring the stale backup
            # would put old code over new — skip and warn instead.
            sig = markers.get(rel, "ga_status_text")
            if cur.exists() and sig not in cur.read_text(encoding="utf-8"):
                print(f"  ~ {rel}: nicht mehr unser Patch (Marker fehlt) — NICHT zurueckgespielt")
                continue
            shutil.copy(bak, cur)
            print(f"  zurueckgespielt: {rel}")
        return 0

    changes, anchors, unsafe = plan()
    if anchors:
        print("  ANKER FEHLEN — nichts geschrieben:")
        for line in anchors:
            print(f"      {line}")
        return 2
    if unsafe:
        print("  INKOMPATIBEL — die Stelle passt, der Patch-Code aber nicht mehr; nichts geschrieben:")
        for line in unsafe:
            print(f"      {line}")
        return 3
    for _f, rel, _before, _after in changes:
        print(f"  ok {rel}: Anker gefunden, Pruefung bestanden")
    if not changes:
        print("  ~ alle Dateien bereits gepatcht")

    if MODE == "--check":
        print("--check: nichts geschrieben")
        return 0

    for f, rel, _before, after in changes:
        shutil.copy(f, KNX / (rel + SUFFIX))
        _atomic_write(f, after)
        print(f"  + {rel} (Backup: {rel}{SUFFIX})")
    ok, msg = _anchor.import_probe(ROOT, [rel for _f, rel, _b, _a in changes])
    print(f"  {msg}")
    if ok is False:
        for f, rel, before, _after in changes:
            _atomic_write(f, before)
            print(f"  zurueckgenommen: {rel}")
        print("INKOMPATIBEL — Originale wiederhergestellt, kein Neustart noetig.")
        return 3
    patch_json(KNX / "strings.json")
    patch_json(KNX / "translations" / "en.json")
    patch_json(KNX / "translations" / "de.json", LABEL_DE)
    print("fertig — HA-Neustart noetig.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
