"""Check implementations for Server Monitor.

Each check returns a CheckResult. Checks never raise for an unreachable
target: a failure is a normal, reportable outcome.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import re
import socket
import time
from urllib.parse import urlsplit

import aiohttp
from cryptography import x509
from homeassistant.util.ssl import get_default_no_verify_context
from icmplib import ICMPLibError, NameLookupError, async_ping

from .const import PATTERN_MATCH_OFFLINE

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_ERROR_LENGTH = 250


@dataclass(slots=True)
class CheckResult:
    """Outcome of a single check."""

    success: bool
    response_time: float | None = None  # milliseconds
    error: str | None = None
    status_code: int | None = None
    packet_loss: float | None = None  # percent


def _fail(error: str, **kwargs) -> CheckResult:
    return CheckResult(success=False, error=error[:MAX_ERROR_LENGTH], **kwargs)


def _elapsed_ms(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 1)


# --------------------------------------------------------------------------
# Parsing helpers (shared with the config flow for validation)
# --------------------------------------------------------------------------


def parse_status_codes(value: str) -> list[tuple[int, int]]:
    """Parse "200-299, 301, 404" into inclusive ranges.

    Raises ValueError on invalid input.
    """
    ranges: list[tuple[int, int]] = []
    for raw in value.split(","):
        part = raw.strip()
        if not part:
            continue
        if part.lower().endswith("xx") and len(part) == 3 and part[0].isdigit():
            low = int(part[0]) * 100
            ranges.append((low, low + 99))
            continue
        if "-" in part:
            low_s, high_s = part.split("-", 1)
            low, high = int(low_s), int(high_s)
        else:
            low = high = int(part)
        if not 100 <= low <= high <= 599:
            raise ValueError(f"Invalid status code range: {part}")
        ranges.append((low, high))
    if not ranges:
        raise ValueError("No status codes given")
    return ranges


def status_code_allowed(code: int, ranges: list[tuple[int, int]]) -> bool:
    """Return True if code falls in any of the ranges."""
    return any(low <= code <= high for low, high in ranges)


def parse_headers(value: str) -> dict[str, str]:
    """Parse "Name: value" lines into a dict. Raises ValueError."""
    headers: dict[str, str] = {}
    for line in value.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"Header line has no colon: {line}")
        name, val = line.split(":", 1)
        if not name.strip():
            raise ValueError(f"Header line has no name: {line}")
        headers[name.strip()] = val.strip()
    return headers


def parse_response_header(value: str) -> tuple[str, re.Pattern[str] | None]:
    """Parse the expected response header "Name" or "Name: regex"."""
    if ":" in value:
        name, pattern = value.split(":", 1)
        pattern = pattern.strip()
        return name.strip(), re.compile(pattern, re.IGNORECASE) if pattern else None
    return value.strip(), None


# --------------------------------------------------------------------------
# Ping
# --------------------------------------------------------------------------


async def check_ping(
    host: str, count: int, timeout: float, privileged: bool
) -> CheckResult:
    """Ping a host with ICMP echo requests."""
    try:
        result = await async_ping(
            host,
            count=count,
            interval=0.2,
            timeout=timeout,
            privileged=privileged,
        )
    except NameLookupError:
        return _fail(f"Could not resolve host {host}")
    except ICMPLibError as err:
        return _fail(f"Ping failed: {err}")

    loss = round(result.packet_loss * 100, 1)
    if not result.is_alive:
        return _fail("No reply (100% packet loss)", packet_loss=loss)
    return CheckResult(
        success=True, response_time=round(result.avg_rtt, 1), packet_loss=loss
    )


# --------------------------------------------------------------------------
# TCP port ("service" in PHP Server Monitor)
# --------------------------------------------------------------------------


async def check_port(host: str, port: int, timeout: float) -> CheckResult:
    """Open a TCP connection to host:port."""
    start = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            _, writer = await asyncio.open_connection(host, port)
    except TimeoutError:
        return _fail(f"Timed out after {timeout:g}s")
    except socket.gaierror:
        return _fail(f"Could not resolve host {host}")
    except ConnectionRefusedError:
        return _fail(f"Connection refused on port {port}")
    except OSError as err:
        return _fail(f"Connection failed: {err.strerror or err}")
    elapsed = _elapsed_ms(start)
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return CheckResult(success=True, response_time=elapsed)


# --------------------------------------------------------------------------
# Website
# --------------------------------------------------------------------------


@dataclass(slots=True)
class WebsiteOptions:
    """Settings for a website check."""

    url: str
    method: str = "GET"
    timeout: float = 10
    post_data: str = ""
    request_headers: dict[str, str] | None = None
    username: str = ""
    password: str = ""
    status_codes: list[tuple[int, int]] | None = None
    pattern: re.Pattern[str] | None = None
    pattern_mode: str = "match_online"
    response_header: tuple[str, re.Pattern[str] | None] | None = None
    follow_redirects: bool = True


async def check_website(
    session: aiohttp.ClientSession, opts: WebsiteOptions
) -> CheckResult:
    """Request a URL and validate the response."""
    auth = aiohttp.BasicAuth(opts.username, opts.password) if opts.username else None
    data = opts.post_data if opts.post_data and opts.method != "GET" else None
    start = time.monotonic()
    try:
        async with session.request(
            opts.method,
            opts.url,
            data=data,
            headers=opts.request_headers or None,
            auth=auth,
            allow_redirects=opts.follow_redirects,
            timeout=aiohttp.ClientTimeout(total=opts.timeout),
        ) as resp:
            body: str | None = None
            if opts.pattern is not None and opts.method != "HEAD":
                raw = await resp.content.read(MAX_BODY_BYTES)
                body = raw.decode(resp.get_encoding() or "utf-8", errors="replace")
            elapsed = _elapsed_ms(start)
            status = resp.status
            headers = resp.headers
    except TimeoutError:
        return _fail(f"Timed out after {opts.timeout:g}s")
    except aiohttp.ClientConnectorCertificateError as err:
        return _fail(f"SSL certificate error: {err.certificate_error}")
    except aiohttp.ClientSSLError as err:
        return _fail(f"SSL error: {err}")
    except aiohttp.ClientConnectorDNSError:
        return _fail(f"Could not resolve host {urlsplit(opts.url).hostname}")
    except aiohttp.ClientConnectorError as err:
        return _fail(f"Connection failed: {err.os_error.strerror or err}")
    except aiohttp.TooManyRedirects:
        return _fail("Too many redirects")
    except aiohttp.ClientError as err:
        return _fail(f"Request failed: {err}")

    def fail(msg: str) -> CheckResult:
        return _fail(msg, response_time=elapsed, status_code=status)

    ranges = opts.status_codes or [(200, 399)]
    if not status_code_allowed(status, ranges):
        return fail(f"Unexpected HTTP status {status}")

    if opts.response_header is not None:
        name, value_re = opts.response_header
        if name not in headers:
            return fail(f"Response header {name} missing")
        if value_re is not None and not any(
            value_re.search(v) for v in headers.getall(name)
        ):
            return fail(f"Response header {name} did not match")

    if opts.pattern is not None and body is not None:
        found = opts.pattern.search(body) is not None
        if opts.pattern_mode == PATTERN_MATCH_OFFLINE and found:
            return fail(f"Content matched {opts.pattern.pattern!r}")
        if opts.pattern_mode != PATTERN_MATCH_OFFLINE and not found:
            return fail(f"Content did not match {opts.pattern.pattern!r}")

    return CheckResult(success=True, response_time=elapsed, status_code=status)


# --------------------------------------------------------------------------
# SSL certificate expiry
# --------------------------------------------------------------------------


async def get_certificate_expiry(host: str, port: int, timeout: float) -> datetime:
    """Return the expiry of the certificate the server presents.

    Verification is skipped on purpose so an invalid or expired certificate
    still reports its expiry. Raises OSError / TimeoutError on failure.
    """
    ctx = get_default_no_verify_context()
    async with asyncio.timeout(timeout):
        _, writer = await asyncio.open_connection(
            host, port, ssl=ctx, server_hostname=host
        )
    try:
        ssl_obj = writer.get_extra_info("ssl_object")
        der = ssl_obj.getpeercert(binary_form=True) if ssl_obj else None
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
    if not der:
        raise OSError("Server presented no certificate")
    cert = x509.load_der_x509_certificate(der)
    return cert.not_valid_after_utc.astimezone(UTC)
