"""The Server Monitor integration.

Monitors servers with ping, TCP port and website checks (modelled on
PHP Server Monitor) and exposes the results as Home Assistant entities.
"""

from __future__ import annotations

import asyncio
import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey
from icmplib import SocketPermissionError, async_ping

from .const import CHECK_PING, CONF_CHECK_TYPE, DOMAIN
from .coordinator import ServerMonitorConfigEntry, ServerMonitorCoordinator

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

ICMP_PRIVILEGED_KEY: HassKey[asyncio.Future[bool]] = HassKey(f"{DOMAIN}_icmp")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration."""
    return True


async def _icmp_privileged(hass: HomeAssistant) -> bool:
    """Work out once whether raw ICMP sockets are allowed."""
    if (fut := hass.data.get(ICMP_PRIVILEGED_KEY)) is None:
        fut = hass.data[ICMP_PRIVILEGED_KEY] = hass.loop.create_future()
        try:
            await async_ping("127.0.0.1", count=0, timeout=0, privileged=True)
            privileged = True
        except SocketPermissionError:
            _LOGGER.debug("Raw ICMP sockets not permitted, using unprivileged ping")
            privileged = False
        fut.set_result(privileged)
    return await fut


async def async_setup_entry(
    hass: HomeAssistant, entry: ServerMonitorConfigEntry
) -> bool:
    """Set up a monitored server from a config entry."""
    privileged = True
    if entry.data[CONF_CHECK_TYPE] == CHECK_PING:
        privileged = await _icmp_privileged(hass)

    coordinator = ServerMonitorCoordinator(hass, entry, icmp_privileged=privileged)
    await coordinator.async_load_state()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ServerMonitorConfigEntry
) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: ServerMonitorConfigEntry
) -> None:
    """Remove persisted state when the entry is deleted."""
    coordinator = ServerMonitorCoordinator(hass, entry)
    await coordinator.async_remove_state()
