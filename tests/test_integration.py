"""Tests run against the real Home Assistant core with a mocked ProfitEMS API."""

import copy
from datetime import timedelta
import json
from pathlib import Path

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_API_KEY, EntityCategory
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.profitems.const import API_URL, DOMAIN

from .conftest import INSTALLATION

KEY = "pems_klucz_testowy"


async def _setup(hass, aioclient_mock, body=INSTALLATION):
    aioclient_mock.get(API_URL, json=body)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=body["numerBramki"], data={CONF_API_KEY: KEY}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _state(hass, key, platform="sensor", serial=INSTALLATION["numerBramki"]):
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{serial}_{key}"
    )
    assert entity_id, key
    return hass.states.get(entity_id)


def _registry_entry(hass, key, platform="sensor", serial=INSTALLATION["numerBramki"]):
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{serial}_{key}")
    assert entity_id, key
    return registry.async_get(entity_id)


async def test_user_flow_creates_entry_and_trims_key(hass, aioclient_mock):
    aioclient_mock.get(API_URL, json=INSTALLATION)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: f"  {KEY} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ProfitEMS PE-00-TEST"
    assert result["data"] == {CONF_API_KEY: KEY}
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == f"Bearer {KEY}"


async def _flow_error(hass, aioclient_mock, **response):
    aioclient_mock.get(API_URL, **response)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: KEY})
    assert result["type"] is FlowResultType.FORM
    return result["errors"]["base"]


async def test_flow_invalid_key(hass, aioclient_mock):
    assert await _flow_error(hass, aioclient_mock, status=401) == "invalid_auth"


async def test_flow_rate_limited(hass, aioclient_mock):
    assert await _flow_error(hass, aioclient_mock, status=429) == "rate_limited"


async def test_flow_server_error(hass, aioclient_mock):
    assert await _flow_error(hass, aioclient_mock, status=500) == "cannot_connect"


async def test_flow_timeout(hass, aioclient_mock):
    assert await _flow_error(hass, aioclient_mock, exc=TimeoutError()) == "cannot_connect"


async def test_flow_unexpected_body(hass, aioclient_mock):
    assert await _flow_error(hass, aioclient_mock, json={"inne": 1}) == "cannot_connect"


async def test_same_installation_only_once(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_API_KEY: KEY})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_entities_show_api_values(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    assert entry.state is ConfigEntryState.LOADED
    assert float(_state(hass, "battery_level").state) == 74
    assert float(_state(hass, "pv_power").state) == 582
    assert float(_state(hass, "home_power").state) == 333
    assert float(_state(hass, "grid_power").state) == -11
    assert float(_state(hass, "battery_power").state) == -126
    assert float(_state(hass, "pv_surplus").state) == 249
    assert float(_state(hass, "rce_price").state) == 2.1941
    assert _state(hass, "rce_price").attributes["today"] == [0.7232] * 24
    assert _state(hass, "mode").state == "samokonsumpcja"
    assert _state(hass, "mode").attributes["plan"] == INSTALLATION["plan"]
    assert _state(hass, "connection").state == "online"
    assert _state(hass, "last_reading").state.startswith("2026-11-02T12:05:54")
    assert _state(hass, "pv_surplus_active", "binary_sensor").state == "on"
    assert _state(hass, "battery_full", "binary_sensor").state == "off"
    assert _state(hass, "control_active", "binary_sensor").state == "on"
    assert float(_state(hass, "pv_energy_today").state) == 14.2
    assert float(_state(hass, "home_energy_today").state) == 6.8
    assert float(_state(hass, "grid_import_today").state) == 0.9
    assert float(_state(hass, "grid_export_today").state) == 7.6
    assert float(_state(hass, "battery_charge_today").state) == 5.1
    assert float(_state(hass, "battery_discharge_today").state) == 2.4
    assert _state(hass, "pv_energy_today").attributes["state_class"] == "total_increasing"
    assert float(_state(hass, "value_today").state) == 6.42
    assert _state(hass, "value_today").attributes["state_class"] == "total"
    assert _state(hass, "value_today").attributes["last_reset"]
    assert _state(hass, "value_today").attributes["from_system"] == 2.32
    assert _state(hass, "mode").attributes["plan_today"] == INSTALLATION["planDoby"]
    assert _state(hass, "mode").attributes["plan_tomorrow"] is None
    assert _state(hass, "rce_price").attributes["prices_today"] == INSTALLATION["ceny"]["godzinyDzis"]


async def test_offline_installation_has_unknown_values(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["polaczenie"] = {"stan": "offline", "ostatniOdczyt": None, "pracaWyspowa": None}
    body["teraz"] = dict.fromkeys(body["teraz"])
    body["diagnostyka"] = None
    await _setup(hass, aioclient_mock, body)
    assert _state(hass, "battery_level").state == "unknown"
    assert _state(hass, "last_reading").state == "unknown"
    assert _state(hass, "connection").state == "offline"
    assert _state(hass, "island_mode", "binary_sensor").state == "unknown"


async def test_counters_the_brand_does_not_report_are_disabled(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["energiaDzis"] = {**dict.fromkeys(body["energiaDzis"]), "pvKwh": 18.4}
    await _setup(hass, aioclient_mock, body)
    registry = er.async_get(hass)
    pv = registry.async_get_entity_id("sensor", DOMAIN, f"{INSTALLATION['numerBramki']}_pv_energy_today")
    charge = registry.async_get_entity_id("sensor", DOMAIN, f"{INSTALLATION['numerBramki']}_battery_charge_today")
    assert registry.async_get(pv).disabled_by is None
    assert registry.async_get(charge).disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_older_api_without_new_fields_keeps_working(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    for key in (
        "diagnostyka",
        "obslugiwanaDiagnostyka",
        "energiaDzis",
        "wartoscDzis",
        "planDoby",
        "planJutro",
    ):
        del body[key]
    del body["teraz"]["wyjscieAwaryjneW"]
    for key in ("godzinyDzis", "godzinyJutro"):
        del body["ceny"][key]
    await _setup(hass, aioclient_mock, body)
    assert float(_state(hass, "battery_level").state) == 74
    assert er.async_get(hass).async_get(
        er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{INSTALLATION['numerBramki']}_pv_energy_today")
    ).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert _state(hass, "value_today").state == "unknown"
    assert _state(hass, "mode").attributes["plan_today"] == []
    assert _state(hass, "rce_price").attributes["prices_today"] is None


async def test_new_mode_from_api_does_not_break_sensor(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["system"]["tryb"] = "nowy_tryb"
    await _setup(hass, aioclient_mock, body)
    assert _state(hass, "mode").state == "nowy_tryb"


async def test_key_disabled_starts_reauth_and_new_key_recovers(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, status=401)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "reauth_confirm"

    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, json=INSTALLATION)
    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {CONF_API_KEY: "pems_nowy"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == "pems_nowy"
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_rejects_key_of_other_installation(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    result = await entry.start_reauth_flow(hass)
    aioclient_mock.clear_requests()
    other = copy.deepcopy(INSTALLATION)
    other["numerBramki"] = "PE-00-INNA"
    aioclient_mock.get(API_URL, json=other)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pems_inny"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_API_KEY] == KEY


async def test_rate_limit_keeps_entry_and_recovers(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, status=429, headers={"Retry-After": "30"})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert _state(hass, "pv_power").state == "unavailable"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_unload(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_key_never_reaches_logs(hass, aioclient_mock, caplog):
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, status=500)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert entry.data[CONF_API_KEY] not in caplog.text


DIAGNOSTIC_SENSOR_KEYS = (
    "grid_voltage_l1",
    "grid_voltage_l2",
    "grid_voltage_l3",
    "grid_frequency",
    "external_ct_power",
    "battery_voltage",
    "battery_current",
    "battery_temperature",
    "battery_health",
    "battery_cycles",
    "inverter_temperature",
    "inverter_output_power",
    "gen_power",
    "pv1_voltage",
    "pv1_current",
    "pv1_power",
    "pv2_voltage",
    "pv2_current",
    "pv2_power",
    "pv3_voltage",
    "pv3_current",
    "pv3_power",
    "pv4_voltage",
    "pv4_current",
    "pv4_power",
)


async def test_full_diagnostics_and_backup_power(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["teraz"]["wyjscieAwaryjneW"] = 410
    body["diagnostyka"]["pv"]["stringi"] = [
        {"nr": 1, "napiecieV": 392.4, "pradA": 4.8, "mocW": 1884},
        {"nr": 2, "napiecieV": 381.0, "pradA": 3.2, "mocW": 1219},
        {"nr": 3, "napiecieV": 370.5, "pradA": 2.1, "mocW": 778},
        {"nr": 4, "napiecieV": 365.2, "pradA": 1.9, "mocW": 694},
    ]
    await _setup(hass, aioclient_mock, body)

    expected_sensors = {
        "backup_power": (410, "W", "power", "measurement", None, 0),
        "grid_voltage_l1": (233.4, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "grid_voltage_l2": (234.1, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "grid_voltage_l3": (232.8, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "grid_frequency": (50.01, "Hz", "frequency", "measurement", EntityCategory.DIAGNOSTIC, 2),
        "external_ct_power": (-11, "W", "power", "measurement", EntityCategory.DIAGNOSTIC, 0),
        "battery_voltage": (53.2, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "battery_current": (10.0, "A", "current", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "battery_temperature": (23.5, "°C", "temperature", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "battery_health": (98, "%", None, "measurement", EntityCategory.DIAGNOSTIC, 0),
        "battery_cycles": (312, None, None, "total_increasing", EntityCategory.DIAGNOSTIC, 0),
        "inverter_temperature": (41.0, "°C", "temperature", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "inverter_output_power": (344, "W", "power", "measurement", EntityCategory.DIAGNOSTIC, 0),
        "gen_power": (0, "W", "power", "measurement", EntityCategory.DIAGNOSTIC, 0),
        "pv1_voltage": (392.4, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv1_current": (4.8, "A", "current", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv1_power": (1884, "W", "power", "measurement", EntityCategory.DIAGNOSTIC, 0),
        "pv2_voltage": (381.0, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv2_current": (3.2, "A", "current", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv2_power": (1219, "W", "power", "measurement", EntityCategory.DIAGNOSTIC, 0),
        "pv3_voltage": (370.5, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv3_current": (2.1, "A", "current", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv3_power": (778, "W", "power", "measurement", EntityCategory.DIAGNOSTIC, 0),
        "pv4_voltage": (365.2, "V", "voltage", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv4_current": (1.9, "A", "current", "measurement", EntityCategory.DIAGNOSTIC, 1),
        "pv4_power": (694, "W", "power", "measurement", EntityCategory.DIAGNOSTIC, 0),
    }

    serial = body["numerBramki"]
    for key, (val, unit, device_class, state_class, category, precision) in expected_sensors.items():
        reg = _registry_entry(hass, key)
        assert reg.unique_id == f"{serial}_{key}"
        assert reg.disabled_by is None
        assert reg.entity_category is category
        assert reg.options["sensor"]["suggested_display_precision"] == precision
        state = _state(hass, key)
        assert float(state.state) == val
        assert state.attributes.get("unit_of_measurement") == unit
        assert state.attributes.get("device_class") == device_class
        assert state.attributes.get("state_class") == state_class

    phase_reg = _registry_entry(hass, "grid_phase_loss", "binary_sensor")
    assert phase_reg.unique_id == f"{serial}_grid_phase_loss"
    assert phase_reg.disabled_by is None
    assert phase_reg.entity_category is EntityCategory.DIAGNOSTIC
    phase_state = _state(hass, "grid_phase_loss", "binary_sensor")
    assert phase_state.state == "off"
    assert phase_state.attributes.get("device_class") == "problem"


async def test_grid_phase_loss_states_and_default_disabled(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["diagnostyka"]["siec"]["brakFazy"] = True
    entry = await _setup(hass, aioclient_mock, body)
    assert _state(hass, "grid_phase_loss", "binary_sensor").state == "on"

    for brak_fazy, expected in ((False, "off"), (None, "unknown")):
        updated = copy.deepcopy(INSTALLATION)
        updated["diagnostyka"]["siec"]["brakFazy"] = brak_fazy
        aioclient_mock.clear_requests()
        aioclient_mock.get(API_URL, json=updated)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
        await hass.async_block_till_done()
        assert _state(hass, "grid_phase_loss", "binary_sensor").state == expected

    delayed = copy.deepcopy(INSTALLATION)
    delayed["polaczenie"]["stan"] = "opozniona"
    delayed["diagnostyka"] = None
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, json=delayed)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=122))
    await hass.async_block_till_done()
    assert _state(hass, "grid_phase_loss", "binary_sensor").state == "unknown"

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    unsupported = copy.deepcopy(INSTALLATION)
    unsupported["numerBramki"] = "PE-00-NO-PHASE-LOSS"
    unsupported["diagnostyka"]["siec"]["brakFazy"] = None
    unsupported["obslugiwanaDiagnostyka"].remove("siec.brakFazy")
    aioclient_mock.clear_requests()
    await _setup(hass, aioclient_mock, unsupported)
    assert (
        _registry_entry(hass, "grid_phase_loss", "binary_sensor", "PE-00-NO-PHASE-LOSS").disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )


async def test_pv_strings_matched_by_number_not_index(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["diagnostyka"]["pv"]["stringi"] = [
        {"nr": 2, "napiecieV": 390.0, "pradA": 4.0, "mocW": 1560}
    ]
    await _setup(hass, aioclient_mock, body)

    for suffix in ("voltage", "current", "power"):
        assert _registry_entry(hass, f"pv1_{suffix}").disabled_by is None
        assert _state(hass, f"pv1_{suffix}").state == "unknown"

    assert float(_state(hass, "pv2_voltage").state) == 390.0
    assert float(_state(hass, "pv2_current").state) == 4.0
    assert float(_state(hass, "pv2_power").state) == 1560


async def test_night_setup_enables_pv1_pv2_and_disables_pv3_pv4(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["diagnostyka"]["pv"]["stringi"] = []
    await _setup(hass, aioclient_mock, body)

    for nr in (1, 2):
        for suffix in ("voltage", "current", "power"):
            assert _registry_entry(hass, f"pv{nr}_{suffix}").disabled_by is None
            assert _state(hass, f"pv{nr}_{suffix}").state == "unknown"

    for nr in (3, 4):
        for suffix in ("voltage", "current", "power"):
            assert (
                _registry_entry(hass, f"pv{nr}_{suffix}").disabled_by
                is er.RegistryEntryDisabler.INTEGRATION
            )


async def test_day_setup_with_three_strings_enables_pv1_to_pv3_only(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    body["diagnostyka"]["pv"]["stringi"] = [
        {"nr": 1, "napiecieV": 395.0, "pradA": 3.0, "mocW": 1185},
        {"nr": 2, "napiecieV": 388.0, "pradA": 2.5, "mocW": 970},
        {"nr": 3, "napiecieV": 372.0, "pradA": 2.0, "mocW": 744},
    ]
    await _setup(hass, aioclient_mock, body)

    for nr in (1, 2, 3):
        for suffix in ("voltage", "current", "power"):
            assert _registry_entry(hass, f"pv{nr}_{suffix}").disabled_by is None
    assert float(_state(hass, "pv3_voltage").state) == 372.0
    assert float(_state(hass, "pv3_current").state) == 2.0
    assert float(_state(hass, "pv3_power").state) == 744

    for suffix in ("voltage", "current", "power"):
        assert (
            _registry_entry(hass, f"pv4_{suffix}").disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        )


async def test_partial_diagnostics_and_missing_backup_power_disable_null_entities(
    hass, aioclient_mock
):
    body = copy.deepcopy(INSTALLATION)
    body["teraz"]["wyjscieAwaryjneW"] = None
    body["diagnostyka"]["siec"]["mocPrzekladnikowZewnetrznychW"] = None
    body["diagnostyka"]["magazyn"]["kondycjaPct"] = None
    body["diagnostyka"]["magazyn"]["cykle"] = None
    body["diagnostyka"]["falownik"]["mocWyjsciowaW"] = None
    body["diagnostyka"]["falownik"]["mocPortuGenW"] = None
    for unsupported_path in (
        "teraz.wyjscieAwaryjneW",
        "siec.mocPrzekladnikowZewnetrznychW",
        "magazyn.kondycjaPct",
        "magazyn.cykle",
        "falownik.mocWyjsciowaW",
        "falownik.mocPortuGenW",
    ):
        body["obslugiwanaDiagnostyka"].remove(unsupported_path)
    await _setup(hass, aioclient_mock, body)

    for disabled_key in (
        "backup_power",
        "external_ct_power",
        "battery_health",
        "battery_cycles",
        "inverter_output_power",
        "gen_power",
    ):
        assert (
            _registry_entry(hass, disabled_key).disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        )

    for enabled_key in (
        "grid_voltage_l1",
        "grid_voltage_l2",
        "grid_voltage_l3",
        "grid_frequency",
        "battery_voltage",
        "battery_current",
        "battery_temperature",
        "inverter_temperature",
    ):
        assert _registry_entry(hass, enabled_key).disabled_by is None
        assert _state(hass, enabled_key).state != "unknown"
    assert _registry_entry(hass, "grid_phase_loss", "binary_sensor").disabled_by is None
    assert _state(hass, "grid_phase_loss", "binary_sensor").state == "off"


async def test_delayed_and_offline_initial_setup_keep_diagnostic_entities_enabled(
    hass, aioclient_mock
):
    always_enabled_when_no_diag = [
        k for k in DIAGNOSTIC_SENSOR_KEYS if not k.startswith(("pv3_", "pv4_"))
    ]

    delayed = copy.deepcopy(INSTALLATION)
    delayed["numerBramki"] = "PE-00-DELAYED"
    delayed["polaczenie"]["stan"] = "opozniona"
    delayed["diagnostyka"] = None
    delayed["teraz"]["wyjscieAwaryjneW"] = 260
    entry = await _setup(hass, aioclient_mock, delayed)

    for key in always_enabled_when_no_diag:
        assert _registry_entry(hass, key, serial="PE-00-DELAYED").disabled_by is None
        assert _state(hass, key, serial="PE-00-DELAYED").state == "unknown"
    assert (
        _registry_entry(hass, "grid_phase_loss", "binary_sensor", "PE-00-DELAYED").disabled_by
        is None
    )
    assert _state(hass, "grid_phase_loss", "binary_sensor", "PE-00-DELAYED").state == "unknown"
    assert _registry_entry(hass, "backup_power", serial="PE-00-DELAYED").disabled_by is None
    assert float(_state(hass, "backup_power", serial="PE-00-DELAYED").state) == 260
    for nr in (3, 4):
        for suffix in ("voltage", "current", "power"):
            assert (
                _registry_entry(hass, f"pv{nr}_{suffix}", serial="PE-00-DELAYED").disabled_by
                is er.RegistryEntryDisabler.INTEGRATION
            )

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    offline = copy.deepcopy(INSTALLATION)
    offline["numerBramki"] = "PE-00-OFFLINE"
    offline["polaczenie"] = {"stan": "offline", "ostatniOdczyt": None, "pracaWyspowa": None}
    offline["teraz"] = dict.fromkeys(offline["teraz"])
    offline["diagnostyka"] = None
    aioclient_mock.clear_requests()
    await _setup(hass, aioclient_mock, offline)

    for key in (*always_enabled_when_no_diag, "backup_power"):
        assert _registry_entry(hass, key, serial="PE-00-OFFLINE").disabled_by is None
        assert _state(hass, key, serial="PE-00-OFFLINE").state == "unknown"
    assert (
        _registry_entry(hass, "grid_phase_loss", "binary_sensor", "PE-00-OFFLINE").disabled_by
        is None
    )
    assert _state(hass, "grid_phase_loss", "binary_sensor", "PE-00-OFFLINE").state == "unknown"


async def test_online_to_delayed_transition_sets_diagnostics_unknown_keeps_backup_power(
    hass, aioclient_mock
):
    await _setup(hass, aioclient_mock)
    assert float(_state(hass, "backup_power").state) == 180
    assert float(_state(hass, "grid_voltage_l1").state) == 233.4
    assert float(_state(hass, "pv1_power").state) == 392
    assert _state(hass, "grid_phase_loss", "binary_sensor").state == "off"

    delayed = copy.deepcopy(INSTALLATION)
    delayed["polaczenie"]["stan"] = "opozniona"
    delayed["diagnostyka"] = None
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, json=delayed)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    for key in [k for k in DIAGNOSTIC_SENSOR_KEYS if not k.startswith(("pv3_", "pv4_"))]:
        assert _state(hass, key).state == "unknown"
    assert _state(hass, "grid_phase_loss", "binary_sensor").state == "unknown"
    assert float(_state(hass, "backup_power").state) == 180


async def test_older_server_without_diagnostyka_and_backup_power(hass, aioclient_mock):
    body = copy.deepcopy(INSTALLATION)
    del body["diagnostyka"]
    del body["obslugiwanaDiagnostyka"]
    del body["teraz"]["wyjscieAwaryjneW"]
    entry = await _setup(hass, aioclient_mock, body)

    assert entry.state is ConfigEntryState.LOADED
    assert float(_state(hass, "battery_level").state) == 74
    assert float(_state(hass, "pv_power").state) == 582

    for key in (
        "backup_power",
        *(k for k in DIAGNOSTIC_SENSOR_KEYS if not k.startswith(("pv3_", "pv4_"))),
    ):
        assert _registry_entry(hass, key).disabled_by is None
        assert _state(hass, key).state == "unknown"

    assert _registry_entry(hass, "grid_phase_loss", "binary_sensor").disabled_by is None
    assert _state(hass, "grid_phase_loss", "binary_sensor").state == "unknown"

    for nr in (3, 4):
        for suffix in ("voltage", "current", "power"):
            assert (
                _registry_entry(hass, f"pv{nr}_{suffix}").disabled_by
                is er.RegistryEntryDisabler.INTEGRATION
            )


async def test_040_power_sensors_signed_zero_and_server_030_compat(hass, aioclient_mock):
    body_030 = copy.deepcopy(INSTALLATION)
    body_030["numerBramki"] = "PE-00-044"
    del body_030["obslugiwanaDiagnostyka"]
    del body_030["diagnostyka"]["siec"]["mocPrzekladnikowZewnetrznychW"]
    del body_030["diagnostyka"]["falownik"]["mocWyjsciowaW"]
    del body_030["diagnostyka"]["falownik"]["mocPortuGenW"]
    await _setup(hass, aioclient_mock, body_030)

    for key in ("external_ct_power", "inverter_output_power", "gen_power"):
        assert _registry_entry(hass, key, serial="PE-00-044").disabled_by is None
        assert _state(hass, key, serial="PE-00-044").state == "unknown"

    upgraded = copy.deepcopy(INSTALLATION)
    upgraded["numerBramki"] = "PE-00-044"
    upgraded["diagnostyka"]["siec"]["mocPrzekladnikowZewnetrznychW"] = -1650
    upgraded["diagnostyka"]["falownik"]["mocWyjsciowaW"] = -45
    upgraded["diagnostyka"]["falownik"]["mocPortuGenW"] = 1905
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, json=upgraded)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    assert float(_state(hass, "external_ct_power", serial="PE-00-044").state) == -1650
    assert float(_state(hass, "inverter_output_power", serial="PE-00-044").state) == -45
    assert float(_state(hass, "gen_power", serial="PE-00-044").state) == 1905


async def test_incomplete_sample_keeps_supported_entities_enabled_and_disables_unsupported(
    hass, aioclient_mock
):
    partial = copy.deepcopy(INSTALLATION)
    partial["numerBramki"] = "PE-00-044"
    # Simulate an incomplete Modbus cycle where batch 625..675 timed out, while 586..591 and 616..618 arrived.
    partial["teraz"] = {
        "socPct": 79,
        "pvW": None,
        "domW": None,
        "siecW": None,
        "bateriaW": 734,
        "wyjscieAwaryjneW": None,
    }
    partial["diagnostyka"]["siec"]["mocPrzekladnikowZewnetrznychW"] = 11
    partial["diagnostyka"]["falownik"]["mocWyjsciowaW"] = None
    partial["diagnostyka"]["falownik"]["mocPortuGenW"] = None
    partial["diagnostyka"]["magazyn"]["kondycjaPct"] = None
    partial["diagnostyka"]["magazyn"]["cykle"] = None
    partial["obslugiwanaDiagnostyka"] = [
        path
        for path in INSTALLATION["obslugiwanaDiagnostyka"]
        if path not in ("magazyn.kondycjaPct", "magazyn.cykle")
    ]
    await _setup(hass, aioclient_mock, partial)

    for supported_key in (
        "backup_power",
        "external_ct_power",
        "inverter_output_power",
        "gen_power",
        "battery_voltage",
        "battery_current",
        "battery_temperature",
        "inverter_temperature",
    ):
        assert _registry_entry(hass, supported_key, serial="PE-00-044").disabled_by is None
    assert _state(hass, "inverter_output_power", serial="PE-00-044").state == "unknown"
    assert _state(hass, "gen_power", serial="PE-00-044").state == "unknown"
    assert _state(hass, "backup_power", serial="PE-00-044").state == "unknown"
    assert float(_state(hass, "external_ct_power", serial="PE-00-044").state) == 11

    for unsupported_key in ("battery_health", "battery_cycles"):
        assert (
            _registry_entry(hass, unsupported_key, serial="PE-00-044").disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        )

    complete = copy.deepcopy(INSTALLATION)
    complete["numerBramki"] = "PE-00-044"
    complete["obslugiwanaDiagnostyka"] = partial["obslugiwanaDiagnostyka"]
    complete["teraz"]["wyjscieAwaryjneW"] = 315
    complete["diagnostyka"]["falownik"]["mocWyjsciowaW"] = 1193
    complete["diagnostyka"]["falownik"]["mocPortuGenW"] = 0
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, json=complete)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    assert float(_state(hass, "backup_power", serial="PE-00-044").state) == 315
    assert float(_state(hass, "inverter_output_power", serial="PE-00-044").state) == 1193
    assert float(_state(hass, "gen_power", serial="PE-00-044").state) == 0


async def test_offline_setup_with_supported_list_disables_unsupported_brand_fields(
    hass, aioclient_mock
):
    offline_fox = copy.deepcopy(INSTALLATION)
    offline_fox["numerBramki"] = "PE-00-FOX"
    offline_fox["polaczenie"] = {"stan": "offline", "ostatniOdczyt": None, "pracaWyspowa": None}
    offline_fox["teraz"] = dict.fromkeys(offline_fox["teraz"])
    offline_fox["diagnostyka"] = None
    offline_fox["obslugiwanaDiagnostyka"] = ["falownik.temperaturaC"]
    await _setup(hass, aioclient_mock, offline_fox)

    assert _registry_entry(hass, "inverter_temperature", serial="PE-00-FOX").disabled_by is None
    for disabled_key in (
        "backup_power",
        "grid_voltage_l1",
        "grid_frequency",
        "external_ct_power",
        "battery_voltage",
        "battery_temperature",
        "inverter_output_power",
        "gen_power",
    ):
        assert (
            _registry_entry(hass, disabled_key, serial="PE-00-FOX").disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        )
    assert (
        _registry_entry(hass, "grid_phase_loss", "binary_sensor", "PE-00-FOX").disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )


async def test_reenables_integration_disabled_entities_from_030_preserving_user_disabled(
    hass, aioclient_mock
):
    # Step 1: older server without obslugiwanaDiagnostyka had an incomplete sample,
    # causing integration-level disablement of supported entities.
    legacy_partial = copy.deepcopy(INSTALLATION)
    legacy_partial["numerBramki"] = "PE-00-044"
    del legacy_partial["obslugiwanaDiagnostyka"]
    legacy_partial["teraz"]["wyjscieAwaryjneW"] = None
    legacy_partial["diagnostyka"]["siec"]["brakFazy"] = None
    legacy_partial["diagnostyka"]["falownik"]["temperaturaC"] = None
    legacy_partial["diagnostyka"]["falownik"]["mocWyjsciowaW"] = None
    legacy_partial["diagnostyka"]["magazyn"]["cykle"] = None
    entry = await _setup(hass, aioclient_mock, legacy_partial)

    for key in ("backup_power", "inverter_temperature", "inverter_output_power", "battery_cycles"):
        assert (
            _registry_entry(hass, key, serial="PE-00-044").disabled_by
            is er.RegistryEntryDisabler.INTEGRATION
        )
    assert (
        _registry_entry(hass, "grid_phase_loss", "binary_sensor", "PE-00-044").disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )

    # User explicitly disables external_ct_power in Home Assistant UI.
    registry = er.async_get(hass)
    ext_ct_id = _registry_entry(hass, "external_ct_power", serial="PE-00-044").entity_id
    registry.async_update_entity(ext_ct_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()

    # Step 2: reload against upgraded server providing obslugiwanaDiagnostyka (even while sample is still partial).
    upgraded_partial = copy.deepcopy(legacy_partial)
    upgraded_partial["obslugiwanaDiagnostyka"] = [
        path
        for path in INSTALLATION["obslugiwanaDiagnostyka"]
        if path not in ("magazyn.kondycjaPct", "magazyn.cykle")
    ]
    upgraded_partial["diagnostyka"]["falownik"]["mocWyjsciowaW"] = 1420
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, json=upgraded_partial)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    # Supported entities disabled by INTEGRATION are automatically re-enabled.
    for key in ("backup_power", "inverter_temperature", "inverter_output_power"):
        assert _registry_entry(hass, key, serial="PE-00-044").disabled_by is None
    assert _registry_entry(hass, "grid_phase_loss", "binary_sensor", "PE-00-044").disabled_by is None
    assert float(_state(hass, "inverter_output_power", serial="PE-00-044").state) == 1420

    # Entities unsupported by the inverter family remain disabled by INTEGRATION.
    assert (
        _registry_entry(hass, "battery_cycles", serial="PE-00-044").disabled_by
        is er.RegistryEntryDisabler.INTEGRATION
    )
    # User choice (disabled_by USER) is strictly preserved.
    assert (
        _registry_entry(hass, "external_ct_power", serial="PE-00-044").disabled_by
        is er.RegistryEntryDisabler.USER
    )

    # Advance past the 30-second registry reload timer and 60-second poll interval.
    aioclient_mock.clear_requests()
    aioclient_mock.get(API_URL, json=upgraded_partial)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert float(_state(hass, "inverter_output_power", serial="PE-00-044").state) == 1420


def test_translations_and_manifest_version():
    comp_dir = Path(__file__).resolve().parents[1] / "custom_components" / "profitems"
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    manifest = json.loads((comp_dir / "manifest.json").read_text(encoding="utf-8"))
    strings = json.loads((comp_dir / "strings.json").read_text(encoding="utf-8"))
    en = json.loads((comp_dir / "translations" / "en.json").read_text(encoding="utf-8"))
    pl = json.loads((comp_dir / "translations" / "pl.json").read_text(encoding="utf-8"))

    assert manifest["version"] == "0.4.0"
    assert strings == en
    assert "\u2014" not in readme

    new_sensor_keys = {"backup_power", *DIAGNOSTIC_SENSOR_KEYS}
    assert len(new_sensor_keys) == 26

    for data in (strings, en, pl):
        text = json.dumps(data, ensure_ascii=False)
        assert "\u2014" not in text
        sensor_trans = data["entity"]["sensor"]
        binary_trans = data["entity"]["binary_sensor"]
        for key in new_sensor_keys:
            assert key in sensor_trans
            assert sensor_trans[key].get("name")
        assert "grid_phase_loss" in binary_trans
        assert binary_trans["grid_phase_loss"].get("name")

    assert set(pl["entity"]["sensor"]) == set(en["entity"]["sensor"])
    assert set(pl["entity"]["binary_sensor"]) == set(en["entity"]["binary_sensor"])
