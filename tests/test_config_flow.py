"""Tests for the Server Monitor config and options flows."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.server_monitor.checks import CheckResult
from custom_components.server_monitor.const import DOMAIN

OK = CheckResult(success=True, response_time=5.0, status_code=200)


@pytest.fixture(autouse=True)
def mock_checks():
    """Keep entry setup from touching the network."""
    with (
        patch("custom_components.server_monitor.checks.check_ping", return_value=OK),
        patch("custom_components.server_monitor.checks.check_port", return_value=OK),
        patch("custom_components.server_monitor.checks.check_website", return_value=OK),
        patch(
            "custom_components.server_monitor.checks.get_certificate_expiry",
            side_effect=OSError("no tls"),
        ),
        patch("custom_components.server_monitor._icmp_privileged", return_value=True),
    ):
        yield


async def _start(hass: HomeAssistant, check_type: str):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": check_type}
    )


async def test_ping_flow(hass: HomeAssistant) -> None:
    result = await _start(hass, "ping")
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "host": " 192.168.1.10 ",
            "interval": 30,
            "timeout": 5,
            "warning_threshold": 3,
            "ping_count": 2,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "192.168.1.10"
    assert result["data"] == {"check_type": "ping", "host": "192.168.1.10"}
    assert result["options"] == {
        "interval": 30,
        "timeout": 5,
        "warning_threshold": 3,
        "ping_count": 2,
    }
    await hass.async_block_till_done()

    # The same host cannot be added twice.
    result = await _start(hass, "ping")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "192.168.1.10"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_port_flow(hass: HomeAssistant) -> None:
    result = await _start(hass, "port")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"name": "NAS SSH", "host": "nas.local", "port": 22}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "NAS SSH"
    assert result["data"] == {"check_type": "port", "host": "nas.local", "port": 22}
    await hass.async_block_till_done()


async def test_invalid_host(hass: HomeAssistant) -> None:
    result = await _start(hass, "port")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": "http://nas.local/", "port": 22}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"host": "invalid_host"}


async def test_website_flow(hass: HomeAssistant) -> None:
    result = await _start(hass, "website")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"url": "ftp://example.com", "request": {}, "validation": {}},
    )
    assert result["errors"] == {"url": "invalid_url"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": "https://example.com/health",
            "request": {"method": "GET", "follow_redirects": True, "verify_ssl": True},
            "validation": {
                "status_codes": "200-299,abc",
                "pattern_online": "match_online",
                "ssl_expiry_days": 14,
            },
        },
    )
    assert result["errors"] == {"base": "invalid_status_codes"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": "https://example.com/health",
            "request": {
                "method": "POST",
                "post_data": "ping=1",
                "request_headers": "X-Token: abc",
                "username": "me",
                "password": "secret",
                "follow_redirects": False,
                "verify_ssl": False,
            },
            "validation": {
                "status_codes": "200-299",
                "pattern": '"status":\\s*"ok"',
                "pattern_online": "match_online",
                "response_header": "Content-Type: json",
                "ssl_expiry_days": 21,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "example.com"
    assert result["data"] == {
        "check_type": "website",
        "url": "https://example.com/health",
    }
    assert result["options"]["method"] == "POST"
    assert result["options"]["password"] == "secret"
    assert result["options"]["ssl_expiry_days"] == 21
    assert "request" not in result["options"]
    await hass.async_block_till_done()


async def test_website_invalid_pattern(hass: HomeAssistant) -> None:
    result = await _start(hass, "website")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "url": "http://example.com",
            "request": {"method": "GET", "follow_redirects": True, "verify_ssl": True},
            "validation": {
                "status_codes": "2xx",
                "pattern": "([unclosed",
                "pattern_online": "match_online",
                "ssl_expiry_days": 14,
            },
        },
    )
    assert result["errors"] == {"base": "invalid_pattern"}


async def test_options_flow(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="example.com",
        data={"check_type": "website", "url": "https://example.com"},
        options={
            "interval": 60,
            "timeout": 10,
            "warning_threshold": 1,
            "pattern": "old",
        },
        unique_id="website:https://example.com",
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "interval": 120,
            "timeout": 5,
            "warning_threshold": 2,
            "request": {"method": "HEAD", "follow_redirects": True, "verify_ssl": True},
            "validation": {
                "status_codes": "200-399",
                "pattern_online": "match_online",
                "ssl_expiry_days": 7,
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["interval"] == 120
    assert entry.options["method"] == "HEAD"
    assert "pattern" not in entry.options  # cleared field is removed
    assert entry.runtime_data.update_interval.total_seconds() == 120
