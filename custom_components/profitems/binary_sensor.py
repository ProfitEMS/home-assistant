"""Binary sensors of the ProfitEMS integration: ready-made signals for automations."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ProfitEmsConfigEntry
from .entity import ProfitEmsEntity

type Data = dict[str, Any]


def _grid_phase_loss(data: Data) -> bool | None:
    diag = data.get("diagnostyka")
    siec = diag.get("siec") if isinstance(diag, dict) else None
    return siec.get("brakFazy") if isinstance(siec, dict) else None


@dataclass(frozen=True, kw_only=True)
class ProfitEmsBinaryDescription(BinarySensorEntityDescription):
    """Describes where a binary sensor reads its value."""

    value_fn: Callable[[Data], bool | None]


BINARY_SENSORS = (
    ProfitEmsBinaryDescription(
        key="pv_surplus_active",
        translation_key="pv_surplus_active",
        value_fn=lambda data: (data.get("sygnaly") or {}).get("nadwyzkaPv"),
    ),
    ProfitEmsBinaryDescription(
        key="battery_full",
        translation_key="battery_full",
        value_fn=lambda data: (data.get("sygnaly") or {}).get("bateriaPelna"),
    ),
    ProfitEmsBinaryDescription(
        key="cheapest_hour_now",
        translation_key="cheapest_hour_now",
        value_fn=lambda data: (data.get("sygnaly") or {}).get("najtanszaGodzinaDnia"),
    ),
    ProfitEmsBinaryDescription(
        key="control_active",
        translation_key="control_active",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (data.get("system") or {}).get("sterowanieAktywne"),
    ),
    ProfitEmsBinaryDescription(
        key="island_mode",
        translation_key="island_mode",
        value_fn=lambda data: (data.get("polaczenie") or {}).get("pracaWyspowa"),
    ),
    ProfitEmsBinaryDescription(
        key="grid_phase_loss",
        translation_key="grid_phase_loss",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_grid_phase_loss,
    ),
)


def _initial_enabled(description: ProfitEmsBinaryDescription, data: Data) -> bool:
    if description.key == "grid_phase_loss":
        if data.get("diagnostyka") is None:
            return True
        return description.value_fn(data) is not None
    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProfitEmsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    data = entry.runtime_data.data or {}
    descriptions = [
        description
        if _initial_enabled(description, data)
        else replace(description, entity_registry_enabled_default=False)
        for description in BINARY_SENSORS
    ]
    async_add_entities(
        ProfitEmsBinarySensor(entry.runtime_data, description)
        for description in descriptions
    )


class ProfitEmsBinarySensor(ProfitEmsEntity, BinarySensorEntity):
    """A yes/no value read from the installation data."""

    entity_description: ProfitEmsBinaryDescription

    @property
    def is_on(self) -> bool | None:
        """Return the state; None means the server has no data for it."""
        return self.entity_description.value_fn(self.coordinator.data)
