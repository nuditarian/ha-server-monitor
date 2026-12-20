"""Coordinator that runs a check and tracks server state."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import re
from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import checks
from .checks import CheckResult
from .const import (
    CHECK_PING,
    CHECK_PORT,
    CHECK_WEBSITE,
    CONF_CHECK_TYPE,
    CONF_FOLLOW_REDIRECTS,
    CONF_INTERVAL,
    CONF_METHOD,
    CONF_PATTERN,
    CONF_PATTERN_ONLINE,
    CONF_PING_COUNT,
    CONF_POST_DATA,
    CONF_REQUEST_HEADERS,
    CONF_RESPONSE_HEADER,
    CONF_SSL_EXPIRY_DAYS,
    CONF_STATUS_CODES,
    CONF_TIMEOUT,
    CONF_WARNING_THRESHOLD,
    DEFAULT_INTERVAL,
    DEFAULT_METHOD,
    DEFAULT_PING_COUNT,
    DEFAULT_SSL_EXPIRY_DAYS,
    DEFAULT_STATUS_CODES,
    DEFAULT_TIMEOUT,
    DEFAULT_WARNING_THRESHOLD,
    DOMAIN,
    PATTERN_MATCH_ONLINE,
    STATUS_OFFLINE,
    STATUS_ONLINE,
    STATUS_WARNING,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)

# Rolling uptime windows, in hours.
UPTIME_WINDOWS = (24, 24 * 7, 24 * 30)
_HOUR = 3600

# The certificate rarely changes, so it is fetched at most this often.
SSL_REFRESH_INTERVAL = timedelta(hours=1)

type ServerMonitorConfigEntry = ConfigEntry[ServerMonitorCoordinator]


@dataclass(slots=True)
class MonitorData:
    """State of a monitored server after the latest check."""

    status: str
    result: CheckResult
    consecutive_failures: int
    last_check: datetime
    last_online: datetime | None = None
    last_offline: datetime | None = None
    ssl_expiry: datetime | None = None
    ssl_error: str | None = field(default=None)
    # Seconds offline: the current outage while offline, else the last one.
    outage_duration: float | None = None
    # Percent of checks not offline, keyed by window length in hours.
    uptime: dict[int, float | None] = field(default_factory=dict)

    @property
    def ssl_days_remaining(self) -> int | None:
        """Whole days until the certificate expires (negative once expired)."""
        if self.ssl_expiry is None:
            return None
        return (self.ssl_expiry - dt_util.utcnow()).days


def https_target(url: str) -> tuple[str, int] | None:
    """Return (host, port) for an https URL, else None."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return None
    return parts.hostname, parts.port or 443


class ServerMonitorCoordinator(DataUpdateCoordinator[MonitorData]):
    """Runs the configured check on an interval."""

    config_entry: ServerMonitorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ServerMonitorConfigEntry,
        icmp_privileged: bool = True,
    ) -> None:
        """Initialize the coordinator."""
        opts = entry.options
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(
                seconds=opts.get(CONF_INTERVAL, DEFAULT_INTERVAL)
            ),
            always_update=False,
        )
        self.check_type: str = entry.data[CONF_CHECK_TYPE]
        self._icmp_privileged = icmp_privileged
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._failures = 0
        self._status: str | None = None
        self._last_online: datetime | None = None
        self._last_offline: datetime | None = None
        self._last_outage_duration: float | None = None
        # Hourly buckets: hour (epoch seconds // 3600) -> [up checks, total checks]
        self._uptime_buckets: dict[int, list[int]] = {}
        self._ssl_expiry: datetime | None = None
        self._ssl_error: str | None = None
        self._ssl_checked: datetime | None = None
        self._website_opts = (
            self._build_website_options() if self.check_type == CHECK_WEBSITE else None
        )
        self.https_target = (
            https_target(entry.data[CONF_URL])
            if self.check_type == CHECK_WEBSITE
            else None
        )

    # ------------------------------------------------------------------
    # Options
    # ------------------------------------------------------------------

    @property
    def timeout(self) -> float:
        """Check timeout in seconds."""
        return float(self.config_entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))

    @property
    def warning_threshold(self) -> int:
        """Consecutive failures before the server is considered offline."""
        return int(
            self.config_entry.options.get(
                CONF_WARNING_THRESHOLD, DEFAULT_WARNING_THRESHOLD
            )
        )

    @property
    def ssl_expiry_days(self) -> int:
        """Days before certificate expiry to raise a warning."""
        return int(
            self.config_entry.options.get(CONF_SSL_EXPIRY_DAYS, DEFAULT_SSL_EXPIRY_DAYS)
        )

    def _build_website_options(self) -> checks.WebsiteOptions:
        data = self.config_entry.data
        opts = self.config_entry.options
        pattern = opts.get(CONF_PATTERN) or ""
        response_header = opts.get(CONF_RESPONSE_HEADER) or ""
        return checks.WebsiteOptions(
            url=data[CONF_URL],
            method=opts.get(CONF_METHOD, DEFAULT_METHOD),
            timeout=self.timeout,
            post_data=opts.get(CONF_POST_DATA) or "",
            request_headers=checks.parse_headers(opts.get(CONF_REQUEST_HEADERS) or ""),
            username=opts.get(CONF_USERNAME) or "",
            password=opts.get(CONF_PASSWORD) or "",
            status_codes=checks.parse_status_codes(
                opts.get(CONF_STATUS_CODES) or DEFAULT_STATUS_CODES
            ),
            pattern=re.compile(pattern, re.IGNORECASE) if pattern else None,
            pattern_mode=opts.get(CONF_PATTERN_ONLINE, PATTERN_MATCH_ONLINE),
            response_header=checks.parse_response_header(response_header)
            if response_header
            else None,
            follow_redirects=opts.get(CONF_FOLLOW_REDIRECTS, True),
        )

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    async def async_load_state(self) -> None:
        """Restore counters and timestamps saved before a restart."""
        stored = await self._store.async_load() or {}
        self._failures = int(stored.get("consecutive_failures", 0))
        self._status = stored.get("status")
        self._last_online = _parse_dt(stored.get("last_online"))
        self._last_offline = _parse_dt(stored.get("last_offline"))
        self._last_outage_duration = stored.get("last_outage_duration")
        self._uptime_buckets = {
            int(hour): [int(up), int(total)]
            for hour, up, total in stored.get("uptime_buckets", [])
        }

    def _state_to_store(self) -> dict[str, Any]:
        return {
            "consecutive_failures": self._failures,
            "status": self._status,
            "last_online": _fmt_dt(self._last_online),
            "last_offline": _fmt_dt(self._last_offline),
            "last_outage_duration": self._last_outage_duration,
            "uptime_buckets": [
                [hour, up, total]
                for hour, (up, total) in sorted(self._uptime_buckets.items())
            ],
        }

    async def async_remove_state(self) -> None:
        """Delete persisted state (called when the entry is removed)."""
        await self._store.async_remove()

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    async def _run_check(self) -> CheckResult:
        data = self.config_entry.data
        if self.check_type == CHECK_PING:
            return await checks.check_ping(
                data[CONF_HOST],
                int(self.config_entry.options.get(CONF_PING_COUNT, DEFAULT_PING_COUNT)),
                self.timeout,
                self._icmp_privileged,
            )
        if self.check_type == CHECK_PORT:
            return await checks.check_port(
                data[CONF_HOST], int(data[CONF_PORT]), self.timeout
            )
        assert self._website_opts is not None
        session = async_get_clientsession(
            self.hass, verify_ssl=self.config_entry.options.get(CONF_VERIFY_SSL, True)
        )
        return await checks.check_website(session, self._website_opts)

    async def _async_refresh_ssl(self, now: datetime) -> None:
        if self.https_target is None:
            return
        if self._ssl_checked is not None and now - self._ssl_checked < (
            SSL_REFRESH_INTERVAL
        ):
            return
        host, port = self.https_target
        try:
            self._ssl_expiry = await checks.get_certificate_expiry(
                host, port, self.timeout
            )
            self._ssl_error = None
        except (OSError, TimeoutError, ValueError) as err:
            # Keep the last known expiry; retry on the next check.
            self._ssl_error = str(err) or type(err).__name__
            _LOGGER.debug("Could not read certificate for %s: %s", host, err)
            return
        self._ssl_checked = now

    async def _async_update_data(self) -> MonitorData:
        result = await self._run_check()
        now = dt_util.utcnow()
        await self._async_refresh_ssl(now)

        if result.success:
            self._failures = 0
            self._last_online = now
            status = STATUS_ONLINE
        else:
            self._failures += 1
            status = (
                STATUS_OFFLINE
                if self._failures >= self.warning_threshold
                else STATUS_WARNING
            )
            if status == STATUS_OFFLINE and self._status != STATUS_OFFLINE:
                self._last_offline = now

        if (
            status == STATUS_ONLINE
            and self._status == STATUS_OFFLINE
            and self._last_offline is not None
        ):
            self._last_outage_duration = round(
                (now - self._last_offline).total_seconds()
            )
        if status == STATUS_OFFLINE and self._last_offline is not None:
            outage_duration: float | None = round(
                (now - self._last_offline).total_seconds()
            )
        else:
            outage_duration = self._last_outage_duration
        self._record_uptime(now, status != STATUS_OFFLINE)

        if status != self._status:
            _LOGGER.info(
                "%s is now %s%s",
                self.config_entry.title,
                status,
                f" ({result.error})" if result.error else "",
            )
        self._status = status
        self._store.async_delay_save(self._state_to_store, 10)

        return MonitorData(
            status=status,
            result=result,
            consecutive_failures=self._failures,
            last_check=now,
            last_online=self._last_online,
            last_offline=self._last_offline,
            ssl_expiry=self._ssl_expiry,
            ssl_error=self._ssl_error,
            outage_duration=outage_duration,
            uptime={hours: self._uptime(now, hours) for hours in UPTIME_WINDOWS},
        )

    # ------------------------------------------------------------------
    # Uptime
    # ------------------------------------------------------------------

    def _record_uptime(self, now: datetime, up: bool) -> None:
        hour = int(now.timestamp()) // _HOUR
        bucket = self._uptime_buckets.setdefault(hour, [0, 0])
        bucket[0] += int(up)
        bucket[1] += 1
        oldest = hour - max(UPTIME_WINDOWS) + 1
        for old in [h for h in self._uptime_buckets if h < oldest]:
            del self._uptime_buckets[old]

    def _uptime(self, now: datetime, hours: int) -> float | None:
        """Percent of checks in the last `hours` hours that were not offline."""
        start = int(now.timestamp()) // _HOUR - hours + 1
        up = total = 0
        for hour, (b_up, b_total) in self._uptime_buckets.items():
            if hour >= start:
                up += b_up
                total += b_total
        return round(up / total * 100, 3) if total else None


def _parse_dt(value: str | None) -> datetime | None:
    return dt_util.parse_datetime(value) if value else None


def _fmt_dt(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
