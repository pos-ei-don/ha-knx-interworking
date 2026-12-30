# Tests for the core file patches

These tests exercise the **patched** KNX integration, so they run inside a Home Assistant
core checkout, not in this repository.

```bash
git clone --depth 1 --branch <ha-version> https://github.com/home-assistant/core.git
cd core   # set up the dev environment as described by Home Assistant
python <this repo>/custom_components/knx_interworking/patches/knx_status_text_patch.py .
python <this repo>/custom_components/knx_interworking/patches/knx_cover_position_patch.py .
cp <this repo>/tests/core_patches/test_knx_patch_*.py tests/components/knx/
python -m pytest tests/components/knx
```

Expected: everything passes except `test_websocket.py::test_knx_get_schema[cover]` and
`[climate]` — their snapshots do not know the two fields the patches add to the UI schema.
Revert with `--revert` afterwards; the core files are then byte-identical again.

Run the scripts with the checkout's Python: the import check after writing needs an
interpreter that can import Home Assistant (it is skipped otherwise).

Expected on 2026.11 as well: `test_config_store.py::test_typed_config_storage_roundtrip[cover]` and
`[climate_setpoint_shift]` — the stored form now includes the added fields (`position_state_send: false`,
`ga_status_text: null`), which the hard-coded expectation does not know.

Last run (2026-12-30, all four patches applied, Python 3.14):
- Home Assistant 2027.1.0b0 — KNX suite plus the tests of this repository: 1413 passed, 4 expected differences (schema
  snapshots `[cover]` and `[climate]`, storage round trip `[cover]`, `test_suggestions_for_other_channels`). Reverting
  restores the core files byte for byte.
- Needed for 2027.1: variants for `const.py` hunk 0 and `cover.py` hunks 0, 1, 5 and 7 (`_KnxActorEntity`,
  `open_tilt_position`), and an import probe that only reads stdout (`cryptography` 51 warns on stderr).
- `test_cover_position_state_send_keeps_the_cause` checks that publishing does not replace the telegram context that
  2027.1 keeps for a travel. It is skipped on older versions.
- The checkout needs `pip install --no-deps ./packages/pytest-homeassistant` and
  `python -m script.translations develop --all`, otherwise hundreds of tests fail for other reasons.
- Home Assistant 2026.12.4 — not run again; the patched files are identical to those written by 0.10.5.

Earlier run (2026-12-01, all four patches applied, Python 3.14):
- Home Assistant 2026.12.0b0 — 934 passed; besides the 25 `test_llm_api.py` failures that also occur without the
  patches (test environment), 4 expected differences: the schema snapshots `[cover]` and `[climate]`, the storage round
  trip `[cover]`, and the new `test_entity_suggestions_existing_config.py::test_suggestions_for_other_channels` — all
  because the stored/suggested form now carries `position_state_send: false`. The two patch tests pass (8/8).
- Needed for 2026.12: an exact variant for `ga_position_state` (cover) and `ga_humidity_current` (climate), which now
  carry `dpa_state`. Without the climate variant the tolerant anchor of the 2026.11 variant matched `ga_humidity` in
  `WeatherKnxConfig` and inserted the field into the wrong class — `--status` still said `applied`, but the KNX climate
  platform failed to set up. Exact variants must come first in the list.

Last runs (2026-10-28, all three file patches applied, Python 3.14):
- Home Assistant 2026.11.0b0 — 770 passed; failures: the 2 schema snapshots and 2 storage round trips above,
  plus 6 in `test_llm_api.py` that fail the same way without the patches (test environment).
- Home Assistant 2026.10.4 — 653 passed; failures: the 2 schema snapshots, plus the same 6 in `test_llm_api.py`.

Checked 2026-11-02 against 2026.11.0b2: no change to the KNX Python code since b0 (only `knx-frontend`
2026.10.5.160528 → 2026.10.29.192948, which adds an optional `dptFollowsGroupAddress` selector option). All three
file patches apply cleanly; the b0 test run above still holds.
