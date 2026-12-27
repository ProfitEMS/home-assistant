"""Tests for the ProfitEMS read-only LLM tools."""

import ast
import copy
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.const import CONF_API_KEY
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er, llm
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.profitems.const import API_URL, DOMAIN

from .conftest import INSTALLATION

# The tools need Home Assistant 2026.8; older versions run only the integration tests.
pytest.importorskip("homeassistant.components.llm")

from custom_components.profitems import llm as profitems_llm  # noqa: E402

HAS_TOOL_RESULT = hasattr(llm, "ToolResult")
try:
    from probatio import to_openapi
except ImportError:
    from voluptuous_openapi import convert as to_openapi

KEY = "pems_tajny_klucz_testowy"
SECOND_KEY = "pems_drugi_klucz_testowy"

BASE_TIME = datetime(2026, 11, 2, 12, 10, 54, tzinfo=UTC)


def _llm_context(
    assistant: str = "conversation", language: str = "pl"
) -> llm.LLMContext:
    """Create a standard Assist LLM context."""
    return llm.LLMContext(
        platform="test_platform",
        context=Context(),
        language=language,
        assistant=assistant,
        device_id=None,
    )


async def _call(api: llm.APIInstance, tool_input: llm.ToolInput) -> SimpleNamespace:
    """Call a tool and return data and error the same way on every supported version."""
    result = await api.async_call_tool(tool_input)
    if HAS_TOOL_RESULT:
        assert isinstance(result, llm.ToolResult)
        return SimpleNamespace(data=result.data, error=result.error)
    assert isinstance(result, dict)
    return SimpleNamespace(data=result, error="error" in result)


async def _setup_llm_stack(hass: HomeAssistant) -> None:
    """Set up core components required for Assist LLM API discovery."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "llm", {})


async def _setup_entry(
    hass: HomeAssistant,
    aioclient_mock,
    body: dict | None = None,
    *,
    title: str | None = None,
    api_key: str = KEY,
) -> MockConfigEntry:
    """Set up a ProfitEMS config entry with mocked API data."""
    payload = copy.deepcopy(INSTALLATION if body is None else body)
    serial = payload["numerBramki"]
    aioclient_mock.get(API_URL, json=payload)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=serial,
        title=title if title is not None else f"ProfitEMS {serial}",
        data={CONF_API_KEY: api_key},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _expose_keys(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    keys: tuple[str, ...] | list[str] | None = None,
    *,
    assistant: str = "conversation",
    expose: bool = True,
) -> None:
    """Expose selected or all enabled ProfitEMS entities of a config entry."""
    registry = er.async_get(hass)
    serial = entry.unique_id
    for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.disabled_by is not None:
            continue
        if keys is not None:
            prefix = f"{serial}_"
            key = (
                reg_entry.unique_id.removeprefix(prefix)
                if reg_entry.unique_id.startswith(prefix)
                else reg_entry.unique_id
            )
            if key not in keys:
                continue
        async_expose_entity(hass, assistant, reg_entry.entity_id, expose)


def _make_hourly_rce(
    start_utc: datetime, prices: list[float | None]
) -> list[dict[str, object]]:
    """Generate consecutive 1-hour UTC intervals for RCE price payloads."""
    items: list[dict[str, object]] = []
    for idx, price in enumerate(prices):
        slot_start = start_utc + timedelta(hours=idx)
        slot_end = slot_start + timedelta(hours=1)
        items.append(
            {
                "od": slot_start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "do": slot_end.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "cena": price,
            }
        )
    return items


async def test_no_tools_when_no_entities_exposed(hass: HomeAssistant, aioclient_mock):
    """When no ProfitEMS entity is exposed, the integration contributes nothing."""
    await _setup_llm_stack(hass)
    await _setup_entry(hass, aioclient_mock)
    ctx = _llm_context()

    assert profitems_llm.async_get_tools(hass, ctx, llm.LLM_API_ASSIST) is None

    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    assert not any(tool.name.startswith(f"{DOMAIN}__") for tool in api.tools)


async def test_only_assist_api_supported(hass: HomeAssistant, aioclient_mock):
    """Tools are contributed exclusively to the Assist API."""
    await _setup_llm_stack(hass)
    entry = await _setup_entry(hass, aioclient_mock)
    _expose_keys(hass, entry)
    ctx = _llm_context()

    assert profitems_llm.async_get_tools(hass, ctx, "homeassistant") is None
    assert profitems_llm.async_get_tools(hass, ctx, "other_api") is None
    assert profitems_llm.async_get_tools(hass, ctx, llm.LLM_API_ASSIST) is not None


async def test_tools_metadata_annotations_openapi_and_prompt(
    hass: HomeAssistant, aioclient_mock, caplog: pytest.LogCaptureFixture
):
    """Verify tool names, integration tag, read-only annotations, schema and prompt."""
    await _setup_llm_stack(hass)
    entry = await _setup_entry(hass, aioclient_mock)
    _expose_keys(hass, entry)
    ctx = _llm_context()

    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    tools = {
        tool.name: tool
        for tool in api.tools
        if tool.name.startswith(f"{DOMAIN}__")
    }
    assert set(tools) == {
        "profitems__get_status",
        "profitems__get_plan",
        "profitems__get_rce_prices",
    }

    has_annotations = hasattr(llm, "ToolAnnotations")
    for tool in tools.values():
        assert tool.integration == DOMAIN
        if has_annotations:
            assert tool.annotations == llm.ToolAnnotations(
                read_only=True,
                destructive=False,
                idempotent=True,
                open_world=False,
            )
        assert tool.title
        assert tool.description
        schema = to_openapi(
            tool.parameters,
            custom_serializer=api.custom_serializer,
            **({"openapi_version": "3.1.0"} if HAS_TOOL_RESULT else {}),
        )
        assert "properties" in schema

    # MCP clients see only tool descriptions, so the sign conventions must be there too.
    status_description = tools["profitems__get_status"].description
    assert "battery_power_w is negative when charging" in status_description
    assert "grid_power_w is positive when importing" in status_description
    assert "backup_power_w is already included in home_power_w" in status_description

    prompt = api.api_prompt.lower()
    assert "\u2014" not in api.api_prompt
    assert "grid" in prompt and "positive" in prompt and "negative" in prompt
    assert "battery" in prompt and "charging" in prompt and "discharging" in prompt
    assert "backup" in prompt and "home" in prompt
    assert "rce" in prompt and "net" in prompt and "export" in prompt
    assert "saving" in prompt
    assert "read-only" in prompt and "profitems" in prompt

    profitems_logs = " ".join(
        record.getMessage().lower()
        for record in caplog.records
        if "profitems" in record.getMessage().lower()
        or "profitems" in record.name.lower()
    )
    assert "deprecated" not in profitems_logs
    assert "without an integration" not in profitems_logs
    assert "not prefixed" not in profitems_logs


async def test_get_status_full_data_no_network_calls_no_secrets(
    hass: HomeAssistant, aioclient_mock
):
    """Status tool reads cached coordinator data without HTTP calls or secret leaks."""
    await _setup_llm_stack(hass)
    entry = await _setup_entry(hass, aioclient_mock)
    _expose_keys(hass, entry)
    aioclient_mock.clear_requests()

    ctx = _llm_context()
    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        result = await _call(
            api,
            # Some models send null for optional parameters.
            llm.ToolInput(tool_name="profitems__get_status", tool_args={"installation": None}),
        )

    assert result.error is False
    assert len(aioclient_mock.mock_calls) == 0

    data = result.data
    assert data["installation"] == "ProfitEMS"
    assert data["timezone"] == "Europe/Warsaw"
    assert data["connection"]["status"] == "online"
    assert data["connection"]["last_reading"] == "2026-11-02T13:05:54+01:00"
    assert data["connection"]["data_age_minutes"] == 5.0
    assert data["connection"]["stale"] is False
    assert data["connection"]["island_mode"] is False

    assert data["now"]["battery_soc_pct"] == 74
    assert data["now"]["pv_power_w"] == 582
    assert data["now"]["home_power_w"] == 333
    assert data["now"]["backup_power_w"] == 180
    assert data["now"]["grid_power_w"] == -11
    assert data["now"]["battery_power_w"] == -126
    assert data["now"]["pv_surplus_w"] == 249

    assert data["signals"]["pv_surplus_active"] is True
    assert data["signals"]["battery_full"] is False
    assert data["system"]["control_active"] is True
    assert data["system"]["mode"] == "samokonsumpcja"
    assert data["system"]["mode_description"]
    assert data["system"]["mode_since"] == "2026-11-02T04:00:51+01:00"

    assert data["energy_today"]["pv_kwh"] == 14.2
    assert data["energy_today"]["home_kwh"] == 6.8
    assert data["energy_today"]["grid_import_kwh"] == 0.9
    assert data["energy_today"]["grid_export_kwh"] == 7.6
    assert data["energy_today"]["battery_charge_kwh"] == 5.1
    assert data["energy_today"]["battery_discharge_kwh"] == 2.4

    assert data["value_today"]["total_pln"] == 6.42
    assert data["value_today"]["from_panels_pln"] == 4.1
    assert data["value_today"]["from_system_pln"] == 2.32
    assert data["value_today"]["export_revenue_pln"] == 1.85
    assert data["value_today"]["data_coverage_pct"] == 97
    assert data["value_today"]["calculated_at"] == "2026-11-02T13:20:04+01:00"

    serialized = json.dumps(data, ensure_ascii=False)
    assert KEY not in serialized
    assert "pems_" not in serialized
    assert INSTALLATION["numerBramki"] not in serialized


async def test_privacy_filters_unexposed_fields_and_tools(
    hass: HomeAssistant, aioclient_mock
):
    """Only fields corresponding to exposed entities are returned; unexposed tools stay hidden."""
    await _setup_llm_stack(hass)
    entry = await _setup_entry(hass, aioclient_mock, title="Dom")
    _expose_keys(hass, entry, ["battery_level", "pv_power"])
    aioclient_mock.clear_requests()

    ctx = _llm_context()
    tools_result = profitems_llm.async_get_tools(hass, ctx, llm.LLM_API_ASSIST)
    assert tools_result is not None
    assert [tool.name for tool in tools_result.tools] == ["profitems__get_status"]

    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        result = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )

    assert result.error is False
    data = result.data
    assert data["installation"] == "Dom"
    assert data["now"] == {"battery_soc_pct": 74, "pv_power_w": 582}
    assert "home_power_w" not in data["now"]
    assert "value_today" not in data
    assert "energy_today" not in data
    assert "system" not in data
    assert data["connection"]["status"] == "online"
    assert "island_mode" not in data["connection"]
    assert "value_today" in data["unexposed_sections"]

    # Unexposing all entities after tool discovery blocks call-time access.
    _expose_keys(hass, entry, ["battery_level", "pv_power"], expose=False)
    revoked = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
    )
    assert revoked.error is True
    assert len(aioclient_mock.mock_calls) == 0


async def test_get_plan_today_missing_tomorrow_and_with_tomorrow(
    hass: HomeAssistant, aioclient_mock
):
    """Plan tool describes modes in words and reports missing tomorrow or observation mode explicitly."""
    await _setup_llm_stack(hass)
    body = copy.deepcopy(INSTALLATION)
    body["plan"] = [
        {"od": "13:08", "do": "18:00", "tryb": "ladowanie_ograniczone"},
        {"od": "18:00", "do": "20:00", "tryb": "sprzedaz"},
        {"od": "20:00", "do": "24:00", "tryb": "nowy_tryb_v1"},
    ]
    body["planDoby"] = [
        {"od": "00:00", "do": "06:00", "tryb": "rezerwa"},
        {"od": "06:00", "do": "18:00", "tryb": "ladowanie_ograniczone"},
        {"od": "18:00", "do": "20:00", "tryb": "sprzedaz"},
        {"od": "20:00", "do": "24:00", "tryb": "nowy_tryb_v1"},
    ]
    body["planJutro"] = None

    entry = await _setup_entry(hass, aioclient_mock, body)
    _expose_keys(hass, entry, ["mode", "control_active"])
    aioclient_mock.clear_requests()

    ctx = _llm_context()
    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        result = await _call(
            api, llm.ToolInput(tool_name="profitems__get_plan", tool_args={})
        )

    assert result.error is False
    assert len(aioclient_mock.mock_calls) == 0

    data = result.data
    assert data["installation"] == "ProfitEMS"
    assert data["control_active"] is True
    assert data["current_mode"]["mode"] == "samokonsumpcja"
    assert data["current_mode"]["description"]
    assert len(data["today_remaining"]) == 3
    assert data["today_remaining"][0]["from"] == "13:08"
    assert data["today_remaining"][0]["to"] == "18:00"
    assert data["today_remaining"][0]["mode"] == "ladowanie_ograniczone"
    assert data["today_remaining"][0]["label"]
    assert data["today_remaining"][0]["description"]
    # Unknown future mode from API v1 does not fail.
    assert data["today_remaining"][2]["mode"] == "nowy_tryb_v1"
    assert data["tomorrow_available"] is False
    assert data["tomorrow"] is None
    assert "22:00" in data["tomorrow_note"]
    assert "connection" not in data
    assert data["stale"] is False

    serialized = json.dumps(data, ensure_ascii=False)
    assert KEY not in serialized
    assert body["numerBramki"] not in serialized

    # Now update coordinator cache with tomorrow's plan and verify.
    with_tomorrow = copy.deepcopy(body)
    with_tomorrow["planJutro"] = [
        {"od": "00:00", "do": "06:00", "tryb": "ladowanie_z_sieci"},
        {"od": "06:00", "do": "24:00", "tryb": "samokonsumpcja"},
    ]
    entry.runtime_data.async_set_updated_data(with_tomorrow)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        result2 = await _call(
            api, llm.ToolInput(tool_name="profitems__get_plan", tool_args={})
        )
    assert result2.error is False
    assert result2.data["tomorrow_available"] is True
    assert len(result2.data["tomorrow"]) == 2
    assert result2.data["tomorrow"][0]["mode"] == "ladowanie_z_sieci"
    assert result2.data["tomorrow"][0]["description"]

    # Observation mode (control disabled).
    observation = copy.deepcopy(body)
    observation["system"] = {
        "sterowanieAktywne": False,
        "tryb": "obserwacja",
        "trybOd": "2026-11-02T00:00:00.000Z",
    }
    observation["plan"] = []
    observation["planDoby"] = []
    entry.runtime_data.async_set_updated_data(observation)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        result3 = await _call(
            api, llm.ToolInput(tool_name="profitems__get_plan", tool_args={})
        )
    assert result3.error is False
    assert result3.data["control_active"] is False
    assert result3.data["today_remaining"] == []
    assert "observation" in result3.data["today_note"].lower()
    # Without active control the server never sends tomorrow's plan.
    assert "22:00" not in result3.data["tomorrow_note"]
    assert "not actively" in result3.data["tomorrow_note"]
    assert len(aioclient_mock.mock_calls) == 0


async def test_get_rce_prices_normal_day_missing_tomorrow_and_negative_prices(
    hass: HomeAssistant, aioclient_mock
):
    """RCE prices handle negative/zero values, None gaps, and missing tomorrow explicitly."""
    await _setup_llm_stack(hass)
    prices_today: list[float | None] = [0.40 + 0.01 * i for i in range(24)]
    prices_today[3] = -0.05  # negative RCE price
    prices_today[4] = 0.0    # valid zero price
    prices_today[5] = None   # missing hour must remain None, never 0
    prices_today[19] = 1.25

    body = copy.deepcopy(INSTALLATION)
    body["ceny"] = {
        "jednostka": "zł/kWh netto",
        "teraz": 0.53,
        "dzis": prices_today,
        "jutro": None,
        "godzinyDzis": _make_hourly_rce(datetime(2026, 11, 1, 23, 0, tzinfo=UTC), prices_today),
        "godzinyJutro": None,
    }
    entry = await _setup_entry(hass, aioclient_mock, body)
    _expose_keys(hass, entry, ["rce_price"])
    aioclient_mock.clear_requests()

    ctx = _llm_context()
    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        result = await _call(
            api, llm.ToolInput(tool_name="profitems__get_rce_prices", tool_args={})
        )

    assert result.error is False
    assert len(aioclient_mock.mock_calls) == 0

    data = result.data
    assert data["current_price_pln_kwh"] == 0.53
    assert data["today_available"] is True
    assert data["today"]["date"] == "2026-11-02"
    assert data["today"]["hours_count"] == 24
    assert data["today"]["hours"][3]["hour"] == "03:00-04:00"
    assert data["today"]["hours"][3]["price_pln_kwh"] == -0.05
    assert data["today"]["hours"][4]["price_pln_kwh"] == 0.0
    assert data["today"]["hours"][5]["price_pln_kwh"] is None
    assert data["today"]["cheapest"] == {
        "price_pln_kwh": -0.05,
        "hours": ["03:00-04:00"],
    }
    assert data["today"]["most_expensive"] == {
        "price_pln_kwh": 1.25,
        "hours": ["19:00-20:00"],
    }
    assert data["tomorrow_available"] is False
    assert data["tomorrow"] is None
    assert "afternoon" in data["tomorrow_note"].lower()

    serialized = json.dumps(data, ensure_ascii=False)
    assert KEY not in serialized
    assert body["numerBramki"] not in serialized

    # Verify tomorrow prices when published by PSE.
    prices_tomorrow: list[float | None] = [0.35 + 0.02 * i for i in range(24)]
    prices_tomorrow[12] = 0.08
    prices_tomorrow[18] = 1.40
    with_tomorrow = copy.deepcopy(body)
    with_tomorrow["ceny"]["jutro"] = prices_tomorrow
    with_tomorrow["ceny"]["godzinyJutro"] = _make_hourly_rce(
        datetime(2026, 11, 2, 23, 0, tzinfo=UTC), prices_tomorrow
    )
    entry.runtime_data.async_set_updated_data(with_tomorrow)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        res_tomorrow = await _call(
            api, llm.ToolInput(tool_name="profitems__get_rce_prices", tool_args={})
        )
    assert res_tomorrow.error is False
    assert res_tomorrow.data["tomorrow_available"] is True
    assert res_tomorrow.data["tomorrow"]["date"] == "2026-11-03"
    assert res_tomorrow.data["tomorrow"]["hours_count"] == 24
    assert res_tomorrow.data["tomorrow"]["cheapest"] == {
        "price_pln_kwh": 0.08,
        "hours": ["12:00-13:00"],
    }
    assert res_tomorrow.data["tomorrow"]["most_expensive"] == {
        "price_pln_kwh": 1.40,
        "hours": ["18:00-19:00"],
    }

    # The current price follows the clock, also when the cached data is an hour old.
    entry.runtime_data.last_update_success = False
    with patch(
        "custom_components.profitems.llm.dt_util.utcnow",
        return_value=BASE_TIME + timedelta(hours=1),
    ):
        res_next_hour = await _call(
            api, llm.ToolInput(tool_name="profitems__get_rce_prices", tool_args={})
        )
    entry.runtime_data.last_update_success = True
    assert res_next_hour.data["current_price_pln_kwh"] == prices_today[14]
    assert res_next_hour.data["stale"] is True
    assert "failed" in res_next_hour.data["data_freshness_note"]
    assert len(aioclient_mock.mock_calls) == 0


async def test_get_rce_prices_dst_23h_and_25h_days(hass: HomeAssistant, aioclient_mock):
    """RCE prices handle Polish spring-forward (23 h) and fall-back (25 h) days."""
    await _setup_llm_stack(hass)
    # Spring forward: 2026-03-29 in Europe/Warsaw (starts 2026-03-28T23:00Z, 23 hours).
    prices_23 = [round(0.30 + 0.02 * i, 4) for i in range(23)]
    prices_23[1] = 0.10  # 01:00-02:00 (+01:00)
    prices_23[18] = 0.99

    body_23 = copy.deepcopy(INSTALLATION)
    body_23["polaczenie"]["ostatniOdczyt"] = "2026-03-29T10:00:00.000Z"
    body_23["ceny"] = {
        "jednostka": "zł/kWh netto",
        "teraz": 0.42,
        "dzis": prices_23,
        "jutro": None,
        "godzinyDzis": _make_hourly_rce(datetime(2026, 3, 28, 23, 0, tzinfo=UTC), prices_23),
        "godzinyJutro": None,
    }
    entry = await _setup_entry(hass, aioclient_mock, body_23)
    _expose_keys(hass, entry, ["rce_price"])
    aioclient_mock.clear_requests()

    ctx = _llm_context()
    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch(
        "custom_components.profitems.llm.dt_util.utcnow",
        return_value=datetime(2026, 3, 29, 10, 5, tzinfo=UTC),
    ):
        res_23 = await _call(
            api, llm.ToolInput(tool_name="profitems__get_rce_prices", tool_args={})
        )

    assert res_23.error is False
    today_23 = res_23.data["today"]
    assert today_23["date"] == "2026-03-29"
    assert today_23["hours_count"] == 23
    labels_23 = [h["hour"] for h in today_23["hours"]]
    assert "02:00-03:00" not in labels_23
    assert labels_23[0] == "00:00-01:00"
    assert labels_23[1] == "01:00-02:00"
    assert labels_23[2] == "03:00-04:00"
    assert labels_23[-1] == "23:00-24:00"
    assert today_23["hours"][1]["start"] == "2026-03-29T01:00:00+01:00"
    assert today_23["hours"][2]["start"] == "2026-03-29T03:00:00+02:00"
    assert today_23["cheapest"] == {"price_pln_kwh": 0.10, "hours": ["01:00-02:00"]}

    # Fall back: 2026-10-25 in Europe/Warsaw (starts 2026-10-24T22:00Z, 25 hours).
    prices_25 = [round(0.40 + 0.01 * i, 4) for i in range(25)]
    prices_25[2] = 0.12  # first 02:00-03:00 (+02:00)
    prices_25[3] = 0.12  # second 02:00-03:00 (+01:00)
    prices_25[20] = 1.15

    body_25 = copy.deepcopy(INSTALLATION)
    body_25["polaczenie"]["ostatniOdczyt"] = "2026-10-25T10:00:00.000Z"
    body_25["ceny"] = {
        "jednostka": "zł/kWh netto",
        "teraz": 0.50,
        "dzis": prices_25[:24],
        "jutro": None,
        "godzinyDzis": _make_hourly_rce(datetime(2026, 10, 24, 22, 0, tzinfo=UTC), prices_25),
        "godzinyJutro": None,
    }
    entry.runtime_data.async_set_updated_data(body_25)
    with patch(
        "custom_components.profitems.llm.dt_util.utcnow",
        return_value=datetime(2026, 10, 25, 10, 5, tzinfo=UTC),
    ):
        res_25 = await _call(
            api, llm.ToolInput(tool_name="profitems__get_rce_prices", tool_args={})
        )

    assert res_25.error is False
    today_25 = res_25.data["today"]
    assert today_25["date"] == "2026-10-25"
    assert today_25["hours_count"] == 25
    assert today_25["hours"][2]["hour"] == "02:00-03:00 (+02:00)"
    assert today_25["hours"][2]["start"] == "2026-10-25T02:00:00+02:00"
    assert today_25["hours"][3]["hour"] == "02:00-03:00 (+01:00)"
    assert today_25["hours"][3]["start"] == "2026-10-25T02:00:00+01:00"
    assert today_25["cheapest"] == {
        "price_pln_kwh": 0.12,
        "hours": ["02:00-03:00 (+02:00)", "02:00-03:00 (+01:00)"],
    }
    assert len(aioclient_mock.mock_calls) == 0


async def test_stale_offline_and_missing_values_never_substitute_zeros(
    hass: HomeAssistant, aioclient_mock
):
    """Stale, delayed, offline, and missing readings are reported explicitly with None, never 0."""
    await _setup_llm_stack(hass)
    delayed = copy.deepcopy(INSTALLATION)
    delayed["polaczenie"] = {
        "stan": "opozniona",
        "ostatniOdczyt": "2026-11-02T11:40:54.000Z",
        "pracaWyspowa": False,
    }
    delayed["wartoscDzis"] = None
    entry = await _setup_entry(hass, aioclient_mock, delayed)
    _expose_keys(hass, entry)
    aioclient_mock.clear_requests()

    ctx = _llm_context()
    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        res_delayed = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )

    assert res_delayed.error is False
    assert res_delayed.data["connection"]["status"] == "opozniona"
    assert res_delayed.data["connection"]["stale"] is True
    assert res_delayed.data["connection"]["data_age_minutes"] == 30.0
    assert res_delayed.data["connection"]["data_freshness_note"]
    assert res_delayed.data["value_today"] is None
    assert res_delayed.data["value_today_note"]

    # Cached 'online' reading that is already >15 min old must still be marked stale.
    aged_online = copy.deepcopy(INSTALLATION)
    aged_online["polaczenie"]["ostatniOdczyt"] = "2026-11-02T11:50:54.000Z"
    entry.runtime_data.async_set_updated_data(aged_online)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        res_aged = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )
    assert res_aged.data["connection"]["stale"] is True
    assert res_aged.data["connection"]["data_age_minutes"] == 20.0
    assert res_aged.data["connection"]["status"] == "opozniona"
    assert res_aged.data["now"]["battery_soc_pct"] == 74

    # A cached reading older than an hour is not reported as current.
    with patch(
        "custom_components.profitems.llm.dt_util.utcnow",
        return_value=BASE_TIME + timedelta(hours=2),
    ):
        res_old = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )
    assert res_old.data["connection"]["status"] == "offline"
    assert all(value is None for value in res_old.data["now"].values())

    # Failed coordinator refresh also marks cached data as stale.
    entry.runtime_data.async_set_updated_data(copy.deepcopy(INSTALLATION))
    entry.runtime_data.last_update_success = False
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        res_failed_refresh = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )
    assert res_failed_refresh.data["connection"]["stale"] is True
    assert "failed" in res_failed_refresh.data["connection"]["data_freshness_note"].lower()
    entry.runtime_data.last_update_success = True

    # Offline installation: all missing fields stay None (never 0).
    offline = copy.deepcopy(INSTALLATION)
    offline["polaczenie"] = {"stan": "offline", "ostatniOdczyt": None, "pracaWyspowa": None}
    offline["teraz"] = dict.fromkeys(offline["teraz"])
    offline["sygnaly"] = dict.fromkeys(offline["sygnaly"])
    offline["energiaDzis"] = dict.fromkeys(offline["energiaDzis"])
    offline["wartoscDzis"] = None
    # Without prices the server still sends every hour of today, each with a null price.
    offline["ceny"] = {
        "jednostka": "zł/kWh netto",
        "teraz": None,
        "dzis": [None] * 24,
        "jutro": None,
        "godzinyDzis": _make_hourly_rce(
            datetime(2026, 11, 1, 23, 0, tzinfo=UTC), [None] * 24
        ),
        "godzinyJutro": None,
    }
    entry.runtime_data.async_set_updated_data(offline)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        res_offline = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )
        res_no_prices = await _call(
            api, llm.ToolInput(tool_name="profitems__get_rce_prices", tool_args={})
        )

    assert res_offline.error is False
    assert res_offline.data["connection"]["status"] == "offline"
    assert res_offline.data["connection"]["stale"] is True
    assert res_offline.data["connection"]["last_reading"] is None
    assert res_offline.data["connection"]["data_age_minutes"] is None
    assert all(value is None for value in res_offline.data["now"].values())
    assert all(value is None for value in res_offline.data["energy_today"].values())
    assert res_offline.data["value_today"] is None

    assert res_no_prices.error is False
    assert res_no_prices.data["current_price_pln_kwh"] is None
    assert res_no_prices.data["today_available"] is False
    assert res_no_prices.data["today"] is None
    # Prices come from the server, so an offline inverter does not make them stale.
    assert res_no_prices.data["stale"] is False
    assert "connection" not in res_no_prices.data
    assert res_no_prices.data["tomorrow_available"] is False
    assert res_no_prices.data["tomorrow"] is None
    assert len(aioclient_mock.mock_calls) == 0


async def test_multiple_installations_ambiguity_selection_and_serial_sanitization(
    hass: HomeAssistant, aioclient_mock
):
    """Two installations require disambiguation, allow selection by HA title, and never leak serials."""
    await _setup_llm_stack(hass)
    first = copy.deepcopy(INSTALLATION)
    first["numerBramki"] = "PE-00-001"
    first["teraz"]["socPct"] = 61

    second = copy.deepcopy(INSTALLATION)
    second["numerBramki"] = "PE-00-002"
    second["teraz"]["socPct"] = 92

    entry1 = await _setup_entry(hass, aioclient_mock, first, title="Dom", api_key=KEY)
    aioclient_mock.clear_requests()
    entry2 = await _setup_entry(
        hass, aioclient_mock, second, title="Domek", api_key=SECOND_KEY
    )
    aioclient_mock.clear_requests()

    # Only first installation exposed -> no ambiguity, second stays invisible.
    _expose_keys(hass, entry1)
    ctx = _llm_context()
    api_one = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        res_one = await _call(
            api_one, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )
    assert res_one.error is False
    assert res_one.data["installation"] == "Dom"
    assert res_one.data["now"]["battery_soc_pct"] == 61

    # Expose second installation as well -> omitted parameter returns clear ambiguity error.
    _expose_keys(hass, entry2)
    api_two = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    with patch("custom_components.profitems.llm.dt_util.utcnow", return_value=BASE_TIME):
        ambiguous = await _call(
            api_two, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
        )
        selected = await _call(
            api_two, llm.ToolInput(
                tool_name="profitems__get_status",
                tool_args={"installation": "domek"},
            )
        )
        by_serial = await _call(
            api_two, llm.ToolInput(
                tool_name="profitems__get_status",
                tool_args={"installation": "PE-00-001"},
            )
        )

    assert ambiguous.error is True
    assert set(ambiguous.data["available_installations"]) == {"Dom", "Domek"}
    assert "PE-00-" not in json.dumps(ambiguous.data)

    assert selected.error is False
    assert selected.data["installation"] == "Domek"
    assert selected.data["now"]["battery_soc_pct"] == 92

    assert by_serial.error is True
    assert "PE-00-001" not in json.dumps(by_serial.data)
    assert len(aioclient_mock.mock_calls) == 0


async def test_api_key_in_title_and_other_assistants_exposure(
    hass: HomeAssistant, aioclient_mock
):
    """A key pasted into the entry title is removed; exposure applies per assistant."""
    await _setup_llm_stack(hass)
    entry = await _setup_entry(hass, aioclient_mock, title=f"Dom_{KEY}")
    _expose_keys(hass, entry, assistant="cloud.alexa")
    assert profitems_llm.async_get_tools(hass, _llm_context(), llm.LLM_API_ASSIST) is None

    _expose_keys(hass, entry)
    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, _llm_context())
    result = await _call(
        api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
    )
    assert result.data["installation"] == "Dom"


async def test_multiple_default_titles_strip_serials_and_stay_distinct(
    hass: HomeAssistant, aioclient_mock
):
    """Default HA entry titles containing gateway serials are sanitized and disambiguated."""
    await _setup_llm_stack(hass)
    first = copy.deepcopy(INSTALLATION)
    first["numerBramki"] = "PE-00-101"
    second = copy.deepcopy(INSTALLATION)
    second["numerBramki"] = "PE-00-202"

    entry1 = await _setup_entry(hass, aioclient_mock, first, api_key=KEY)
    aioclient_mock.clear_requests()
    entry2 = await _setup_entry(hass, aioclient_mock, second, api_key=SECOND_KEY)
    aioclient_mock.clear_requests()
    _expose_keys(hass, entry1)
    _expose_keys(hass, entry2)

    ctx = _llm_context()
    api = await llm.async_get_api(hass, llm.LLM_API_ASSIST, ctx)
    status_tool = next(t for t in api.tools if t.name == "profitems__get_status")
    schema = to_openapi(
        status_tool.parameters,
        custom_serializer=api.custom_serializer,
        **({"openapi_version": "3.1.0"} if HAS_TOOL_RESULT else {}),
    )
    schema_text = json.dumps(schema, ensure_ascii=False)
    assert "PE-00-101" not in schema_text
    assert "PE-00-202" not in schema_text

    res = await _call(
            api, llm.ToolInput(tool_name="profitems__get_status", tool_args={})
    )
    assert res.error is True
    assert res.data["available_installations"] == ["ProfitEMS (1)", "ProfitEMS (2)"]
    serialized = json.dumps(res.data, ensure_ascii=False)
    assert "PE-00-101" not in serialized
    assert "PE-00-202" not in serialized


def test_tools_never_refresh_or_call_services():
    """The tools only read cached data: no refresh, API client or service calls."""
    source = Path(profitems_llm.__file__).read_text(encoding="utf-8")
    names = {
        node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)
    }
    assert not names & {
        "async_refresh",
        "async_request_refresh",
        "async_set_updated_data",
        "client",
        "services",
        "bus",
    }


def test_llm_module_is_not_imported_by_other_integration_modules():
    """Keep HA 2026.3 compatibility: no other integration file may import llm.py or HA llm."""
    comp_dir = Path(__file__).resolve().parents[1] / "custom_components" / "profitems"
    for py_file in sorted(comp_dir.glob("*.py")):
        if py_file.name == "llm.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "probatio", py_file.name
                    assert not alias.name.endswith(".llm"), py_file.name
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert module != "probatio", py_file.name
                assert not module.endswith(".llm") and module != "llm", py_file.name
                for alias in node.names:
                    assert alias.name != "llm", py_file.name


def test_readme_documents_ai_mcp_and_corrected_ct_description():
    """Verify README covers the read-only MCP setup, its limits, and CT clarification."""
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(
        encoding="utf-8"
    )
    assert "\u2014" not in readme
    assert "2026.8" in readme
    assert "2026.11" in readme
    assert "Expose all AI tools" in readme
    assert "Read-only" in readme
    assert "nie jest pomiarem" in readme
    assert "Moc sieci" in readme
