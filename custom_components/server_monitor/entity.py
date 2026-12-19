"""Base entity for Server Monitor."""

from __future__ import annotations

from homeassistant.const import CONF_URL
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CHECK_PING, CHECK_PORT, DOMAIN
from .coordinator import ServerMonitorCoordinator

MODELS = {
    CHECK_PING: "Ping check",
    CHECK_PORT: "TCP port check",
}


class ServerMonitorEntity(CoordinatorEntity[ServerMonitorCoordinator]):
    """An entity belonging to one monitored server."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: ServerMonitorCoordinator, description: EntityDescription
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Server Monitor",
            model=MODELS.get(coordinator.check_type, "Website check"),
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=entry.data.get(CONF_URL),
        )
