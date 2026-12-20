"""Sensors for Server Monitor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CHECK_PING, CHECK_WEBSITE, STATUSES
from .coordinator import (
    UPTIME_WINDOWS,
    MonitorData,
    ServerMonitorConfigEntry,
    ServerMonitorCoordinator,
)
from .entity import ServerMonitorEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ServerMonitorSensorDescription(SensorEntityDescription):
    """Describes a Server Monitor sensor."""

    value_fn: Callable[[MonitorData], Any]
    exists_fn: Callable[[ServerMonitorCoordinator], bool] = lambda _: True


def _is_website(c: ServerMonitorCoordinator) -> bool:
    return c.check_type == CHECK_WEBSITE


def _has_ssl(c: ServerMonitorCoordinator) -> bool:
    return c.https_target is not None


SENSORS: tuple[ServerMonitorSensorDescription, ...] = (
    ServerMonitorSensorDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=STATUSES,
        value_fn=lambda d: d.status,
    ),
    ServerMonitorSensorDescription(
        key="response_time",
        translation_key="response_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d.result.response_time,
    ),
    ServerMonitorSensorDescription(
        key="http_status",
        translation_key="http_status",
        exists_fn=_is_website,
        value_fn=lambda d: d.result.status_code,
    ),
    ServerMonitorSensorDescription(
        key="packet_loss",
        translation_key="packet_loss",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        exists_fn=lambda c: c.check_type == CHECK_PING,
        value_fn=lambda d: d.result.packet_loss,
    ),
    ServerMonitorSensorDescription(
        key="last_error",
        translation_key="last_error",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.result.error,
    ),
    ServerMonitorSensorDescription(
        key="consecutive_failures",
        translation_key="consecutive_failures",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.consecutive_failures,
    ),
    ServerMonitorSensorDescription(
        key="last_online",
        translation_key="last_online",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.last_online,
    ),
    ServerMonitorSensorDescription(
        key="last_offline",
        translation_key="last_offline",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.last_offline,
    ),
    ServerMonitorSensorDescription(
        key="outage_duration",
        translation_key="outage_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        value_fn=lambda d: d.outage_duration,
    ),
    *(
        ServerMonitorSensorDescription(
            key=f"uptime_{hours}h",
            translation_key=f"uptime_{hours}h",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
            value_fn=lambda d, hours=hours: d.uptime.get(hours),
        )
        for hours in UPTIME_WINDOWS
    ),
    ServerMonitorSensorDescription(
        key="last_check",
        translation_key="last_check",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda d: d.last_check,
    ),
    ServerMonitorSensorDescription(
        key="ssl_expiry",
        translation_key="ssl_expiry",
        device_class=SensorDeviceClass.TIMESTAMP,
        exists_fn=_has_ssl,
        value_fn=lambda d: d.ssl_expiry,
    ),
    ServerMonitorSensorDescription(
        key="ssl_days_remaining",
        translation_key="ssl_days_remaining",
        native_unit_of_measurement=UnitOfTime.DAYS,
        exists_fn=_has_ssl,
        value_fn=lambda d: d.ssl_days_remaining,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ServerMonitorConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors for a monitored server."""
    coordinator = entry.runtime_data
    async_add_entities(
        ServerMonitorSensor(coordinator, description)
        for description in SENSORS
        if description.exists_fn(coordinator)
    )


class ServerMonitorSensor(ServerMonitorEntity, SensorEntity):
    """A sensor reporting one aspect of a server check."""

    entity_description: ServerMonitorSensorDescription

    @property
    def native_value(self) -> str | int | float | datetime | None:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)
