"""Tests for setup, entities and the warning threshold."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.server_monitor.checks import CheckResult
from custom_components.server_monitor.const import DOMAIN

OK = CheckResult(success=True, response_time=12.3, status_code=200)
FAIL = CheckResult(success=False, error="Unexpected HTTP status 503", status_code=503)


@pytest.fixture
def website_check():
    with patch(
        "custom_components.server_monitor.checks.check_website", new_callable=AsyncMock
    ) as mock:
        mock.return_value = OK
        yield mock


@pytest.fixture
def cert_expiry():
    with patch(
        "custom_components.server_monitor.checks.get_certificate_expiry",
        new_callable=AsyncMock,
    ) as mock:
        mock.return_value = dt_util.utcnow() + timedelta(days=10, hours=1)
        yield mock


async def _setup(hass: HomeAssistant, **options) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example",
        data={"check_type": "website", "url": "https://example.com"},
        options={"interval": 60, "timeout": 10, **options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_website_entities(
    hass: HomeAssistant, website_check, cert_expiry
) -> None:
    entry = await _setup(hass, warning_threshold=1, ssl_expiry_days=14)
    assert entry.state is ConfigEntryState.LOADED

    assert hass.states.get("binary_sensor.example").state == STATE_ON
    assert hass.states.get("sensor.example_status").state == "online"
    assert float(hass.states.get("sensor.example_response_time").state) == 12.3
    assert hass.states.get("sensor.example_http_status_code").state == "200"
    assert hass.states.get("sensor.example_last_error").state == STATE_UNKNOWN
    assert hass.states.get("sensor.example_consecutive_failures").state == "0"
    assert hass.states.get("sensor.example_last_online").state != STATE_UNKNOWN
    assert hass.states.get("sensor.example_last_offline").state == STATE_UNKNOWN
    assert (
        hass.states.get("sensor.example_ssl_certificate_expiry").state != STATE_UNKNOWN
    )
    assert (
        hass.states.get("sensor.example_ssl_certificate_days_remaining").state == "10"
    )
    # 10 days left, warning at 14: the problem sensor is on.
    assert (
        hass.states.get("binary_sensor.example_ssl_certificate_expiring").state
        == STATE_ON
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_warning_threshold(
    hass: HomeAssistant,
    website_check,
    cert_expiry,
    freezer: FrozenDateTimeFactory,
) -> None:
    await _setup(hass, warning_threshold=2, ssl_expiry_days=5)
    assert (
        hass.states.get("binary_sensor.example_ssl_certificate_expiring").state
        == STATE_OFF
    )

    async def tick() -> None:
        freezer.tick(timedelta(seconds=61))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    # First failure: below the threshold, so warning but still connected.
    website_check.return_value = FAIL
    await tick()
    assert hass.states.get("sensor.example_status").state == "warning"
    assert hass.states.get("binary_sensor.example").state == STATE_ON
    assert hass.states.get("sensor.example_consecutive_failures").state == "1"
    assert hass.states.get("sensor.example_last_error").state == FAIL.error
    assert hass.states.get("sensor.example_response_time").state == STATE_UNKNOWN

    # Second failure reaches the threshold: offline.
    await tick()
    assert hass.states.get("sensor.example_status").state == "offline"
    assert hass.states.get("binary_sensor.example").state == STATE_OFF
    went_offline = hass.states.get("sensor.example_last_offline").state
    assert went_offline != STATE_UNKNOWN

    # Staying offline does not move the "went offline" time.
    await tick()
    assert hass.states.get("sensor.example_last_offline").state == went_offline
    assert hass.states.get("sensor.example_consecutive_failures").state == "3"
    # Offline for one interval so far.
    assert float(
        hass.states.get("sensor.example_outage_duration").state
    ) == pytest.approx(61 / 60)

    # Recovery.
    website_check.return_value = OK
    await tick()
    assert hass.states.get("sensor.example_status").state == "online"
    assert hass.states.get("binary_sensor.example").state == STATE_ON
    assert hass.states.get("sensor.example_consecutive_failures").state == "0"
    # The outage lasted two intervals, and stays reported after recovery.
    assert float(
        hass.states.get("sensor.example_outage_duration").state
    ) == pytest.approx(122 / 60)
    # Checks: up, warning (counts as up), down, down, up.
    for window in ("24_hours", "7_days", "30_days"):
        assert float(hass.states.get(f"sensor.example_uptime_{window}").state) == 60.0

    # The certificate was only fetched once (it is cached for an hour).
    assert cert_expiry.await_count == 1


async def test_ping_and_port_entities(hass: HomeAssistant) -> None:
    with (
        patch(
            "custom_components.server_monitor.checks.check_ping",
            new_callable=AsyncMock,
            return_value=CheckResult(success=True, response_time=1.5, packet_loss=0.0),
        ),
        patch(
            "custom_components.server_monitor.checks.check_port",
            new_callable=AsyncMock,
            return_value=CheckResult(
                success=False, error="Connection refused on port 22"
            ),
        ),
        patch("custom_components.server_monitor._icmp_privileged", return_value=False),
    ):
        ping = MockConfigEntry(
            domain=DOMAIN,
            title="Router",
            data={"check_type": "ping", "host": "192.168.1.1"},
            options={},
        )
        port = MockConfigEntry(
            domain=DOMAIN,
            title="NAS SSH",
            data={"check_type": "port", "host": "nas", "port": 22},
            options={},
        )
        for entry in (ping, port):
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.router").state == STATE_ON
    assert hass.states.get("sensor.router_packet_loss").state == "0.0"
    assert hass.states.get("sensor.router_http_status_code") is None
    assert hass.states.get("binary_sensor.router_ssl_certificate_expiring") is None

    # Default threshold is 1: one failure means offline.
    assert hass.states.get("binary_sensor.nas_ssh").state == STATE_OFF
    assert hass.states.get("sensor.nas_ssh_status").state == "offline"
    assert hass.states.get("sensor.nas_ssh_packet_loss") is None


async def test_state_restored(
    hass: HomeAssistant, hass_storage, website_check, cert_expiry
) -> None:
    """Uptime history and outage data survive a restart."""
    hour = int(dt_util.utcnow().timestamp()) // 3600
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Example",
        data={"check_type": "website", "url": "https://example.com"},
        options={},
    )
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {
            "consecutive_failures": 0,
            "status": "online",
            "last_online": None,
            "last_offline": "2026-01-01T00:00:00+00:00",
            "last_outage_duration": 600,
            "uptime_buckets": [
                [hour - 1, 1, 4],  # within 24 hours
                [hour - 100, 0, 5],  # within 7 days
                [hour - 5000, 0, 9],  # too old, dropped
            ],
        },
    }
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert float(hass.states.get("sensor.example_outage_duration").state) == 10
    # 24 hours: (1 + 1 now) / (4 + 1) checks up.
    assert float(hass.states.get("sensor.example_uptime_24_hours").state) == 40.0
    # 7 and 30 days: 2 up of 10.
    assert float(hass.states.get("sensor.example_uptime_7_days").state) == 20.0
    assert float(hass.states.get("sensor.example_uptime_30_days").state) == 20.0
    assert hass.states.get("sensor.example_last_offline").state.startswith("2026-01-01")
