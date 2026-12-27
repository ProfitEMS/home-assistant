"""Base entity for the ProfitEMS integration."""

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ProfitEmsCoordinator


def supported_diagnostic_fields(data: Mapping[str, Any]) -> set[str] | None:
    """Return explicit diagnostic fields supported by the inverter, or None on older servers."""
    raw = data.get("obslugiwanaDiagnostyka")
    if not isinstance(raw, list):
        return None
    return {item for item in raw if isinstance(item, str)}


def enable_supported_entities(
    hass: HomeAssistant,
    platform: str,
    serial: str | None,
    field_by_key: Mapping[str, str],
    supported: set[str] | None,
) -> None:
    """Re-enable entities previously disabled by the integration when the inverter supports them."""
    if supported is None or not isinstance(serial, str) or not serial:
        return
    registry = er.async_get(hass)
    for key, field_path in field_by_key.items():
        if field_path not in supported:
            continue
        entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{serial}_{key}")
        if entity_id is None:
            continue
        reg_entry = registry.async_get(entity_id)
        if (
            reg_entry is not None
            and reg_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        ):
            registry.async_update_entity(entity_id, disabled_by=None)


class ProfitEmsEntity(CoordinatorEntity[ProfitEmsCoordinator]):
    """An entity of one EMS Connect gateway."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: ProfitEmsCoordinator, description: EntityDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        serial = coordinator.data["numerBramki"]
        self._attr_unique_id = f"{serial}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            manufacturer="ProfitEMS",
            model="EMS Connect",
            name=f"ProfitEMS {serial}",
            serial_number=serial,
            configuration_url="https://panel.profitems.pl",
        )
