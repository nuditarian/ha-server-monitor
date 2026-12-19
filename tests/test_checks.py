"""Tests for the check implementations."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import re
import ssl

from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import pytest

from custom_components.server_monitor import checks
from custom_components.server_monitor.checks import WebsiteOptions

# These tests talk to servers on 127.0.0.1.
pytestmark = pytest.mark.usefixtures("socket_enabled")


def test_parse_status_codes() -> None:
    assert checks.parse_status_codes("200-299, 301,2xx") == [
        (200, 299),
        (301, 301),
        (200, 299),
    ]
    for bad in ("", "abc", "99", "300-200", "200-700"):
        with pytest.raises(ValueError):
            checks.parse_status_codes(bad)


def test_parse_headers() -> None:
    assert checks.parse_headers("X-A: 1\n\nAccept:  text/html ") == {
        "X-A": "1",
        "Accept": "text/html",
    }
    with pytest.raises(ValueError):
        checks.parse_headers("no colon here")


def test_parse_response_header() -> None:
    assert checks.parse_response_header("Server") == ("Server", None)
    name, pattern = checks.parse_response_header("Server: ngin.")
    assert name == "Server" and pattern.search("NGINX")


async def test_port_open_and_closed() -> None:
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        result = await checks.check_port("127.0.0.1", port, 2)
    assert result.success
    assert result.response_time is not None

    # Port is closed now that the server has stopped.
    result = await checks.check_port("127.0.0.1", port, 2)
    assert not result.success
    assert "refused" in result.error


@pytest.fixture
async def web_server():
    """Run a small local web server for website checks."""

    async def ok(request: web.Request) -> web.Response:
        return web.Response(
            text="Hello world, all systems OK", headers={"X-App": "demo-1.2"}
        )

    async def echo(request: web.Request) -> web.Response:
        body = await request.text()
        return web.Response(
            text=f"{request.method} {body} {request.headers.get('X-Token')} "
            f"{request.headers.get('Authorization')}"
        )

    async def error(request: web.Request) -> web.Response:
        return web.Response(status=503, text="down")

    async def redirect(request: web.Request) -> web.Response:
        raise web.HTTPFound("/ok")

    async def slow(request: web.Request) -> web.Response:
        await asyncio.sleep(2)
        return web.Response(text="late")

    app = web.Application()
    app.router.add_route("*", "/ok", ok)
    app.router.add_route("*", "/echo", echo)
    app.router.add_get("/error", error)
    app.router.add_get("/redirect", redirect)
    app.router.add_get("/slow", slow)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    yield server
    await server.close()


async def test_website_checks(hass, web_server) -> None:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    session = async_get_clientsession(hass)
    base = str(web_server.make_url(""))

    res = await checks.check_website(session, WebsiteOptions(url=f"{base}/ok"))
    assert res.success and res.status_code == 200

    res = await checks.check_website(session, WebsiteOptions(url=f"{base}/error"))
    assert not res.success and res.status_code == 503
    assert "503" in res.error

    res = await checks.check_website(
        session,
        WebsiteOptions(url=f"{base}/error", status_codes=[(200, 299), (503, 503)]),
    )
    assert res.success

    # Pattern must match / must not match.
    res = await checks.check_website(
        session,
        WebsiteOptions(url=f"{base}/ok", pattern=re.compile("systems ok", re.I)),
    )
    assert res.success
    res = await checks.check_website(
        session, WebsiteOptions(url=f"{base}/ok", pattern=re.compile("maintenance"))
    )
    assert not res.success and "did not match" in res.error
    res = await checks.check_website(
        session,
        WebsiteOptions(
            url=f"{base}/ok",
            pattern=re.compile("hello", re.I),
            pattern_mode="match_offline",
        ),
    )
    assert not res.success

    # Response header presence and value.
    res = await checks.check_website(
        session,
        WebsiteOptions(
            url=f"{base}/ok",
            response_header=checks.parse_response_header("X-App: demo-1"),
        ),
    )
    assert res.success
    res = await checks.check_website(
        session,
        WebsiteOptions(url=f"{base}/ok", response_header=("X-Missing", None)),
    )
    assert not res.success and "missing" in res.error

    # POST body, request headers and basic auth reach the server.
    res = await checks.check_website(
        session,
        WebsiteOptions(
            url=f"{base}/echo",
            method="POST",
            post_data="a=1",
            request_headers={"X-Token": "abc"},
            username="user",
            password="pw",
            pattern=re.compile(r"^POST a=1 abc Basic dXNlcjpwdw==$"),
        ),
    )
    assert res.success, res.error

    # Redirect handling.
    res = await checks.check_website(session, WebsiteOptions(url=f"{base}/redirect"))
    assert res.success and res.status_code == 200
    res = await checks.check_website(
        session,
        WebsiteOptions(
            url=f"{base}/redirect", follow_redirects=False, status_codes=[(200, 299)]
        ),
    )
    assert not res.success and res.status_code == 302

    # Timeout.
    res = await checks.check_website(
        session, WebsiteOptions(url=f"{base}/slow", timeout=0.5)
    )
    assert not res.success and "Timed out" in res.error

    # Connection refused.
    res = await checks.check_website(
        session, WebsiteOptions(url="http://127.0.0.1:1/", timeout=2)
    )
    assert not res.success and "Connection failed" in res.error


def _self_signed(tmp_path, expires: datetime):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(expires)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


async def test_certificate_expiry(tmp_path) -> None:
    expires = datetime(2031, 5, 4, 3, 2, 1, tzinfo=UTC)
    cert_path, key_path = _self_signed(tmp_path, expires)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert_path, key_path)

    async def handle(reader, writer):
        try:
            await reader.read(1)
        except (ConnectionError, ssl.SSLError):
            pass
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    port = server.sockets[0].getsockname()[1]
    async with server:
        result = await checks.get_certificate_expiry("127.0.0.1", port, 5)
    assert result == expires
