"""Read-only LLM tools for the ProfitEMS integration.

Loaded lazily by Home Assistant's ``llm`` integration (2026.8+). Other modules of this
integration must never import this file so Home Assistant 2026.3-2026.7 keep working.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import re
from typing import Any, override
from zoneinfo import ZoneInfo

import voluptuous as vol

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, llm as llm_helper
from homeassistant.helpers.llm import LLM_API_ASSIST, LLMContext, Tool, ToolInput
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonObjectType

from .const import DOMAIN
from .coordinator import ProfitEmsConfigEntry, ProfitEmsCoordinator

_HAS_TOOL_RESULT = hasattr(llm_helper, "ToolResult")

_READ_ONLY_ANNOTATIONS = (
    llm_helper.ToolAnnotations(
        read_only=True,
        destructive=False,
        idempotent=True,
        open_world=False,
    )
    if hasattr(llm_helper, "ToolAnnotations")
    else None
)

POLAND_TZ_NAME = "Europe/Warsaw"
POLAND_TZ = ZoneInfo(POLAND_TZ_NAME)
STALE_THRESHOLD_MINUTES = 15.0
OFFLINE_THRESHOLD_MINUTES = 60.0

_API_KEY_PATTERN = re.compile(r"pems_\S+", re.IGNORECASE)

# Also part of the status tool description: MCP clients see tool descriptions, not the prompt.
POWER_CONVENTIONS = (
    "Power sign conventions: grid_power_w is positive when importing from the grid "
    "and negative when exporting; battery_power_w is negative when charging and "
    "positive when discharging. "
    "backup_power_w is already included in home_power_w; never add them together."
)

LLM_PROMPT = (
    "ProfitEMS tools are strictly read-only: ProfitEMS controls the inverter and "
    "these tools cannot change modes, schedules, or settings. "
    f"{POWER_CONVENTIONS} "
    "RCE prices are net wholesale prices for exported energy from PSE, not retail "
    "electricity purchase prices from a utility bill. "
    "Never promise or guarantee savings or future earnings. "
    "Report missing values, stale readings, or unavailable tomorrow plans/prices "
    "explicitly and never substitute zero for missing data."
)

MODE_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "samokonsumpcja": (
        "Self-consumption",
        "The battery powers the home and PV surplus charges the battery.",
    ),
    "ladowanie_ograniczone": (
        "Limited charging",
        "The battery charges from PV at limited power and excess energy is exported to the grid.",
    ),
    "ladowanie_z_sieci": (
        "Charging from the grid",
        "The battery charges from the grid during cheap hours.",
    ),
    "sprzedaz": (
        "Selling to the grid",
        "The battery exports energy to the grid during expensive hours.",
    ),
    "rezerwa": (
        "Reserve",
        "The battery preserves its stored energy for later use.",
    ),
    "zasilanie_domu": (
        "Supplying the home",
        "The battery discharges at constant power to supply the home.",
    ),
    "blokada_oddawania": (
        "Grid export blocked",
        "Exporting energy to the grid is blocked.",
    ),
    "wstrzymany": (
        "Paused",
        "Control is temporarily paused for safety reasons.",
    ),
    "obserwacja": (
        "Observation",
        "ProfitEMS is only observing the installation without active control.",
    ),
}

CONNECTION_DESCRIPTIONS: dict[str, str] = {
    "online": "Online (reading younger than 15 minutes).",
    "opozniona": "Delayed (reading is 15 to 60 minutes old; data is stale).",
    "offline": "Offline (no reading for over 60 minutes or no data yet).",
}

_NOW_FIELDS: tuple[tuple[str, str, str, str], ...] = (
    ("battery_level", "teraz", "socPct", "battery_soc_pct"),
    ("pv_power", "teraz", "pvW", "pv_power_w"),
    ("home_power", "teraz", "domW", "home_power_w"),
    ("backup_power", "teraz", "wyjscieAwaryjneW", "backup_power_w"),
    ("grid_power", "teraz", "siecW", "grid_power_w"),
    ("battery_power", "teraz", "bateriaW", "battery_power_w"),
    ("pv_surplus", "sygnaly", "nadwyzkaPvW", "pv_surplus_w"),
)

_SIGNAL_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("pv_surplus_active", "nadwyzkaPv", "pv_surplus_active"),
    ("battery_full", "bateriaPelna", "battery_full"),
)

_ENERGY_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("pv_energy_today", "pvKwh", "pv_kwh"),
    ("home_energy_today", "domKwh", "home_kwh"),
    ("grid_import_today", "poborKwh", "grid_import_kwh"),
    ("grid_export_today", "oddawanieKwh", "grid_export_kwh"),
    ("battery_charge_today", "ladowanieKwh", "battery_charge_kwh"),
    ("battery_discharge_today", "rozladowanieKwh", "battery_discharge_kwh"),
)

REFRESH_FAILED_NOTE = (
    "The last refresh from ProfitEMS failed; values come from the previous cached update."
)

_PLAN_REQUIRED_KEYS = frozenset({"mode"})
_RCE_REQUIRED_KEYS = frozenset({"rce_price", "cheapest_hour", "cheapest_hour_now"})


@dataclass(frozen=True, slots=True)
class _ExposedInstallation:
    """A loaded ProfitEMS config entry that has exposed entities for an assistant."""

    label: str
    entry: ProfitEmsConfigEntry
    exposed_keys: frozenset[str]


def _tool_result(data: JsonObjectType, *, error: bool = False) -> Any:
    """Return ToolResult on HA 2026.10+ or a plain dict on HA 2026.8-2026.9."""
    if _HAS_TOOL_RESULT:
        return llm_helper.ToolResult(data=data, error=error)
    return data


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    return dt_util.as_utc(parsed)


def _format_poland_time(value: Any) -> str | None:
    parsed = _parse_utc(value)
    if parsed is None:
        return None
    return parsed.astimezone(POLAND_TZ).isoformat(timespec="seconds")


def _format_utc_offset(dt_local: datetime) -> str:
    offset = dt_local.strftime("%z")
    if len(offset) == 5:
        return f"{offset[:3]}:{offset[3:]}"
    return offset


def _describe_mode(mode: Any) -> dict[str, Any] | None:
    if not isinstance(mode, str) or not mode:
        return None
    label, description = MODE_DESCRIPTIONS.get(
        mode, (mode, f"Operating mode '{mode}'.")
    )
    return {"mode": mode, "label": label, "description": description}


def _is_entity_exposed(hass: HomeAssistant, assistant: str, entity_id: str) -> bool:
    try:
        return async_should_expose(hass, assistant, entity_id)
    except KeyError:
        return False


def _sanitize_label(entry: ProfitEmsConfigEntry) -> str:
    """Return the HA entry title stripped of gateway serials and API keys."""
    title = (entry.title or "").strip()
    title = _API_KEY_PATTERN.sub("", title)

    tokens: set[str] = set()
    if isinstance(entry.unique_id, str) and entry.unique_id.strip():
        tokens.add(entry.unique_id.strip())
    data = _as_dict(getattr(entry.runtime_data, "data", None))
    serial = data.get("numerBramki")
    if isinstance(serial, str) and serial.strip():
        tokens.add(serial.strip())

    for token in sorted(tokens, key=len, reverse=True):
        title = re.sub(re.escape(token), "", title, flags=re.IGNORECASE)

    cleaned = re.sub(r"\s{2,}", " ", title).strip(" -_:()[]")
    return cleaned or "ProfitEMS"


def _get_exposed_installations(
    hass: HomeAssistant,
    assistant: str,
    required_keys: frozenset[str] | None = None,
) -> list[_ExposedInstallation]:
    """Collect loaded installations with at least one exposed entity for this assistant."""
    registry = er.async_get(hass)
    raw_items: list[tuple[str, ProfitEmsConfigEntry, frozenset[str]]] = []

    entries = sorted(
        hass.config_entries.async_loaded_entries(DOMAIN),
        key=lambda item: item.entry_id,
    )
    for entry in entries:
        if entry.state is not ConfigEntryState.LOADED or not isinstance(
            getattr(entry, "runtime_data", None), ProfitEmsCoordinator
        ):
            continue
        serial = entry.unique_id
        data = _as_dict(entry.runtime_data.data)
        if not serial and isinstance(data.get("numerBramki"), str):
            serial = data["numerBramki"]
        prefix = f"{serial}_" if isinstance(serial, str) and serial else ""

        exposed: set[str] = set()
        for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
            if reg_entry.disabled_by is not None:
                continue
            if not _is_entity_exposed(hass, assistant, reg_entry.entity_id):
                continue
            unique_id = reg_entry.unique_id or ""
            key = unique_id.removeprefix(prefix) if prefix and unique_id.startswith(prefix) else unique_id
            if key:
                exposed.add(key)

        if exposed:
            raw_items.append((_sanitize_label(entry), entry, frozenset(exposed)))

    # Disambiguate duplicate labels deterministically across all exposed installations
    # so the same installation keeps one consistent name across all three tools.
    counts = Counter(base_label for base_label, _, _ in raw_items)
    seen: Counter[str] = Counter()
    labeled: list[_ExposedInstallation] = []
    for base_label, entry, exposed_keys in raw_items:
        if counts[base_label] > 1:
            seen[base_label] += 1
            label = f"{base_label} ({seen[base_label]})"
        else:
            label = base_label
        labeled.append(_ExposedInstallation(label=label, entry=entry, exposed_keys=exposed_keys))

    if required_keys is None:
        return labeled
    return [item for item in labeled if item.exposed_keys & required_keys]


def _build_connection_info(
    coordinator: ProfitEmsCoordinator,
    data: dict[str, Any],
    *,
    include_island_mode: bool = False,
) -> dict[str, Any]:
    """Build connection status, Polish timestamp, data age, and staleness indicators."""
    pol = _as_dict(data.get("polaczenie"))
    status = pol.get("stan") if isinstance(pol.get("stan"), str) else "unknown"
    last_utc = _parse_utc(pol.get("ostatniOdczyt"))
    last_pl = last_utc.astimezone(POLAND_TZ).isoformat(timespec="seconds") if last_utc else None

    age_minutes: float | None = None
    if last_utc is not None:
        delta_seconds = (dt_util.utcnow() - last_utc).total_seconds()
        age_minutes = max(0.0, round(delta_seconds / 60.0, 1))
        # The cached status may be older than the reading: apply the server thresholds again.
        if status in ("online", "opozniona"):
            if age_minutes >= OFFLINE_THRESHOLD_MINUTES:
                status = "offline"
            elif age_minutes >= STALE_THRESHOLD_MINUTES:
                status = "opozniona"

    stale = (
        status != "online"
        or last_utc is None
        or not coordinator.last_update_success
    )

    info: dict[str, Any] = {
        "status": status,
        "status_description": CONNECTION_DESCRIPTIONS.get(
            status, "Connection status is unknown."
        ),
        "last_reading": last_pl,
        "data_age_minutes": age_minutes,
        "stale": stale,
    }
    if include_island_mode:
        info["island_mode"] = pol.get("pracaWyspowa")

    notes: list[str] = []
    if status == "offline":
        notes.append("Installation is offline; live readings are unavailable.")
    elif status == "opozniona":
        notes.append(
            f"Data is delayed (last reading {age_minutes} min ago) and may not reflect current conditions."
            if age_minutes is not None
            else "Data is delayed and may not reflect current conditions."
        )
    elif last_utc is None:
        notes.append("No reading timestamp is available from the inverter.")
    if not coordinator.last_update_success:
        notes.append(REFRESH_FAILED_NOTE)
    if notes:
        info["data_freshness_note"] = " ".join(notes)

    return info


def _build_refresh_info(coordinator: ProfitEmsCoordinator) -> dict[str, Any]:
    """Describe freshness of the plan and prices, which do not depend on inverter readings."""
    if coordinator.last_update_success:
        return {"stale": False}
    return {"stale": True, "data_freshness_note": REFRESH_FAILED_NOTE}


def _build_plan_steps(raw_steps: Any) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for item in _as_list(raw_steps):
        if not isinstance(item, dict):
            continue
        mode_info = _describe_mode(item.get("tryb"))
        step: dict[str, Any] = {
            "from": item.get("od"),
            "to": item.get("do"),
        }
        if mode_info is not None:
            step.update(mode_info)
        else:
            step["mode"] = None
            step["label"] = None
            step["description"] = None
        steps.append(step)
    return steps


def _as_price(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _current_rce_price(ceny: dict[str, Any]) -> float | None:
    """Return the price of the hour in progress, also when the cached data is older."""
    now = dt_util.utcnow()
    for item in [*_as_list(ceny.get("godzinyDzis")), *_as_list(ceny.get("godzinyJutro"))]:
        start, end = _parse_utc(_as_dict(item).get("od")), _parse_utc(_as_dict(item).get("do"))
        if start is not None and end is not None and start <= now < end:
            return _as_price(item.get("cena"))
    return None


def _build_rce_day(hourly_items: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Convert hourly RCE entries to Polish local time, preserving 23 h and 25 h DST days."""
    entries: list[dict[str, Any]] = []
    date_str: str | None = None

    raw_hourly = [item for item in _as_list(hourly_items) if isinstance(item, dict)]
    if raw_hourly:
        parsed_slots: list[tuple[datetime, datetime | None, str, float | None]] = []
        for item in raw_hourly:
            start_utc = _parse_utc(item.get("od"))
            if start_utc is None:
                continue
            start_pl = start_utc.astimezone(POLAND_TZ)
            end_utc = _parse_utc(item.get("do"))
            end_pl = end_utc.astimezone(POLAND_TZ) if end_utc is not None else None
            base_label = f"{start_pl.hour:02d}:00-{start_pl.hour + 1:02d}:00"
            price = _as_price(item.get("cena"))
            parsed_slots.append((start_pl, end_pl, base_label, price))

        if parsed_slots:
            date_str = parsed_slots[0][0].strftime("%Y-%m-%d")
            label_counts = Counter(base_label for _, _, base_label, _ in parsed_slots)
            for start_pl, end_pl, base_label, price in parsed_slots:
                if label_counts[base_label] > 1:
                    label = f"{base_label} ({_format_utc_offset(start_pl)})"
                else:
                    label = base_label
                slot: dict[str, Any] = {
                    "hour": label,
                    "start": start_pl.isoformat(timespec="seconds"),
                    "end": end_pl.isoformat(timespec="seconds") if end_pl is not None else None,
                    "price_pln_kwh": price,
                }
                entries.append(slot)

    priced = [
        (item["hour"], item["price_pln_kwh"])
        for item in entries
        if item["price_pln_kwh"] is not None
    ]
    # Before publication the server sends every hour with a null price.
    if not priced:
        return None, None

    min_price = min(price for _, price in priced)
    max_price = max(price for _, price in priced)
    cheapest = {
        "price_pln_kwh": min_price,
        "hours": [hour for hour, price in priced if price == min_price],
    }
    most_expensive = {
        "price_pln_kwh": max_price,
        "hours": [hour for hour, price in priced if price == max_price],
    }

    missing_hours = sum(1 for item in entries if item["price_pln_kwh"] is None)
    note: str | None = None
    if missing_hours > 0:
        note = f"{missing_hours} hourly price(s) are missing (returned as null, not zero)."

    day_payload: dict[str, Any] = {
        "date": date_str,
        "hours_count": len(entries),
        "hours": entries,
        "cheapest": cheapest,
        "most_expensive": most_expensive,
    }
    return day_payload, note


def _build_parameters(installation_names: list[str]) -> Any:
    if len(installation_names) > 1:
        desc = (
            "Name of the ProfitEMS installation. Required when multiple installations "
            f"are exposed. Available: {', '.join(installation_names)}."
        )
    else:
        desc = (
            "Optional name of the ProfitEMS installation "
            f"(defaults to '{installation_names[0]}')."
        )
    return vol.Schema({vol.Optional("installation", description=desc): str})


class _ProfitEmsTool(Tool):
    """Base read-only tool backed solely by ProfitEmsCoordinator cached data."""

    integration = DOMAIN
    if _READ_ONLY_ANNOTATIONS is not None:
        annotations = _READ_ONLY_ANNOTATIONS

    _required_keys: frozenset[str] | None = None

    def __init__(self, installation_names: list[str]) -> None:
        self.parameters = _build_parameters(installation_names)

    def _build_payload(
        self, target: _ExposedInstallation, data: dict[str, Any]
    ) -> JsonObjectType:
        raise NotImplementedError

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> Any:
        try:
            # Some models send null for optional parameters.
            args = self.parameters(
                {k: v for k, v in (tool_input.tool_args or {}).items() if v is not None}
            )
        except Exception:
            return _tool_result({"error": "Invalid tool arguments."}, error=True)

        installations = _get_exposed_installations(
            hass, llm_context.assistant, self._required_keys
        )
        if not installations:
            return _tool_result(
                {"error": "No ProfitEMS installation is exposed for this tool."},
                error=True,
            )

        requested = args.get("installation")
        if isinstance(requested, str):
            requested = requested.strip() or None
        else:
            requested = None

        target: _ExposedInstallation | None = None
        if requested is None:
            if len(installations) == 1:
                target = installations[0]
            else:
                return _tool_result(
                    {
                        "error": (
                            "Multiple ProfitEMS installations are available. "
                            "Specify the 'installation' parameter."
                        ),
                        "available_installations": [item.label for item in installations],
                    },
                    error=True,
                )
        else:
            needle = requested.casefold()
            target = next(
                (item for item in installations if item.label.casefold() == needle),
                None,
            )
            if target is None:
                return _tool_result(
                    {
                        "error": "Requested installation was not found or is not exposed.",
                        "available_installations": [item.label for item in installations],
                    },
                    error=True,
                )

        return _tool_result(self._build_payload(target, target.entry.runtime_data.data))


class ProfitEmsStatusTool(_ProfitEmsTool):
    """Read current power flows, battery level, daily energy, daily value, and connection age."""

    name = "profitems__get_status"
    title = "Get ProfitEMS status"
    description = (
        "Read current ProfitEMS installation status (battery state of charge, PV, home, "
        "grid, battery and backup powers, operating mode, daily energy counters, today's "
        "energy value, connection state and data age) from cached Home Assistant data. "
        f"{POWER_CONVENTIONS}"
    )

    @override
    def _build_payload(
        self, target: _ExposedInstallation, data: dict[str, Any]
    ) -> JsonObjectType:
        exposed = target.exposed_keys
        coordinator = target.entry.runtime_data

        connection = _build_connection_info(
            coordinator, data, include_island_mode="island_mode" in exposed
        )
        payload: dict[str, Any] = {
            "installation": target.label,
            "timezone": POLAND_TZ_NAME,
            "connection": connection,
        }
        # Like the server: a reading older than an hour is not reported as current.
        live = {} if connection["status"] == "offline" else data

        unexposed_sections: list[str] = []

        now_values: dict[str, Any] = {}
        for entity_key, section, api_field, out_key in _NOW_FIELDS:
            if entity_key in exposed:
                now_values[out_key] = _as_dict(live.get(section)).get(api_field)
        if now_values:
            payload["now"] = now_values
        else:
            unexposed_sections.append("now")

        sygnaly = _as_dict(live.get("sygnaly"))
        signals: dict[str, Any] = {}
        for entity_key, api_field, out_key in _SIGNAL_FIELDS:
            if entity_key in exposed:
                signals[out_key] = sygnaly.get(api_field)
        if signals:
            payload["signals"] = signals

        if "mode" in exposed or "control_active" in exposed:
            system = _as_dict(data.get("system"))
            system_out: dict[str, Any] = {
                "control_active": system.get("sterowanieAktywne")
            }
            if "mode" in exposed:
                mode_info = _describe_mode(system.get("tryb"))
                if mode_info is not None:
                    system_out["mode"] = mode_info["mode"]
                    system_out["mode_label"] = mode_info["label"]
                    system_out["mode_description"] = mode_info["description"]
                else:
                    system_out["mode"] = None
                    system_out["mode_label"] = None
                    system_out["mode_description"] = None
                system_out["mode_since"] = _format_poland_time(system.get("trybOd"))
            payload["system"] = system_out
        else:
            unexposed_sections.append("system")

        energia = _as_dict(live.get("energiaDzis"))
        energy_out: dict[str, Any] = {}
        for entity_key, api_field, out_key in _ENERGY_FIELDS:
            if entity_key in exposed:
                energy_out[out_key] = energia.get(api_field)
        if energy_out:
            payload["energy_today"] = energy_out
            if all(value is None for value in energy_out.values()):
                payload["energy_today_note"] = (
                    "Daily energy counters are currently unavailable (null, not zero)."
                )
        else:
            unexposed_sections.append("energy_today")

        if "value_today" in exposed:
            wartosc = data.get("wartoscDzis")
            if isinstance(wartosc, dict):
                payload["value_today"] = {
                    "total_pln": wartosc.get("razemZl"),
                    "from_panels_pln": wartosc.get("zPaneliZl"),
                    "from_system_pln": wartosc.get("zSystemuZl"),
                    "export_revenue_pln": wartosc.get("sprzedazZl"),
                    "data_coverage_pct": wartosc.get("pokrycieDanychPct"),
                    "calculated_at": _format_poland_time(wartosc.get("przeliczono")),
                }
            else:
                payload["value_today"] = None
                payload["value_today_note"] = (
                    "Today's energy value is not available yet (calculated hourly when "
                    "prices and the installation tariff are supported)."
                )
        else:
            unexposed_sections.append("value_today")

        if unexposed_sections:
            payload["unexposed_sections"] = unexposed_sections

        return payload


class ProfitEmsPlanTool(_ProfitEmsTool):
    """Read today's and tomorrow's inverter schedule with human-readable mode descriptions."""

    name = "profitems__get_plan"
    title = "Get ProfitEMS plan"
    description = (
        "Read the ProfitEMS inverter operating schedule for today and tomorrow (when "
        "available), with each operating mode described in words, from cached data."
    )
    _required_keys = _PLAN_REQUIRED_KEYS

    @override
    def _build_payload(
        self, target: _ExposedInstallation, data: dict[str, Any]
    ) -> JsonObjectType:
        coordinator = target.entry.runtime_data
        system = _as_dict(data.get("system"))
        control_active = system.get("sterowanieAktywne")
        current_mode = _describe_mode(system.get("tryb"))
        if current_mode is not None:
            current_mode["since"] = _format_poland_time(system.get("trybOd"))

        today_remaining = _build_plan_steps(data.get("plan"))
        today_full = _build_plan_steps(data.get("planDoby"))

        raw_tomorrow = data.get("planJutro")
        tomorrow_steps = (
            _build_plan_steps(raw_tomorrow) if isinstance(raw_tomorrow, list) else None
        )
        tomorrow_available = bool(tomorrow_steps)

        payload: dict[str, Any] = {
            "installation": target.label,
            "timezone": POLAND_TZ_NAME,
            **_build_refresh_info(coordinator),
            "control_active": control_active,
            "current_mode": current_mode,
            "today_remaining": today_remaining,
            "today_full": today_full,
            "tomorrow_available": tomorrow_available,
            "tomorrow": tomorrow_steps if tomorrow_available else None,
        }

        if control_active is False:
            payload["today_note"] = (
                "Active control is disabled; ProfitEMS is in observation mode only, "
                "so today's schedule is empty."
            )
        elif not today_remaining and not today_full:
            payload["today_note"] = "No operating schedule is available for today."

        if tomorrow_available:
            payload["tomorrow_note"] = (
                "Tomorrow's schedule is a preliminary evening plan and may be recalculated "
                "at midnight or during the day."
            )
        elif control_active is False:
            payload["tomorrow_note"] = (
                "There is no schedule for tomorrow because ProfitEMS is not actively "
                "controlling the inverter."
            )
        else:
            payload["tomorrow_note"] = (
                "Tomorrow's schedule is not available yet. ProfitEMS calculates it in the "
                "evening (typically from 22:00 Polish time) after RCE prices are published."
            )

        return payload


class ProfitEmsRcePricesTool(_ProfitEmsTool):
    """Read Polish hourly RCE export prices for today and tomorrow."""

    name = "profitems__get_rce_prices"
    title = "Get ProfitEMS RCE prices"
    description = (
        "Read Polish hourly RCE net wholesale export prices (PSE) for today and tomorrow "
        "(when published), including the current price, cheapest hour, and most expensive "
        "hour in Polish local time, from cached data."
    )
    _required_keys = _RCE_REQUIRED_KEYS

    @override
    def _build_payload(
        self, target: _ExposedInstallation, data: dict[str, Any]
    ) -> JsonObjectType:
        coordinator = target.entry.runtime_data
        ceny = _as_dict(data.get("ceny"))
        today_day, today_note = _build_rce_day(ceny.get("godzinyDzis"))
        tomorrow_day, tomorrow_note = _build_rce_day(ceny.get("godzinyJutro"))

        payload: dict[str, Any] = {
            "installation": target.label,
            "timezone": POLAND_TZ_NAME,
            "unit": ceny.get("jednostka") or "zł/kWh netto",
            "price_type": "net_export_rce",
            **_build_refresh_info(coordinator),
            "current_price_pln_kwh": _current_rce_price(ceny),
            "today_available": today_day is not None,
            "today": today_day,
            "tomorrow_available": tomorrow_day is not None,
            "tomorrow": tomorrow_day,
        }

        if today_day is None:
            payload["today_note"] = "Today's RCE prices are not available."
        elif today_note is not None:
            payload["today_note"] = today_note

        if tomorrow_day is None:
            payload["tomorrow_note"] = (
                "Tomorrow's RCE prices are not available yet. PSE typically publishes "
                "them in the afternoon."
            )
        elif tomorrow_note is not None:
            payload["tomorrow_note"] = tomorrow_note

        return payload


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return read-only ProfitEMS LLM tools for the Assist API."""
    if api_id != LLM_API_ASSIST:
        return None

    status_installations = _get_exposed_installations(hass, llm_context.assistant)
    if not status_installations:
        return None

    tools: list[Tool] = [
        ProfitEmsStatusTool([item.label for item in status_installations])
    ]

    plan_installations = [
        item for item in status_installations if item.exposed_keys & _PLAN_REQUIRED_KEYS
    ]
    if plan_installations:
        tools.append(ProfitEmsPlanTool([item.label for item in plan_installations]))

    rce_installations = [
        item for item in status_installations if item.exposed_keys & _RCE_REQUIRED_KEYS
    ]
    if rce_installations:
        tools.append(ProfitEmsRcePricesTool([item.label for item in rce_installations]))

    return LLMTools(tools=tools, prompt=LLM_PROMPT)
