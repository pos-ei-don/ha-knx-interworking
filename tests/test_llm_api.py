"""Read-only LLM API (llm_api.py): registration, admin check and the four tools.

Runs against the real setup of the integration with a stand-in for the KNX
module, so registration, unload and the valve entities go through the same code
as in Home Assistant. Patch status checks are faked at ``FilePatchFeature._run``
and counted — a tool call must never start one.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import llm, translation
from homeassistant.util import dt as dt_util
try:  # HA 2026.12+: the test helpers ship as pytest-homeassistant
    from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache
except ImportError:  # up to 2026.11: pytest-homeassistant-custom-component
    from pytest_homeassistant_custom_component.common import MockConfigEntry, mock_restore_cache
from xknx import XKNX
from xknx.dpt import DPTArray
from xknx.telegram import GroupAddress, Telegram
from xknx.telegram.apci import GroupValueWrite

from custom_components.knx_interworking import llm_api
from custom_components.knx_interworking.const import DOMAIN, FeatureState
from custom_components.knx_interworking.features._file_patch import FilePatchFeature
from custom_components.knx_interworking.features.catalog import FEATURE_CLASSES
from custom_components.knx_interworking.features.season_bit import SeasonBitSender

TOOLS = {"kiw_patches", "kiw_diagnose", "kiw_ventile", "kiw_merkmale"}

MISCHER = {
    "name": "HK2 Mischer",
    "ga_position": "1/4/168",
    "ga_position_state": "1/4/169",
    "ga_stop": "",
    "travel_time_down": 120,
    "travel_time_up": 120,
    "invert": False,
    "device_class": "none",
}


@pytest.fixture
def status_runs(monkeypatch) -> dict[str, Any]:
    """Fake patch scripts: ``words[script_name]`` is what ``--status`` prints. Counts every run."""
    state: dict[str, Any] = {"calls": 0, "words": {}}

    async def fake_run(self, *args: str, timeout: float = 60.0) -> tuple[int, str]:
        state["calls"] += 1
        return 0, state["words"].get(self.script_name, "missing")

    monkeypatch.setattr(FilePatchFeature, "_run", fake_run)
    return state


async def _setup(
    hass: HomeAssistant,
    *,
    options: dict | None = None,
    subentries: list[ConfigSubentryData] | None = None,
    xknx: Any = None,
) -> MockConfigEntry:
    hass.config.components.add("knx")  # the dependency counts as loaded; its module is a stand-in
    hass.data["knx"] = SimpleNamespace(xknx=xknx, connected=False, config_store=None)
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, options=options or {"features": {}}, subentries_data=subentries or []
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _ctx(user_id: str | None = None) -> llm.LLMContext:
    return llm.LLMContext(
        platform="test",
        context=Context(user_id=user_id) if user_id else None,
        language="en",
        assistant="conversation",
        device_id=None,
    )


async def _user(hass: HomeAssistant, admin: bool = True) -> str:
    """Id of a test user (created once per hass): an admin, or a plain user."""
    key = f"kiw_test_user_{admin}"
    if key not in hass.data:
        user = await hass.auth.async_create_user(
            f"kiw {'admin' if admin else 'user'}", group_ids=["system-admin" if admin else "system-users"]
        )
        assert user.is_admin is admin
        hass.data[key] = user.id
    return hass.data[key]


async def _admin_ctx(hass: HomeAssistant) -> llm.LLMContext:
    return _ctx(await _user(hass))


async def _call(hass: HomeAssistant, tool: str, args: dict | None = None) -> tuple[dict, bool]:
    api = await llm.async_get_api(hass, llm_api.API_ID, await _admin_ctx(hass))
    result = await api.async_call_tool(llm.ToolInput(tool_name=tool, tool_args=args or {}))
    if hasattr(llm, "ToolResult") and isinstance(result, llm.ToolResult):
        return result.data, result.error
    return result, "error" in result


def _api_ids(hass: HomeAssistant) -> set[str]:
    return {api.id for api in llm.async_get_apis(hass)}


# --- registration -------------------------------------------------------------------------------------------
async def test_registered_on_setup_and_removed_on_unload(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    assert llm_api.API_ID in _api_ids(hass)
    api = await llm.async_get_api(hass, llm_api.API_ID, await _admin_ctx(hass))
    assert {t.name for t in api.tools} == TOOLS
    for tool in api.tools:
        assert tool.integration == DOMAIN
        if hasattr(llm, "ToolAnnotations"):
            assert tool.annotations.read_only and not tool.annotations.destructive
            assert not tool.annotations.open_world

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert llm_api.API_ID not in _api_ids(hass)

    # A reload registers again — no "already registered" left behind.
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert llm_api.API_ID in _api_ids(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_taken_api_id_does_not_break_setup(hass: HomeAssistant, status_runs, caplog) -> None:
    foreign = llm_api.KnxInterworkingAPI(hass=hass, id=llm_api.API_ID, name="other", entry=None)
    unregister = llm.async_register_api(hass, foreign)
    entry = await _setup(hass)
    assert entry.state.value == "loaded"
    assert "Could not register the read-only LLM API" in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)
    # Our unload must not have removed the foreign registration.
    assert llm_api.API_ID in _api_ids(hass)
    unregister()


async def test_parameters_use_the_schema_library_of_this_ha(hass: HomeAssistant, status_runs) -> None:
    """The tool listing serialises parameters with HA's own library (voluptuous up to 2026.9, probatio after)."""
    entry = await _setup(hass)
    api = await llm.async_get_api(hass, llm_api.API_ID, await _admin_ctx(hass))
    for tool in api.tools:
        assert type(tool.parameters).__module__.partition(".")[0] == type(llm.Tool.parameters).__module__.partition(".")[0]
    assert await hass.config_entries.async_unload(entry.entry_id)


# --- requires_admin (HA 2026.11+) ----------------------------------------------------------------------------
def _ha_at_least(major: int, minor: int) -> bool:
    year, month = (int(x) for x in HA_VERSION.split(".")[:2])
    return (year, month) >= (major, minor)


def test_admin_switch_matches_this_home_assistant() -> None:
    """The field exists from 2026.11 on; the switch must see exactly that (not more, not less)."""
    has_field = "requires_admin" in {f.name for f in dataclasses.fields(llm.API)}
    assert llm_api.SUPPORTS_REQUIRES_ADMIN is has_field
    assert has_field is _ha_at_least(2026, 11)


async def test_admin_only_where_supported(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    registered = next(api for api in llm.async_get_apis(hass) if api.id == llm_api.API_ID)
    admin = await llm.async_get_api(hass, llm_api.API_ID, await _admin_ctx(hass))
    assert {t.name for t in admin.tools} == TOOLS
    plain = _ctx(await _user(hass, admin=False))
    if llm_api.SUPPORTS_REQUIRES_ADMIN:
        assert registered.requires_admin is True
        for ctx in (plain, _ctx(None)):  # a plain user, and a call without any user (e.g. a satellite)
            with pytest.raises(Unauthorized):
                await llm.async_get_api(hass, llm_api.API_ID, ctx)
    else:
        assert not hasattr(registered, "requires_admin")
        api = await llm.async_get_api(hass, llm_api.API_ID, plain)  # no check on this version
        assert {t.name for t in api.tools} == TOOLS
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_build_api_version_switch(hass: HomeAssistant) -> None:
    """Both branches of the switch, on whichever version runs: without the field always works; with it only 2026.11+."""
    without = llm_api.build_api(hass, None, admin_field=False)
    assert getattr(without, "requires_admin", False) is False
    if llm_api.SUPPORTS_REQUIRES_ADMIN:
        assert llm_api.build_api(hass, None, admin_field=True).requires_admin is True
        assert llm_api.build_api(hass, None).requires_admin is True
    else:
        with pytest.raises(TypeError):  # why the switch exists: the old dataclass rejects the keyword
            llm_api.build_api(hass, None, admin_field=True)
        assert not hasattr(llm_api.build_api(hass, None), "requires_admin")


# --- kiw_patches ------------------------------------------------------------------------------------------
async def test_patches_all_disabled(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    data, error = await _call(hass, "kiw_patches")
    assert not error
    assert status_runs["calls"] == 0
    assert data["counts"] == {"disabled": 4}
    assert all(p["last_status_check"] is None and p["patch_status"] is None for p in data["patches"])
    assert data["home_assistant_version"] and data["integration_version"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_patches_states_without_running_a_check(hass: HomeAssistant, status_runs) -> None:
    status_runs["words"] = {
        "knx_status_text_patch.py": "applied",
        "knx_climate_restore_patch.py": "partial",
        "knx_cover_position_patch.py": "anchors-missing",
    }
    features = {
        "patch_climate_status_text": True,
        "patch_climate_restore_state": True,
        "patch_cover_position_send": True,
        "patch_climate_preset_names": False,
    }
    entry = await _setup(hass, options={"features": features})
    runs_after_setup = status_runs["calls"]
    assert runs_after_setup == 3

    data, error = await _call(hass, "kiw_patches")
    assert not error
    assert status_runs["calls"] == runs_after_setup, "a tool call must not start a status check"
    rows = {p["feature"]: p for p in data["patches"]}
    assert rows["patch_climate_status_text"]["group"] == "applied"
    assert "reason" not in rows["patch_climate_status_text"]
    assert rows["patch_climate_restore_state"]["group"] == "partial"
    assert "Automatic write-back is switched off" in rows["patch_climate_restore_state"]["reason"]
    assert rows["patch_climate_restore_state"]["repair_issues"] == ["feature_blocked"]
    assert rows["patch_cover_position_send"]["group"] == "not_applicable"
    assert rows["patch_climate_preset_names"]["group"] == "disabled"
    assert data["counts"] == {"applied": 1, "partial": 1, "not_applicable": 1, "disabled": 1}
    # local ISO time with offset, seconds precision
    checked = rows["patch_climate_status_text"]["last_status_check"]
    assert dt_util.parse_datetime(checked).utcoffset() is not None and "." not in checked
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_patches_unknown_and_restart_pending(hass: HomeAssistant, status_runs) -> None:
    status_runs["words"] = {"knx_status_text_patch.py": "applied"}
    entry = await _setup(hass, options={"features": {"patch_climate_status_text": True}})
    feature = entry.runtime_data.features["patch_climate_status_text"]
    feature._restart_pending = True
    preset = entry.runtime_data.features["patch_climate_preset_names"]
    hass.config_entries.async_update_entry(  # wanted, but never checked (e.g. the check timed out)
        entry, options={"features": {"patch_climate_status_text": True, "patch_climate_preset_names": True}}
    )
    await hass.async_block_till_done()
    preset._status = None
    data, _ = await _call(hass, "kiw_patches")
    rows = {p["feature"]: p for p in data["patches"]}
    assert rows["patch_climate_status_text"]["restart_pending"] is True
    assert "restarts" in rows["patch_climate_status_text"]["note"]
    assert rows["patch_climate_preset_names"]["group"] == "unknown"
    assert await hass.config_entries.async_unload(entry.entry_id)


# --- kiw_diagnose -----------------------------------------------------------------------------------------
async def test_diagnose_summary_when_everything_is_off(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    data, error = await _call(hass, "kiw_diagnose")
    assert not error
    assert set(data["summary"]) == set(llm_api.DIAGNOSTICS)
    assert all(row["state"] == "disabled" and not row["enabled"] for row in data["summary"].values())
    assert "details" not in data

    data, error = await _call(hass, "kiw_diagnose", {"check": "dpt_conflicts"})
    assert not error
    assert "is disabled" in data["details"]["error"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnose_reads_stored_findings(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    feature = entry.runtime_data.features["diag_dpt_conflicts"]
    feature.state = FeatureState.ACTIVE
    feature.detail = "1 address(es) with conflicting datapoint types"
    feature.evaluated_at = dt_util.now() - timedelta(hours=2)
    feature._findings = {"1/2/3": {"1.001": ["switch.a"], "5.001": ["sensor.b"]}}

    def no_rescan() -> str:
        raise AssertionError("a tool call must not rescan")

    feature._compute = no_rescan

    data, error = await _call(hass, "kiw_diagnose", {"check": "dpt_conflicts", "unknown_arg": 1})
    assert not error
    row = data["summary"]["dpt_conflicts"]
    assert row["dpt_conflicts_count"] == 1 and row["kind"] == "scan"
    assert dt_util.parse_datetime(row["as_of"]) < dt_util.now() - timedelta(minutes=119)
    assert data["details"]["dpt_conflicts"] == {"1/2/3": {"1.001": ["switch.a"], "5.001": ["sensor.b"]}}
    assert data["details"]["truncated"] == 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnose_rejects_unknown_check(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    data, error = await _call(hass, "kiw_diagnose", {"check": "everything"})
    assert error and "error" in data
    assert await hass.config_entries.async_unload(entry.entry_id)


# --- kiw_ventile ------------------------------------------------------------------------------------------
async def test_valves_none(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    data, error = await _call(hass, "kiw_ventile")
    assert not error and data["count"] == 0 and data["valves"] == []
    assert "Add valve" in data["note"]
    assert await hass.config_entries.async_unload(entry.entry_id)


def _valve_subentry(**overrides: Any) -> ConfigSubentryData:
    return ConfigSubentryData(
        data={**MISCHER, **overrides}, subentry_type="valve", title="HK2 Mischer", unique_id=None
    )


async def test_valve_restored_then_confirmed_by_status(hass: HomeAssistant, status_runs) -> None:
    mock_restore_cache(hass, [State("valve.hk2_mischer", "open", {"current_position": 40})])
    xknx = XKNX()
    entry = await _setup(hass, subentries=[_valve_subentry()], xknx=xknx)

    data, error = await _call(hass, "kiw_ventile")
    assert not error and data["count"] == 1
    valve = data["valves"][0]
    assert valve["entity_id"] == "valve.hk2_mischer"
    assert valve["position_percent"] == 40 and valve["target_percent"] == 40
    assert valve["position_source"] == "restored_last_state"
    assert valve["moving"] == "stopped" and valve["available"] is False
    assert valve["invert"] is False and "100 - position" in valve["rule"]
    assert any("restored" in h for h in valve["hints"])
    assert valve["last_changed"] is not None

    # Status telegram: bus 0 % with invert=False = valve fully open.
    device = next(d for d in xknx.devices if getattr(d, "position_current", None) is not None)
    device.process(Telegram(destination_address=GroupAddress("1/4/169"), payload=GroupValueWrite(DPTArray((0,)))))
    await hass.async_block_till_done()
    valve = (await _call(hass, "kiw_ventile"))[0]["valves"][0]
    assert valve["position_percent"] == 100
    assert valve["position_source"] == "status_address"
    assert valve["last_status_telegram"] is not None
    assert not any("restored" in h for h in valve.get("hints", []))
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_valve_without_status_address_is_estimated(hass: HomeAssistant, status_runs) -> None:
    xknx = XKNX()
    entry = await _setup(hass, subentries=[_valve_subentry(ga_position_state="", invert=True)], xknx=xknx)
    valve = (await _call(hass, "kiw_ventile"))[0]["valves"][0]
    assert valve["position_percent"] is None and valve["position_source"] == "unknown"
    assert valve["invert"] is True and "inverted" in valve["rule"]

    device = next(d for d in xknx.devices if getattr(d, "position_current", None) is not None)
    device.travelcalculator.set_position(50)  # known position (cover 50 = valve 50)
    device.travelcalculator.start_travel(0)  # opening towards valve 100
    valve = (await _call(hass, "kiw_ventile"))[0]["valves"][0]
    assert valve["moving"] == "opening" and valve["target_percent"] == 100
    assert valve["position_source"] == "travel_time_estimate"
    device.travelcalculator.stop()
    valve = (await _call(hass, "kiw_ventile"))[0]["valves"][0]
    assert valve["position_source"] == "travel_time_estimate"
    assert any("no status address" in h for h in valve["hints"])
    assert await hass.config_entries.async_unload(entry.entry_id)


# --- kiw_merkmale -----------------------------------------------------------------------------------------
async def test_features_defaults(hass: HomeAssistant, status_runs) -> None:
    entry = await _setup(hass)
    data, error = await _call(hass, "kiw_merkmale")
    assert not error
    assert status_runs["calls"] == 0
    assert [r["feature"] for r in data["features"]] == [cls.key for cls in FEATURE_CLASSES]
    assert data["counts"] == {"disabled": len(FEATURE_CLASSES)}
    assert data["safe_mode"] is False and data["patch_auto_restore"] is False
    assert set(data["risk_classes"]) >= {r["risk"] for r in data["features"]}
    rows = {r["feature"]: r for r in data["features"]}
    season = rows["season_bit"]
    assert season["name"] == "Publish the summer/winter bit with the time server"
    assert season["category"] == "interworking" and season["risk"] == "bus_write"
    assert season["enabled"] is False and season["selected_by_user"] is False
    assert "forced_off_by_safe_mode" not in season
    assert season["state"] == "disabled" and season["detail"] is None and season["since"] is None
    assert season["options"] == {"season_ga": "", "season_source_ga": "", "season_invert": False}
    assert rows["diag_decode_errors"]["risk"] == "read_only" and rows["diag_decode_errors"]["options"] == {}
    assert rows["patch_climate_status_text"]["options"] == {"patch_auto_restore": False}
    assert rows["climate_command_delay"]["options"]["ccd_delay_ms"] is not None  # default shown
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_features_safe_mode_and_options(hass: HomeAssistant, status_runs) -> None:
    status_runs["words"] = {"knx_status_text_patch.py": "partial"}
    options = {
        "safe_mode": True,
        "patch_auto_restore": False,
        "season_ga": "0/0/3",
        "preset_name_comfort": "Komfort",
        "features": {"season_bit": True, "diag_decode_errors": True, "patch_climate_status_text": True},
    }
    entry = await _setup(hass, options=options)
    runs = status_runs["calls"]
    data, error = await _call(hass, "kiw_merkmale")
    assert not error
    assert status_runs["calls"] == runs, "a tool call must not start a status check"
    assert data["safe_mode"] is True
    rows = {r["feature"]: r for r in data["features"]}
    season = rows["season_bit"]
    assert season["selected_by_user"] is True and season["enabled"] is False
    assert season["forced_off_by_safe_mode"] is True and season["state"] == "disabled"
    assert season["options"]["season_ga"] == "0/0/3"
    patch = rows["patch_climate_status_text"]
    assert patch["forced_off_by_safe_mode"] is True  # file patches are not read-only either
    decode = rows["diag_decode_errors"]  # read-only: safe mode leaves it on
    assert decode["enabled"] is True and "forced_off_by_safe_mode" not in decode
    assert decode["state"] in ("active", "degraded", "blocked")
    assert dt_util.parse_datetime(decode["since"]).utcoffset() is not None
    assert rows["patch_climate_preset_names"]["options"]["preset_name_comfort"] == "Komfort"
    assert sum(data["counts"].values()) == len(FEATURE_CLASSES)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_features_blocked_patch_reports_detail_and_issue(hass: HomeAssistant, status_runs) -> None:
    status_runs["words"] = {"knx_climate_restore_patch.py": "partial"}
    entry = await _setup(hass, options={"features": {"patch_climate_restore_state": True}})
    data, _ = await _call(hass, "kiw_merkmale")
    row = next(r for r in data["features"] if r["feature"] == "patch_climate_restore_state")
    assert row["state"] == "blocked" and row["enabled"] is True
    assert "Automatic write-back is switched off" in row["detail"]
    assert row["repair_issues"] == ["feature_blocked"]
    assert data["counts"]["blocked"] == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_features_secrets_are_never_shown(hass: HomeAssistant, status_runs, monkeypatch) -> None:
    from homeassistant.helpers import selector

    original = SeasonBitSender.options_schema.__func__
    password = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))

    def with_secrets(cls, options):
        fields = dict(original(cls, options))
        fields[vol_optional("api_token", options)] = selector.TextSelector()
        fields[vol_optional("login", options)] = password  # name harmless, but a password field
        fields[vol_optional("client_secret", options)] = selector.TextSelector()  # set to "" = not set
        fields[vol_optional("token_bucket", options, "")] = selector.TextSelector()  # stored nowhere, empty default
        return fields

    monkeypatch.setattr(SeasonBitSender, "options_schema", classmethod(with_secrets))
    entry = await _setup(hass, options={"features": {}, "api_token": "abc123", "login": "hunter2", "client_secret": ""})
    data, error = await _call(hass, "kiw_merkmale")
    assert not error
    opts = next(r for r in data["features"] if r["feature"] == "season_bit")["options"]
    assert opts["api_token"] == llm_api.REDACTED and opts["login"] == llm_api.REDACTED
    assert opts["client_secret"] is None and opts["token_bucket"] is None
    assert opts["season_ga"] == ""  # ordinary options untouched
    assert "abc123" not in repr(data) and "hunter2" not in repr(data)
    assert await hass.config_entries.async_unload(entry.entry_id)


def vol_optional(key: str, options: dict, default: Any = None) -> Any:
    import voluptuous as vol

    if key in options or default is not None:
        return vol.Optional(key, default=options.get(key, default))
    return vol.Optional(key)  # no default at all: reported as None when not stored


async def test_features_broken_option_schema_and_missing_labels(
    hass: HomeAssistant, status_runs, monkeypatch
) -> None:
    def broken(cls, options):
        raise RuntimeError("schema exploded")

    async def no_translations(*args, **kwargs):
        raise OSError("translations unreadable")

    monkeypatch.setattr(SeasonBitSender, "options_schema", classmethod(broken))
    entry = await _setup(hass)
    monkeypatch.setattr(translation, "async_get_translations", no_translations)
    data, error = await _call(hass, "kiw_merkmale")
    assert not error
    rows = {r["feature"]: r for r in data["features"]}
    assert rows["season_bit"]["options"] == {"error": "RuntimeError: schema exploded"}
    assert rows["season_bit"]["name"] is None  # no label, no title
    assert rows["patch_climate_status_text"]["name"] == "Climate status-text"  # falls back to the patch title
    assert rows["climate_command_delay"]["options"]  # the others are unaffected
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_features_not_set_up(hass: HomeAssistant) -> None:
    entry = SimpleNamespace(runtime_data=None, options={}, entry_id="x")
    assert "not set up" in (await llm_api.report_features(hass, entry))["error"]


# --- MCP (HA 2026.12+: /api/mcp/<api id>) -------------------------------------------------------------------
async def test_mcp_lists_all_tools_also_in_read_only_mode(hass: HomeAssistant, status_runs) -> None:
    """The MCP server serialises each tool and, in read-only mode, keeps only tools annotated read-only."""
    mcp = pytest.importorskip("homeassistant.components.mcp_server.server")
    if not hasattr(mcp, "_format_tool") or not hasattr(mcp, "async_get_api_instance"):
        pytest.skip("this Home Assistant has no per-API MCP server")
    entry = await _setup(hass)
    api = await mcp.async_get_api_instance(hass, llm_api.API_ID, await _admin_ctx(hass), True)
    assert {t.name for t in api.tools} == TOOLS
    listed = {t.name: t for t in (mcp._format_tool(tool, api.custom_serializer) for tool in api.tools)}
    assert listed["kiw_diagnose"].input_schema["properties"]["check"]["enum"] == list(llm_api.DIAGNOSTICS)
    assert "required" not in listed["kiw_diagnose"].input_schema
    assert listed["kiw_patches"].input_schema["properties"] == {}
    assert listed["kiw_merkmale"].input_schema["properties"] == {}
    assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in listed.values())
    assert await hass.config_entries.async_unload(entry.entry_id)
