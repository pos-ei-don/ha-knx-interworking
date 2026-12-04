"""Read-only LLM API: lets an assistant ask what this integration is doing.

Registered once per config entry as the LLM API ``knx_interworking``. Home
Assistant 2026.12 and newer also serve every registered LLM API as its own MCP
endpoint, ``/api/mcp/knx_interworking``, so an MCP client can use these tools
directly. Where Home Assistant knows ``requires_admin`` (2026.11 on) the API is
for admin users only; older versions do not have the field and get the API
without it.

Every tool only reads what the integration already knows. None of them sends a
telegram, writes a file, starts a patch status check or rescans anything — a
question from an assistant must never change the installation or put load on
it. The ``run_check`` action is the way to rescan.

Compatibility: the LLM helper changed between the Home Assistant versions this
integration supports. Tool parameters are plain ``voluptuous`` schemas — from
2026.10 on Home Assistant aliases ``voluptuous`` to probatio, which its tool
serialiser expects, so the same code fits every version. ``ToolResult``,
``ToolAnnotations`` and ``Tool.integration`` exist from 2026.10 on and are only
used where present, so registering never fails on an older version.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, fields
from datetime import datetime
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import llm, translation
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .const import CONF_FEATURES, CONF_PATCH_AUTO_RESTORE, DOMAIN, FeatureState, Risk
from .features._file_patch import (
    STATE_ANCHORS_GONE,
    STATE_APPLIED,
    STATE_FILE_MISSING,
    STATE_INCOMPATIBLE,
    STATE_MISSING,
    STATE_PARTIAL,
    FilePatchFeature,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .features import Feature, FeatureManager

_LOGGER = logging.getLogger(__name__)

API_ID = DOMAIN
API_NAME = "KNX Interworking"

API_PROMPT = (
    "Read-only diagnostics of the KNX Interworking integration (a companion to the "
    "KNX integration). kiw_patches: which Home Assistant core patches are applied. "
    "kiw_diagnose: group address conflicts, undecodable telegrams, ETS project check, "
    "reserved bits, season bit. kiw_ventile: valves (position 0 % = closed, 100 % = open). "
    "kiw_merkmale: every feature with its risk class, on/off, state and options, and safe mode. "
    "These tools cannot change anything. Times are local."
)

# Short names of the diagnostics, as in the run_check action, plus the two interworking features whose counters
# are diagnostic as well.
DIAGNOSTICS: dict[str, str] = {
    "decode_errors": "diag_decode_errors",
    "dpt_conflicts": "diag_dpt_conflicts",
    "duplicate_writers": "diag_duplicate_writers",
    "project_check": "diag_project_check",
    "reserved_bits": "reserved_bit_masking",
    "season_bit": "season_bit",
}

# Diagnostics that scan once when switched on (the result is as old as the scan); the others collect live.
_SCANS = {"dpt_conflicts", "duplicate_writers", "project_check"}

# Counters from extra_state() that make up the one-line summary per diagnostic.
_SUMMARY_FIELDS: dict[str, tuple[str, ...]] = {
    "decode_errors": ("decode_errors_total", "decode_error_addresses"),
    "dpt_conflicts": ("dpt_conflicts_count",),
    "duplicate_writers": ("duplicate_writer_count",),
    "project_check": ("project_read_addresses", "project_unanswerable_count", "project_unknown_count"),
    "reserved_bits": ("masked_telegrams",),
    "season_bit": ("season_sent", "season_last_sent", "season_target", "season_source"),
}

# Patch script word -> group in the answer.
_PATCH_GROUPS = {
    STATE_APPLIED: "applied",
    STATE_PARTIAL: "partial",
    STATE_MISSING: "missing",
    STATE_ANCHORS_GONE: "not_applicable",
    STATE_INCOMPATIBLE: "not_applicable",
    STATE_FILE_MISSING: "not_applicable",
}

# Risk classes, for the answer of kiw_merkmale (what switching a feature on means).
RISK_CLASSES: dict[str, str] = {
    Risk.READ_ONLY.value: "only reads; changes nothing",
    Risk.BEHAVIOUR.value: "changes how Home Assistant behaves",
    Risk.RUNTIME_PATCH.value: "changes Home Assistant code in memory while it runs (gone after a restart)",
    Risk.BUS_WRITE.value: "sends telegrams on the KNX bus itself",
    Risk.FILE_PATCH.value: "changes Home Assistant core files (in effect after a restart)",
}

# Option values that must never reach an assistant. No feature has one today; the guard is for the next one.
_SECRET_OPTION = re.compile(r"pass(word|wd|phrase)|secret|token|api_?key|private_?key|credential", re.IGNORECASE)
REDACTED = "<redacted>"

# HA 2026.11+: llm.API.requires_admin. Older versions do not have the field, and passing it would fail there.
SUPPORTS_REQUIRES_ADMIN = any(f.name == "requires_admin" for f in fields(llm.API))

# A valve whose status address has been silent this long gets a hint (the actuator normally reports on change only,
# so this is a hint, not an error).
VALVE_STATUS_HINT_HOURS = 24


def _local(value: Any) -> Any:
    """ISO timestamp in local time (seconds), recursively for dicts and lists."""
    if isinstance(value, datetime):
        return dt_util.as_local(value).isoformat(timespec="seconds")
    if isinstance(value, dict):
        return {str(k): _local(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_local(v) for v in value]
    return value


def _age_minutes(value: datetime | None) -> int | None:
    if value is None:
        return None
    return int((dt_util.now() - value).total_seconds() // 60)


class KiwTool(llm.Tool):
    """One read-only tool: name, description, optional parameters, handler."""

    def __init__(self, name: str, description: str, handler: Any, parameters: dict | None = None) -> None:
        self.name = name
        self.description = description
        self.integration = DOMAIN  # HA 2026.10+: tools name their integration (warning otherwise)
        if parameters:
            self.parameters = vol.Schema(parameters)
        if hasattr(llm, "ToolAnnotations"):
            # HA 2026.10+: MCP clients and the read-only MCP mode rely on this.
            self.annotations = llm.ToolAnnotations(
                read_only=True, destructive=False, idempotent=True, open_world=False
            )
        self._handler = handler

    async def async_call(
        self, hass: HomeAssistant, tool_input: llm.ToolInput, llm_context: llm.LLMContext
    ) -> Any:
        """Validate the arguments, run the handler; errors come back as data, not exceptions."""
        error = False
        try:
            args = dict(tool_input.tool_args or {})
            # Unknown arguments are ignored rather than failing the call (models like to add some).
            known = {str(getattr(k, "schema", k)) for k in getattr(self.parameters, "schema", {}) or {}}
            args = self.parameters({k: v for k, v in args.items() if k in known})
            data = await self._handler(hass, args)
        except Exception as err:  # the model should be able to say what went wrong
            if not type(err).__name__.endswith("Invalid"):
                _LOGGER.exception("LLM tool %s failed", self.name)
            data, error = {"error": f"{type(err).__name__}: {err}"}, True
        data = _local(data)
        if hasattr(llm, "ToolResult"):  # HA 2026.10+; a plain dict is deprecated there
            return llm.ToolResult(data=data, error=error)
        return data


@dataclass(slots=True, kw_only=True)
class KnxInterworkingAPI(llm.API):
    """The registered API. Only read-only tools, for every caller."""

    entry: ConfigEntry

    async def async_get_api_instance(self, llm_context: llm.LLMContext) -> llm.APIInstance:
        return llm.APIInstance(
            api=self,
            api_prompt=API_PROMPT,
            llm_context=llm_context,
            tools=tools(self.entry),
        )


@callback
def async_register(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register the API for this entry and unregister it on unload. Never raises.

    The API is an extra: if registering fails (another integration took the id, or the LLM helper changed shape),
    the integration still loads and says so in the log.
    """
    try:
        unregister = llm.async_register_api(hass, build_api(hass, entry))
    except Exception:
        _LOGGER.exception("Could not register the read-only LLM API '%s' — the integration works without it", API_ID)
        return
    entry.async_on_unload(unregister)


def build_api(hass: HomeAssistant, entry: ConfigEntry, *, admin_field: bool | None = None) -> KnxInterworkingAPI:
    """The API object: admin users only where Home Assistant knows ``requires_admin``, without the field elsewhere."""
    if admin_field is None:
        admin_field = SUPPORTS_REQUIRES_ADMIN
    extra: dict[str, Any] = {"requires_admin": True} if admin_field else {}
    return KnxInterworkingAPI(hass=hass, id=API_ID, name=API_NAME, entry=entry, **extra)


def tools(entry: ConfigEntry) -> list[llm.Tool]:
    """The four tools, bound to the entry."""

    async def patches(hass: HomeAssistant, args: dict) -> dict:
        return await report_patches(hass, entry)

    async def diagnose(hass: HomeAssistant, args: dict) -> dict:
        return report_diagnostics(hass, entry, args.get("check"))

    async def valves(hass: HomeAssistant, args: dict) -> dict:
        return report_valves(hass, entry)

    async def features(hass: HomeAssistant, args: dict) -> dict:
        return await report_features(hass, entry)

    return [
        KiwTool(
            "kiw_patches",
            "Home Assistant core patches managed by KNX Interworking: per patch whether it is applied, partial, "
            "missing, not applicable or disabled, with the reason when it is not applied, whether a restart is "
            "pending, and the time of the last status check. Also the integration and Home Assistant versions.",
            patches,
        ),
        KiwTool(
            "kiw_diagnose",
            "Diagnostics of KNX Interworking at a glance: undecodable telegrams, group addresses with conflicting "
            "datapoint types or several writers, ETS project check, reserved-bit masking, season bit. Without "
            "'check' a summary of all; with 'check' the findings of that one diagnostic (lists may be truncated).",
            diagnose,
            {vol.Optional("check"): vol.In(list(DIAGNOSTICS))},
        ),
        KiwTool(
            "kiw_ventile",
            "Valves of KNX Interworking: position and target in percent (0 = closed, 100 = open), whether moving, "
            "where the position comes from (status address, travel-time estimate, restored), last change, "
            "invert setting, group addresses and travel times.",
            valves,
        ),
        KiwTool(
            "kiw_merkmale",
            "All features of KNX Interworking in the order of the options dialog: category, risk class (what "
            "switching it on means), on or off (and whether safe mode forces it off), current state with its "
            "detail, open repair issues, and the feature's own options. Also safe mode and patch_auto_restore. "
            "Reports the stored state only; nothing is checked or rescanned.",
            features,
        ),
    ]


# --- reports (plain functions, so they can be tested without the LLM plumbing) ---------------------------------
def _manager(entry: ConfigEntry) -> FeatureManager | None:
    return getattr(entry, "runtime_data", None)


def _not_set_up() -> dict[str, Any]:
    return {"error": "KNX Interworking is not set up (or still starting)."}


def _issues_for(hass: HomeAssistant, entry: ConfigEntry, key: str) -> list[str]:
    """Open repair issues of a feature (translation key), e.g. feature_blocked or patch_restart_required."""
    registry = ir.async_get(hass)
    found = []
    for suffix in ("", "_restart", "_conflict"):
        issue = registry.async_get_issue(DOMAIN, f"{entry.entry_id}_{key}{suffix}")
        if issue is not None and issue.active:
            found.append(issue.translation_key or issue.issue_id)
    return found


async def report_patches(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Patch state as last checked by the integration. Never runs a status check itself."""
    manager = _manager(entry)
    if manager is None:
        return _not_set_up()
    integration = await async_get_integration(hass, DOMAIN)
    rows: list[dict[str, Any]] = []
    for key, feature in manager.features.items():
        if not isinstance(feature, FilePatchFeature):
            continue
        status = getattr(feature, "_status", None)
        restart_pending = bool(getattr(feature, "_restart_pending", False))
        if not manager.wanted(key) or feature.state is FeatureState.DISABLED:
            group = "disabled"
        elif status is None:
            group = "unknown"
        else:
            group = _PATCH_GROUPS.get(status, "unknown")
        row: dict[str, Any] = {
            "feature": key,
            "title": feature.title,
            "group": group,
            "patch_status": status,
            "feature_state": feature.state.value,
            "restart_pending": restart_pending,
            "last_status_check": feature.status_checked_at if group != "disabled" else None,
        }
        if feature.state in (FeatureState.BLOCKED, FeatureState.FAILED) or group not in ("applied", "disabled"):
            row["reason"] = feature.detail or None
        if restart_pending:
            row["note"] = "written to the files, but not in effect until Home Assistant restarts"
        if issues := _issues_for(hass, entry, key):
            row["repair_issues"] = issues
        rows.append(row)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["group"]] = counts.get(row["group"], 0) + 1
    return {
        "generated_at": dt_util.now(),
        "integration_version": str(integration.version) if integration.version else None,
        "home_assistant_version": HA_VERSION,
        "patch_auto_restore": bool(entry.options.get("patch_auto_restore", False)),
        "safe_mode": manager.safe_mode,
        "counts": counts,
        "patches": rows,
        "note": (
            "Patch files are checked once when Home Assistant starts or a patch is switched on (no polling); "
            "they only change with a core update, which needs a restart anyway."
        ),
    }


def report_diagnostics(hass: HomeAssistant, entry: ConfigEntry, check: str | None = None) -> dict[str, Any]:
    """Stored diagnostic results. Does not rescan (the run_check action does)."""
    manager = _manager(entry)
    if manager is None:
        return _not_set_up()
    summary: dict[str, Any] = {}
    for name, key in DIAGNOSTICS.items():
        feature = manager.features.get(key)
        if feature is None:
            continue
        try:
            summary[name] = _diag_summary(name, feature, manager.wanted(key))
        except Exception as err:  # one broken report must not hide the others
            _LOGGER.exception("Diagnostic summary of %s failed", key)
            summary[name] = {"feature": key, "error": f"{type(err).__name__}: {err}"}
    result: dict[str, Any] = {"generated_at": dt_util.now(), "summary": summary}
    if check:
        feature = manager.features.get(DIAGNOSTICS[check])
        if feature is None:
            result["details"] = {"error": f"'{check}' is not available in this version"}
        elif feature.state not in (FeatureState.ACTIVE, FeatureState.DEGRADED):
            result["details"] = {
                "check": check,
                "error": f"feature '{feature.key}' is {feature.state.value} — nothing collected. "
                "It can be switched on in the integration options.",
            }
        else:
            result["details"] = {"check": check, **feature.extra_state()}
    result["note"] = (
        "Scans (dpt_conflicts, duplicate_writers, project_check) are as old as 'as_of'; the action "
        "knx_interworking.run_check rescans. decode_errors, reserved_bits and season_bit count live since "
        "'as_of'. Lists in details are truncated ('truncated' = how many were left out)."
    )
    return result


def _diag_summary(name: str, feature: Feature, wanted: bool) -> dict[str, Any]:
    row: dict[str, Any] = {
        "feature": feature.key,
        "enabled": wanted,
        "state": feature.state.value,
        "detail": feature.detail or None,
    }
    if feature.risk is not Risk.READ_ONLY:
        row["risk"] = feature.risk.value
    if feature.state in (FeatureState.ACTIVE, FeatureState.DEGRADED):
        extra = feature.extra_state()
        row.update({field: extra.get(field) for field in _SUMMARY_FIELDS.get(name, ()) if field in extra})
        row["as_of"] = feature.evaluated_at
        row["kind"] = "scan" if name in _SCANS else "live"
        if name == "season_bit" and extra.get("season_other_senders"):
            row["season_other_senders"] = extra["season_other_senders"]
    return row


def report_valves(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Valves from the running entities; nothing is read from or sent to the bus."""
    from .valve import valve_entities  # late: keeps this module importable without xknx

    valves: list[dict[str, Any]] = []
    for entity in valve_entities(hass, entry.entry_id):
        row = {"entity_id": entity.entity_id, **entity.report()}
        state = hass.states.get(entity.entity_id) if entity.entity_id else None
        row["state"] = state.state if state else None
        row["last_changed"] = state.last_changed if state else None
        row["rule"] = (
            "0 % = closed, 100 % = open; bus value = "
            + ("position (inverted)" if row["invert"] else "100 - position (KNX blind convention)")
        )
        hints = []
        if row["position_source"] == "restored_last_state":
            hints.append("position restored from before the restart, not yet confirmed by the status address")
        elif row["position_source"] == "travel_time_estimate" and not row["group_address_position_state"]:
            hints.append("no status address: position is estimated from the travel times")
        age = _age_minutes(row["last_status_telegram"])
        if age is not None and age >= VALVE_STATUS_HINT_HOURS * 60:
            hints.append(f"status address silent for {age // 60} h (actuators often report on change only)")
        if not row["available"]:
            hints.append("unavailable: KNX is not connected")
        if hints:
            row["hints"] = hints
        valves.append(row)
    result: dict[str, Any] = {"generated_at": dt_util.now(), "count": len(valves), "valves": valves}
    if not valves:
        result["note"] = "No valves configured (they are added in the integration with 'Add valve')."
    return result


async def _option_labels(hass: HomeAssistant) -> dict[str, str]:
    """Labels of the options dialog (feature switches and their fields) in Home Assistant's language.

    Taken from the translations Home Assistant already has; empty if that fails (names are a convenience).
    """
    try:
        strings = await translation.async_get_translations(hass, hass.config.language, "options", [DOMAIN])
    except Exception:  # names are optional
        _LOGGER.debug("Could not load the option labels", exc_info=True)
        return {}
    prefix = f"component.{DOMAIN}.options.step.init.sections."
    labels: dict[str, str] = {}
    for key, text in strings.items():
        if key.startswith(prefix) and ".data." in key:
            labels.setdefault(key.rpartition(".data.")[2], text)
    return labels


def _is_secret(key: str, sel: Any) -> bool:
    """An option to hide: its name says so, or the dialog shows it as a password field."""
    if _SECRET_OPTION.search(key):
        return True
    config = getattr(sel, "config", None)
    return isinstance(config, dict) and str(config.get("type", "")).lower() == "password"


def feature_options(feature_cls: type[Feature], options: Any) -> dict[str, Any]:
    """The feature's own options as the dialog shows them (stored value, else default); secrets redacted."""
    result: dict[str, Any] = {}
    for marker, sel in feature_cls.options_schema(options).items():
        key = str(marker.schema)
        default = getattr(marker, "default", vol.UNDEFINED)
        value = options[key] if key in options else (None if default is vol.UNDEFINED else default())
        if _is_secret(key, sel):
            value = REDACTED if value not in (None, "") else None
        result[key] = value
    return result


async def report_features(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Every feature of the catalogue with its stored state and options. Starts nothing."""
    from .features.catalog import FEATURE_CLASSES  # late: the catalogue imports every feature module

    manager = _manager(entry)
    if manager is None:
        return _not_set_up()
    labels = await _option_labels(hass)
    options = entry.options
    selected: dict[str, Any] = options.get(CONF_FEATURES) or {}
    rows: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for cls in FEATURE_CLASSES:
        feature = manager.features.get(cls.key)
        row: dict[str, Any] = {
            "feature": cls.key,
            "name": labels.get(cls.key) or getattr(cls, "title", None),
            "category": cls.category.value,
            "risk": cls.risk.value,
        }
        if feature is None:  # in the catalogue, but not set up (should not happen)
            row["state"] = "not_set_up"
        else:
            chosen = bool(selected.get(cls.key, cls.default_enabled))
            row["enabled"] = manager.wanted(cls.key)
            row["selected_by_user"] = chosen
            if chosen and not row["enabled"]:
                row["forced_off_by_safe_mode"] = True
            row["state"] = feature.state.value
            row["detail"] = feature.detail or None
            row["since"] = feature.evaluated_at
            if issues := _issues_for(hass, entry, cls.key):
                row["repair_issues"] = issues
        try:
            row["options"] = feature_options(cls, options)
        except Exception as err:  # one odd option must not hide the rest
            _LOGGER.exception("Options of %s could not be read", cls.key)
            row["options"] = {"error": f"{type(err).__name__}: {err}"}
        counts[row["state"]] = counts.get(row["state"], 0) + 1
        rows.append(row)
    return {
        "generated_at": dt_util.now(),
        "safe_mode": manager.safe_mode,
        "patch_auto_restore": bool(options.get(CONF_PATCH_AUTO_RESTORE, False)),
        "counts": counts,
        "features": rows,
        "risk_classes": RISK_CLASSES,
        "note": (
            "Safe mode switches off every feature whose risk is not read_only. 'enabled' is what applies, "
            "'selected_by_user' the switch in the options. 'since' is when the feature was last brought up "
            "(or found blocked). patch_auto_restore applies to every file_patch feature. Options are as stored "
            "(or their default); secrets are never shown."
        ),
    }
