# Changelog

## 0.10.6 — Unreleased — DRAFT

- **Works with Home Assistant 2027.1** (tested with 2027.1.0b0). Install this version before you update Home
  Assistant: with 0.10.5, thermostats that have a status text address do not load on 2027.1, and covers no longer send
  their calculated position.
- **"Actively send the calculated position" (cover) fits 2027.1.** Home Assistant now remembers what started a cover
  movement. Sending the position does not change that: the logbook still names the switch, person or automation.
- **A warning from another package no longer takes a working patch back.** After writing a patch, the integration checks
  that Home Assistant can still load the changed files. On 2027.1 a package used by Home Assistant prints a deprecation
  warning during this check, and it was counted as a failure. Now only the result of the check counts.
- Nothing changes on 2026.12: the patched files are identical to those of 0.10.5.

## 0.10.5 — 2026-12-04

- **New: a read-only LLM API for assistants.** KNX Interworking registers the LLM API *KNX Interworking*
  (`knx_interworking`). From Home Assistant 2026.12 on it is also its own MCP endpoint,
  `/api/mcp/knx_interworking` (admin users only); on older versions a conversation agent can use it.
  Four tools:
  - `kiw_patches` — which core patches are applied, partial, missing, not applicable or switched off, with the
    reason, a pending restart, the time of the last check, and the versions of the integration and Home Assistant.
  - `kiw_diagnose` — the diagnostics at a glance (decode errors, DPT conflicts, duplicate writers, ETS project
    check, reserved bits, season bit), and the findings of one of them on request.
  - `kiw_ventile` — the valves: position, target, moving or not, where the position comes from, last change,
    *Invert position*.
  - `kiw_merkmale` — every feature with its risk class, on or off, state and own options (no secrets), plus safe
    mode and `patch_auto_restore`.

  The tools only read what the integration already knows. They send no telegram, change nothing, and do not start
  a patch check or a rescan.
  The API is for admin users only where Home Assistant supports that (2026.11 on); older versions register it without.

## 0.10.4 — 2026-12-04

- **The climate restore patch follows the second review of home-assistant/core#187417.**
  - Thermostats with a separate on/off address keep the controller mode the bus reported, even if it is not
    configured as writable. Before, a thermostat that was switched off in Cool came back as Heat after a restart
    until the bus answered.
  - The preset is restored like a value received from the bus, also if it can't be selected in Home Assistant.
  - Thermostats whose preset comes from separate 1-bit objects (comfort, night, frost, standby) and that have no
    readable combined operation mode or status object keep showing Standby after a restart, as before the patch. These
    objects can all answer 0, which the KNX library ignores, so a restored preset could stay wrong.

  Works on Home Assistant 2026.11 and 2026.12.
- **Updating replaces the 0.10.2 version of the patch.** As with 0.10.2: with "Restore missing patches automatically"
  switched on, it is rewritten at the next start and takes effect after one more restart.

## 0.10.3 — 2026-12-03

- **A slow status check after a restart no longer marks a file patch as failed.** Right after a Home Assistant restart
  the status check of the climate status text patch took longer than its 30 seconds — Home Assistant was busy starting
  its integrations, the check itself needs under a second. Stopping it then failed with `ProcessLookupError`, because the
  check had just finished, and the function stayed "failed" until the next restart. Now a timeout shows as "blocked,
  retrying", and the check is repeated every 30 seconds, up to 10 times. Nothing is written or reverted on a timeout.
- The repair issue follows the reason while a blocked function is retried (for example when the retries run out).
- Tested: the subprocess helper is tested on its own (`tests/test_subprocess_timeout.py`, 3 tests); taking back the
  guard makes one of them fail. The Home Assistant test environment was not available, so the retry path is reviewed,
  not run.

## 0.10.2 — 2026-12-02

- **The climate restore patch follows the reviewed pull request.** It now carries the code of
  home-assistant/core#187417 after the code owner's review:
  - The mode a thermostat had before it was switched off is stored with its last state. A thermostat that was off
    at the restart comes back off, and turns on in that mode again.
  - Turning on only uses a controller mode that can be sent to the device. Before, a mode reported by the bus but
    not configured as writable could make turning on fail.

  Works on Home Assistant 2026.11 and 2026.12.
- **Updating replaces the previous version of the patch.** With "Restore missing patches automatically" switched on,
  it is rewritten at the next start and takes effect after one more restart. Without it, the patch shows as
  `partial` until you apply it.

## 0.10.1 — 2026-12-01

Compatibility with Home Assistant 2026.12 — and still with 2026.11.

- **The cover position and status text patches work on Home Assistant 2026.12.** 2026.12 adds KNX function block
  references (`dpa_state`) to the group address fields of the UI configuration. Against 2026.12.0b0 the cover position
  patch reported `anchors-missing` and wrote nothing.
- **The status text patch no longer writes into the wrong class.** On 2026.12 the tolerant anchor of its 2026.11
  version matched `ga_humidity` of the KNX weather configuration instead of `ga_humidity_current` of the climate
  configuration.
- **Update before upgrading Home Assistant.** With "Restore missing patches automatically" switched on, 0.10.0 would
  re-apply the status text patch after the upgrade to 2026.12 in the wrong place.
- Checked against the KNX test suite of Home Assistant 2026.12.0b0 with all four patches applied: 934 passed; the only
  differences are the expected ones listed in `tests/core_patches/README.md`. On 2026.11.3 the patches are unchanged
  (`applied`, nothing to write).

## 0.10.0 — 2026-11-29

- **New: own names for the KNX operation modes.** KNX calls them Comfort, Standby, Economy and Building protection;
  many installations use Standby as the daytime and Economy as the night setback. Enter your names in the options
  (e.g. Standby → "Day", Economy → "Night"); they are written into the KNX integration's translation files. Only the
  displayed text changes — the preset values stay the same, so automations, scripts and services keep working.
  File patch, off by default; to write it, switch on "Restore missing patches automatically". Takes effect after a
  restart.

## 0.9.1 — 2026-11-25

- **Valves read their status once when they are added.** xknx reads status addresses only when it starts;
  valves set up after the KNX connection stayed `unknown` until the actuator sent by itself (seen live:
  the first read answered `0 %` within a second). Each valve now reads its status address once after it
  attached — the same read every KNX entity gets at startup.

## 0.9.0 — 2026-11-25

- **New: KNX valves.** Add a valve on the integration page ("Add valve"): position group address
  (DPT 5.001), optional status and stop addresses, travel times, *Invert position*, device class.
  The result is a `valve` entity (open / closed / opening / closing / position, stop only with a stop
  address) instead of a blind-like cover. Each valve wraps an xknx `Cover` on the running KNX connection —
  no core patch — restores its last position until the status read answers, and re-attaches by itself
  after a reload of the KNX integration. *Invert position* has the same meaning as for a KNX cover, so a
  valve that replaces a cover sends the same bus values. Configuration changes apply without reloading
  the integration.
- Tests for the valve logic run without Home Assistant and check the telegrams xknx actually sends.

## 0.8.4 — 2026-10-28

Compatibility with Home Assistant 2026.11 — and still with 2026.10.

- **The status text and cover position patches work on Home Assistant 2026.11.** 2026.11 replaced the KNX UI
  configuration with typed dataclasses (`ClimateKnxConfig`, `CoverKnxConfig`; the field name is the storage key) and
  renamed `_attr_temperature_unit`. Against 2026.11.0b0 both patches reported `anchors-missing` and wrote nothing.
  Every affected place now carries a 2026.11 version next to the 2026.10 one; the patch picks the one that fits the
  installed code (`requires`), so one release serves both. The climate restore patch needed no change.
- New in 2026.11: the cover option is a dataclass field with its own validator — sending the calculated position
  still requires a "Current position" group address.
- Stored configuration is unaffected: 2026.11 validates stored entities on load without rewriting them, so a first
  start before the patch is written back keeps the configured status text and position settings.
- Core patch tests run on both versions (2026.11 moved `tests.common` into `pytest_homeassistant`, and xknx 4 no
  longer looks devices up by name).
- Checked with the Home Assistant KNX test suite on 2026.11.0b0 and 2026.10.4 with all three file patches applied:
  all patch tests pass; the only differences are the expected schema snapshots (and, on 2026.11, the storage
  round trips that now contain the added fields).

## 0.8.3 — 2026-10-20

- **New file patch: restore the last state of KNX climate entities after a restart.** Until the bus has been
  read — minutes on a large installation — every KNX climate entity reported `off` and preset `standby` after a
  restart, so automations and dashboards saw the whole heating switched off. The patch restores the last known
  on/off state, controller mode and preset meanwhile, internally and without sending a telegram; the first real
  telegram replaces it. The target temperature is deliberately left alone (it would be inconsistent for devices
  with a setpoint shift). Core does the same for switches since home-assistant/core#176352; a matching pull
  request for climate is in preparation. Off by default, like the other file patches. Home Assistant stores the
  last state only for restorable entities, so the second restart after enabling is the first that benefits.

## 0.8.2 — 2026-10-18

- **Restart button for written-back patches.** The repair "Restart required" now offers the restart directly
  (after a configuration check) instead of only "Ignore".
- **The repair no longer disappears too early.** Reloading the integration after a patch was written back removed
  the repair although the running code was still unpatched; it now stays until Home Assistant has restarted.

## 0.8.1 — 2026-10-08

Compatibility with Home Assistant 2026.10, and file patches that survive cosmetic upstream changes.

- **Both file patches work again on Home Assistant 2026.10.** 2026.10 moved the KNX YAML schemas from
  `voluptuous` to `probatio` and hands UI entities a typed `KnxEntityData` instead of a dict. Both
  patches reported `anchors-missing` and wrote nothing. They now carry a version of the affected
  code for 2026.10 and keep the one for 2026.9, and pick the one that fits the installed code.
- **Anchors are matched tolerantly.** Whitespace, line breaks, comments and the `vol`/`probatio`
  alias no longer break an anchor; inserted code is written with the alias the file imports. The
  lines that change must still match exactly, the surrounding context only as far as needed — and
  only if the place is unique. A tie or too little matching context writes nothing.
- **New safety check before anything is written.** A loose anchor finds the place, but cannot tell
  whether the code still fits. Every patched file must now compile and must not use a name the file
  no longer defines; after writing, the modules are imported in a separate interpreter and the
  originals are restored if that fails. A patch that fails reports the new state **`incompatible`**
  and the feature stays blocked instead of breaking the KNX integration at the next restart. On
  2026.10 this check would have caught the old code of both patches.
- Tested against Home Assistant 2026.10.0: the full KNX test suite passes with both patches applied
  (the only differences are the two new fields in the UI schema snapshots), plus 8 tests for the
  patched behaviour and 9 unit tests for the matching. Applying on 2026.9.4 still selects the 2026.9
  code. Reverting leaves the core files byte-identical.
- Verified on a live Home Assistant 2026.10.0 installation: both patches report `applied` after the
  restart, 26 climate entities show their status text again and all four covers with
  *actively send the calculated position* published their restored position at startup.

## 0.8.0 — 2026-09-11

New opt-in interworking feature, and the file-patch machinery is now shared.

- New **Cover: actively send the calculated position** (`position_state_send`). For actuators that
  do not report their position, Home Assistant's travel calculator is the only source — displays
  such as glass push-buttons can therefore only show the travel if Home Assistant publishes it.
  The patch adds a switch next to the existing *Current position* field in the KNX entity dialog:
  when it is set, that address is published to instead of listened on, so the entity can no longer
  read its own telegram back as actuator feedback. Off by default, like every file patch here.
  It carries [home-assistant/core#178222](https://github.com/home-assistant/core/pull/178222),
  which is still open — once that is merged the patch reports itself as applied and the feature
  can be switched off.
- The patch publishes the restored position **once** at startup. It could go out twice, about a
  cooldown apart: xknx's `ExposeSensor` cooldown task compares against the remote value's
  `last_payload`, which is only updated once the outgoing telegram has been processed — during
  startup that can lag past the cooldown. Fixed upstream in the same pull request.
- The `convert_yaml` action now has a name and a description. It was missing from every
  translation, so it showed up in Developer Tools → Actions as a bare key.
- Internal: both file-patch features now share one base class (`features/_file_patch.py`). A
  feature supplies its key, its script and one sentence about reverting; everything else — running
  the script, caching the status, the restart repair issue, refusing to write when the anchors no
  longer match — lives in one place. No behaviour change for *Climate status text*.

## 0.7.1 — 2026-09-06

Compatibility with Home Assistant 2026.9.1.

- The **Climate status text** file-patch is re-anchored for HA 2026.9.1. That release migrated the
  KNX entity-store schema (`components/knx/storage/entity_store_schema.py`) from `voluptuous` to
  `probatio` — a drop-in-compatible validation library — which moved the anchor the patch relies on.
  After updating to 2026.9.1 the patch shows as *missing* until re-applied: open **Settings → Updates**,
  press **Install** on the KNX Interworking patch entry, then restart Home Assistant.
- Verified unaffected on 2026.9.1 (xknx 3.20.0), no changes needed: reserved-bit masking (the
  `GroupAddressDPT.set_decoded_data` hook is unchanged), Climate command delay, and the diagnostic
  features.

## 0.7.0 — 2026-08-20

- New opt-in interworking feature **Climate command delay**: for HVAC actuators that switch
  themselves off when Home Assistant writes the mode and the on/off command back to back. It
  watches the mode write and drives a separate on/off address a configurable delay (default
  100 ms) later. Off by default; you name the mode address, the on/off address and the delay,
  and take the on/off address out of the climate entity so only this drives it.

## 0.6.1 — 2026-08-16
Hardening from an additional external code review; no behaviour change.

- Patch writes are now atomic (temp file + rename), and `--revert` no longer restores
  a stale backup over files a core update has already changed.
- The decode-error diagnostic bounds its memory (caps tracked addresses and raw values).
- Smaller robustness fixes: the patch subprocess can't hang on a timeout, and the
  30-second heartbeat can no longer overlap its own reattach run.

## 0.6.0 — 2026-08-15
First public release.

- **Diagnostics** (read-only): ETS project check, decode-error monitor, DPT-conflict
  and duplicate-writer detection — run automatically or on demand via the
  `knx_interworking.run_check` action.
- **Opt-in interworking fixes** (off by default, logged when they act): reserved-bit
  masking for small payloads (DPT 1/2/3), a summer/winter bit sent alongside the KNX
  time server, and a climate `status_text` field.
- Per-feature enable/disable with a safe-mode kill switch and a repair issue whenever
  a feature is switched on but cannot act.
