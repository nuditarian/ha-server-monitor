"""Binary sensors for Server Monitor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import STATUS_OFFLINE
from .coordinator import ServerMonitorConfigEntry, ServerMonitorCoordinator
from .entity import ServerMonitorEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ServerMonitorBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a Server Monitor binary sensor."""

    is_on_fn: Callable[[ServerMonitorCoordinator], bool | None]
    exists_fn: Callable[[ServerMonitorCoordinator], bool] = lambda _: True
    attrs_fn: Callable[[ServerMonitorCoordinator], dict[str, Any]] | None = None


def _ssl_expiring(c: ServerMonitorCoordinator) -> bool | None:
    days = c.data.ssl_days_remaining
    if days is None:
        return None
    return days <= c.ssl_expiry_days


BINARY_SENSORS: tuple[ServerMonitorBinarySensorDescription, ...] = (
    ServerMonitorBinarySensorDescription(
        key="online",
        name=None,  # Main entity: takes the device name.
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        is_on_fn=lambda c: c.data.status != STATUS_OFFLINE,
        attrs_fn=lambda c: {
            "status": c.data.status,
            "consecutive_failures": c.data.consecutive_failures,
            "warning_threshold": c.warning_threshold,
            "last_error": c.data.result.error,
        },
    ),
    ServerMonitorBinarySensorDescription(
        key="ssl_expiring",
        translation_key="ssl_expiring",
        device_class=BinarySensorDeviceClass.PROBLEM,
        exists_fn=lambda c: c.https_target is not None,
        is_on_fn=_ssl_expiring,
        attrs_fn=lambda c: {
            "days_remaining": c.data.ssl_days_remaining,
            "warning_days": c.ssl_expiry_days,
            "error": c.data.ssl_error,
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ServerMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors for a monitored server."""
    coordinator = entry.runtime_data
    async_add_entities(
        ServerMonitorBinarySensor(coordinator, description)
        for description in BINARY_SENSORS
        if description.exists_fn(coordinator)
    )


class ServerMonitorBinarySensor(ServerMonitorEntity, BinarySensorEntity):
    """Binary sensor for a monitored server."""

    entity_description: ServerMonitorBinarySensorDescription

    @property
    def is_on(self) -> bool | None:
        """Return the state."""
        return self.entity_description.is_on_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)
