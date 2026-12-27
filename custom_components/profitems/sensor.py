"""Sensors of the ProfitEMS integration."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import ProfitEmsConfigEntry
from .entity import (
    ProfitEmsEntity,
    enable_supported_entities,
    supported_diagnostic_fields,
)

type Data = dict[str, Any]


def _timestamp(value: str | None) -> datetime | None:
    return dt_util.parse_datetime(value) if value else None


@dataclass(frozen=True, kw_only=True)
class ProfitEmsSensorDescription(SensorEntityDescription):
    """Describes a sensor and where its value comes from."""

    value_fn: Callable[[Data], Any]
    attributes_fn: Callable[[Data], dict[str, Any]] | None = None
    # The value starts again from zero at local midnight (state_class TOTAL needs last_reset).
    resets_daily: bool = False


def _power(
    key: str,
    field: str,
    section: str = "teraz",
    *,
    precision: int | None = None,
) -> ProfitEmsSensorDescription:
    return ProfitEmsSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=precision,
        value_fn=lambda data: (data.get(section) or {}).get(field),
    )


def _diag_section(data: Data, section: str) -> Data:
    diag = data.get("diagnostyka")
    value = diag.get(section) if isinstance(diag, dict) else None
    return value if isinstance(value, dict) else {}


def _diag_sensor(
    key: str,
    section: str,
    field: str,
    *,
    device_class: SensorDeviceClass | None = None,
    state_class: SensorStateClass = SensorStateClass.MEASUREMENT,
    unit: str | None = None,
    precision: int = 1,
) -> ProfitEmsSensorDescription:
    return ProfitEmsSensorDescription(
        key=key,
        translation_key=key,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=device_class,
        state_class=state_class,
        native_unit_of_measurement=unit,
        suggested_display_precision=precision,
        value_fn=lambda data: _diag_section(data, section).get(field),
    )


def _pv_string(data: Data, nr: int) -> Data | None:
    # The API omits strings below 1 V, so entry numbers are not list indices.
    stringi = _diag_section(data, "pv").get("stringi")
    if not isinstance(stringi, list):
        return None
    return next(
        (
            s
            for s in stringi
            if isinstance(s, dict) and not isinstance(s.get("nr"), bool) and s.get("nr") == nr
        ),
        None,
    )


def _pv_field(data: Data, nr: int, field: str) -> float | int | None:
    st = _pv_string(data, nr)
    return st.get(field) if st is not None else None


def _pv_sensors(nr: int) -> tuple[ProfitEmsSensorDescription, ...]:
    return (
        ProfitEmsSensorDescription(
            key=f"pv{nr}_voltage",
            translation_key=f"pv{nr}_voltage",
            entity_category=EntityCategory.DIAGNOSTIC,
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=1,
            value_fn=lambda data, n=nr: _pv_field(data, n, "napiecieV"),
        ),
        ProfitEmsSensorDescription(
            key=f"pv{nr}_current",
            translation_key=f"pv{nr}_current",
            entity_category=EntityCategory.DIAGNOSTIC,
            device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=1,
            value_fn=lambda data, n=nr: _pv_field(data, n, "pradA"),
        ),
        ProfitEmsSensorDescription(
            key=f"pv{nr}_power",
            translation_key=f"pv{nr}_power",
            entity_category=EntityCategory.DIAGNOSTIC,
            device_class=SensorDeviceClass.POWER,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=0,
            value_fn=lambda data, n=nr: _pv_field(data, n, "mocW"),
        ),
    )


def _energy(key: str, field: str) -> ProfitEmsSensorDescription:
    # Inverter counters reset at the inverter's midnight; TOTAL_INCREASING handles the reset in the Energy panel.
    # Older API responses have no "energiaDzis", so the sensor stays unknown instead of failing.
    return ProfitEmsSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value_fn=lambda data: (data.get("energiaDzis") or {}).get(field),
    )


ENERGY_FIELDS = {
    "pv_energy_today": "pvKwh",
    "home_energy_today": "domKwh",
    "grid_import_today": "poborKwh",
    "grid_export_today": "oddawanieKwh",
    "battery_charge_today": "ladowanieKwh",
    "battery_discharge_today": "rozladowanieKwh",
}

DIAGNOSTIC_FIELDS: dict[str, tuple[str, str]] = {
    "grid_voltage_l1": ("siec", "napiecieL1V"),
    "grid_voltage_l2": ("siec", "napiecieL2V"),
    "grid_voltage_l3": ("siec", "napiecieL3V"),
    "grid_frequency": ("siec", "czestotliwoscHz"),
    "external_ct_power": ("siec", "mocPrzekladnikowZewnetrznychW"),
    "battery_voltage": ("magazyn", "napiecieV"),
    "battery_current": ("magazyn", "pradA"),
    "battery_temperature": ("magazyn", "temperaturaC"),
    "battery_health": ("magazyn", "kondycjaPct"),
    "battery_cycles": ("magazyn", "cykle"),
    "inverter_temperature": ("falownik", "temperaturaC"),
    "inverter_output_power": ("falownik", "mocWyjsciowaW"),
    "gen_power": ("falownik", "mocPortuGenW"),
}

SENSOR_SUPPORTED_FIELDS: dict[str, str] = {
    "backup_power": "teraz.wyjscieAwaryjneW",
    **{
        key: f"{section}.{field}"
        for key, (section, field) in DIAGNOSTIC_FIELDS.items()
    },
}


def _value_attributes(data: Data) -> dict[str, Any]:
    value = data.get("wartoscDzis") or {}
    return {
        "from_panels": value.get("zPaneliZl"),
        "from_system": value.get("zSystemuZl"),
        "export_revenue": value.get("sprzedazZl"),
        "data_coverage": value.get("pokrycieDanychPct"),
        "calculated_at": value.get("przeliczono"),
    }


SENSORS = (
    ProfitEmsSensorDescription(
        key="battery_level",
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data["teraz"].get("socPct"),
    ),
    _power("pv_power", "pvW"),
    _power("home_power", "domW"),
    _power("backup_power", "wyjscieAwaryjneW", precision=0),
    _power("grid_power", "siecW"),
    _power("battery_power", "bateriaW"),
    _power("pv_surplus", "nadwyzkaPvW", "sygnaly"),
    # A plain text sensor, not an enum: API version 1 may add new modes without breaking the entity.
    ProfitEmsSensorDescription(
        key="mode",
        translation_key="mode",
        value_fn=lambda data: data["system"].get("tryb"),
        attributes_fn=lambda data: {
            "since": data["system"].get("trybOd"),
            "plan": data.get("plan", []),
            "plan_today": data.get("planDoby", []),
            "plan_tomorrow": data.get("planJutro"),
        },
    ),
    ProfitEmsSensorDescription(
        key="rce_price",
        translation_key="rce_price",
        native_unit_of_measurement="PLN/kWh",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        value_fn=lambda data: data["ceny"].get("teraz"),
        attributes_fn=lambda data: {
            "today": data["ceny"].get("dzis"),
            "tomorrow": data["ceny"].get("jutro"),
            "prices_today": data["ceny"].get("godzinyDzis"),
            "prices_tomorrow": data["ceny"].get("godzinyJutro"),
        },
    ),
    *(_energy(key, field) for key, field in ENERGY_FIELDS.items()),
    ProfitEmsSensorDescription(
        key="value_today",
        translation_key="value_today",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        resets_daily=True,
        native_unit_of_measurement="PLN",
        suggested_display_precision=2,
        value_fn=lambda data: (data.get("wartoscDzis") or {}).get("razemZl"),
        attributes_fn=_value_attributes,
    ),
    ProfitEmsSensorDescription(
        key="cheapest_hour",
        translation_key="cheapest_hour",
        value_fn=lambda data: data["sygnaly"].get("najtanszaGodzina"),
    ),
    ProfitEmsSensorDescription(
        key="connection",
        translation_key="connection",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data["polaczenie"].get("stan"),
    ),
    ProfitEmsSensorDescription(
        key="last_reading",
        translation_key="last_reading",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: _timestamp(data["polaczenie"].get("ostatniOdczyt")),
    ),
    _diag_sensor(
        "grid_voltage_l1",
        "siec",
        "napiecieL1V",
        device_class=SensorDeviceClass.VOLTAGE,
        unit=UnitOfElectricPotential.VOLT,
    ),
    _diag_sensor(
        "grid_voltage_l2",
        "siec",
        "napiecieL2V",
        device_class=SensorDeviceClass.VOLTAGE,
        unit=UnitOfElectricPotential.VOLT,
    ),
    _diag_sensor(
        "grid_voltage_l3",
        "siec",
        "napiecieL3V",
        device_class=SensorDeviceClass.VOLTAGE,
        unit=UnitOfElectricPotential.VOLT,
    ),
    _diag_sensor(
        "grid_frequency",
        "siec",
        "czestotliwoscHz",
        device_class=SensorDeviceClass.FREQUENCY,
        unit=UnitOfFrequency.HERTZ,
        precision=2,
    ),
    _diag_sensor(
        "external_ct_power",
        "siec",
        "mocPrzekladnikowZewnetrznychW",
        device_class=SensorDeviceClass.POWER,
        unit=UnitOfPower.WATT,
        precision=0,
    ),
    _diag_sensor(
        "battery_voltage",
        "magazyn",
        "napiecieV",
        device_class=SensorDeviceClass.VOLTAGE,
        unit=UnitOfElectricPotential.VOLT,
    ),
    _diag_sensor(
        "battery_current",
        "magazyn",
        "pradA",
        device_class=SensorDeviceClass.CURRENT,
        unit=UnitOfElectricCurrent.AMPERE,
    ),
    _diag_sensor(
        "battery_temperature",
        "magazyn",
        "temperaturaC",
        device_class=SensorDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
    ),
    # SensorDeviceClass.BATTERY represents state of charge in Home Assistant, so SOH keeps device_class=None.
    _diag_sensor(
        "battery_health",
        "magazyn",
        "kondycjaPct",
        unit=PERCENTAGE,
        precision=0,
    ),
    _diag_sensor(
        "battery_cycles",
        "magazyn",
        "cykle",
        state_class=SensorStateClass.TOTAL_INCREASING,
        precision=0,
    ),
    _diag_sensor(
        "inverter_temperature",
        "falownik",
        "temperaturaC",
        device_class=SensorDeviceClass.TEMPERATURE,
        unit=UnitOfTemperature.CELSIUS,
    ),
    _diag_sensor(
        "inverter_output_power",
        "falownik",
        "mocWyjsciowaW",
        device_class=SensorDeviceClass.POWER,
        unit=UnitOfPower.WATT,
        precision=0,
    ),
    _diag_sensor(
        "gen_power",
        "falownik",
        "mocPortuGenW",
        device_class=SensorDeviceClass.POWER,
        unit=UnitOfPower.WATT,
        precision=0,
    ),
    *(desc for nr in (1, 2, 3, 4) for desc in _pv_sensors(nr)),
)


def _initial_enabled(
    description: ProfitEmsSensorDescription,
    data: Data,
    supported: set[str] | None,
) -> bool:
    key = description.key
    if key in ENERGY_FIELDS:
        energy = data.get("energiaDzis") or {}
        return energy.get(ENERGY_FIELDS[key]) is not None
    if key.startswith(("pv1_", "pv2_")):
        return True
    if key.startswith("pv3_"):
        return _pv_string(data, 3) is not None
    if key.startswith("pv4_"):
        return _pv_string(data, 4) is not None
    if key in SENSOR_SUPPORTED_FIELDS and supported is not None:
        return SENSOR_SUPPORTED_FIELDS[key] in supported
    if key == "backup_power":
        teraz = data.get("teraz")
        if not isinstance(teraz, dict) or "wyjscieAwaryjneW" not in teraz:
            return True
        has_ac_reading = any(teraz.get(k) is not None for k in ("pvW", "domW", "siecW"))
        if not has_ac_reading:
            return True
        return teraz["wyjscieAwaryjneW"] is not None
    if key in DIAGNOSTIC_FIELDS:
        if data.get("diagnostyka") is None:
            return True
        section, field = DIAGNOSTIC_FIELDS[key]
        section_data = _diag_section(data, section)
        if field not in section_data:
            return True
        return section_data[field] is not None
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProfitEmsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    # Parameters and counters not reported by a given inverter brand or BMS are created disabled,
    # so they do not clutter the device; the user can still enable them manually.
    data = entry.runtime_data.data or {}
    supported = supported_diagnostic_fields(data)
    enable_supported_entities(
        hass, "sensor", data.get("numerBramki"), SENSOR_SUPPORTED_FIELDS, supported
    )
    descriptions = [
        description
        if _initial_enabled(description, data, supported)
        else replace(description, entity_registry_enabled_default=False)
        for description in SENSORS
    ]
    async_add_entities(ProfitEmsSensor(entry.runtime_data, description) for description in descriptions)


class ProfitEmsSensor(ProfitEmsEntity, SensorEntity):
    """A value read from the installation data."""

    entity_description: ProfitEmsSensorDescription
    # The plan starts at the current minute and the hourly prices are long lists: recording them would add
    # a new attributes row every minute. They stay available to automations, only the database skips them.
    _unrecorded_attributes = frozenset(
        {"plan", "plan_today", "plan_tomorrow", "today", "tomorrow", "prices_today", "prices_tomorrow"}
    )

    @property
    def native_value(self) -> Any:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def last_reset(self) -> datetime | None:
        """Return local midnight for values that start again every day."""
        return dt_util.start_of_local_day() if self.entity_description.resets_daily else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return additional data, such as the plan or hourly prices."""
        if (attributes_fn := self.entity_description.attributes_fn) is None:
            return None
        return attributes_fn(self.coordinator.data)
