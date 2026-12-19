"""Config flow for Server Monitor."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .checks import parse_headers, parse_response_header, parse_status_codes
from .const import (
    CHECK_PING,
    CHECK_PORT,
    CHECK_TYPES,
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
    METHODS,
    PATTERN_MATCH_OFFLINE,
    PATTERN_MATCH_ONLINE,
)

SECTION_REQUEST = "request"
SECTION_VALIDATION = "validation"
SECTIONS = (SECTION_REQUEST, SECTION_VALIDATION)

TEXT = TextSelector()
MULTILINE = TextSelector(TextSelectorConfig(multiline=True))
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))


def _number(minimum: int, maximum: int, unit: str | None = None) -> NumberSelector:
    config = NumberSelectorConfig(
        min=minimum, max=maximum, step=1, mode=NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return NumberSelector(config)


def _suggest(defaults: dict[str, Any], key: str) -> dict[str, Any]:
    """Suggested (clearable) value for optional text fields."""
    return {"suggested_value": defaults.get(key)}


def _common_schema(check_type: str, d: dict[str, Any]) -> dict[Any, Any]:
    """Fields shared by every check type."""
    schema: dict[Any, Any] = {
        vol.Required(
            CONF_INTERVAL, default=d.get(CONF_INTERVAL, DEFAULT_INTERVAL)
        ): _number(10, 86400, "s"),
        vol.Required(
            CONF_TIMEOUT, default=d.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)
        ): _number(1, 300, "s"),
        vol.Required(
            CONF_WARNING_THRESHOLD,
            default=d.get(CONF_WARNING_THRESHOLD, DEFAULT_WARNING_THRESHOLD),
        ): _number(1, 100),
    }
    if check_type == CHECK_PING:
        schema[
            vol.Required(
                CONF_PING_COUNT, default=d.get(CONF_PING_COUNT, DEFAULT_PING_COUNT)
            )
        ] = _number(1, 20)
    return schema


def _website_schema(d: dict[str, Any]) -> dict[Any, Any]:
    """Website-specific fields, grouped into collapsible sections."""
    request = vol.Schema(
        {
            vol.Required(
                CONF_METHOD, default=d.get(CONF_METHOD, DEFAULT_METHOD)
            ): SelectSelector(
                SelectSelectorConfig(options=METHODS, mode=SelectSelectorMode.DROPDOWN)
            ),
            vol.Optional(CONF_POST_DATA, description=_suggest(d, CONF_POST_DATA)): (
                MULTILINE
            ),
            vol.Optional(
                CONF_REQUEST_HEADERS, description=_suggest(d, CONF_REQUEST_HEADERS)
            ): MULTILINE,
            vol.Optional(CONF_USERNAME, description=_suggest(d, CONF_USERNAME)): TEXT,
            vol.Optional(CONF_PASSWORD, description=_suggest(d, CONF_PASSWORD)): (
                PASSWORD
            ),
            vol.Required(
                CONF_FOLLOW_REDIRECTS, default=d.get(CONF_FOLLOW_REDIRECTS, True)
            ): BooleanSelector(),
            vol.Required(
                CONF_VERIFY_SSL, default=d.get(CONF_VERIFY_SSL, True)
            ): BooleanSelector(),
        }
    )
    validation = vol.Schema(
        {
            vol.Required(
                CONF_STATUS_CODES,
                default=d.get(CONF_STATUS_CODES, DEFAULT_STATUS_CODES),
            ): TEXT,
            vol.Optional(CONF_PATTERN, description=_suggest(d, CONF_PATTERN)): TEXT,
            vol.Required(
                CONF_PATTERN_ONLINE,
                default=d.get(CONF_PATTERN_ONLINE, PATTERN_MATCH_ONLINE),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[PATTERN_MATCH_ONLINE, PATTERN_MATCH_OFFLINE],
                    translation_key=CONF_PATTERN_ONLINE,
                    mode=SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(
                CONF_RESPONSE_HEADER, description=_suggest(d, CONF_RESPONSE_HEADER)
            ): TEXT,
            vol.Required(
                CONF_SSL_EXPIRY_DAYS,
                default=d.get(CONF_SSL_EXPIRY_DAYS, DEFAULT_SSL_EXPIRY_DAYS),
            ): _number(0, 365, "d"),
        }
    )
    return {
        vol.Required(SECTION_REQUEST): section(request, {"collapsed": True}),
        vol.Required(SECTION_VALIDATION): section(validation, {"collapsed": True}),
    }


def _options_schema(check_type: str, d: dict[str, Any]) -> dict[Any, Any]:
    schema = _common_schema(check_type, d)
    if check_type == CHECK_WEBSITE:
        schema.update(_website_schema(d))
    return schema


def _flatten(user_input: dict[str, Any]) -> dict[str, Any]:
    """Merge section values into a flat dict and normalise numbers."""
    flat: dict[str, Any] = {}
    for key, value in user_input.items():
        if key in SECTIONS and isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    for key in (
        CONF_INTERVAL,
        CONF_TIMEOUT,
        CONF_WARNING_THRESHOLD,
        CONF_PING_COUNT,
        CONF_SSL_EXPIRY_DAYS,
        CONF_PORT,
    ):
        if key in flat:
            flat[key] = int(flat[key])
    return flat


def _validate_options(check_type: str, opts: dict[str, Any]) -> dict[str, str]:
    """Return form errors for the given (flattened) options."""
    if check_type != CHECK_WEBSITE:
        return {}
    try:
        parse_status_codes(opts.get(CONF_STATUS_CODES) or "")
    except ValueError:
        return {"base": "invalid_status_codes"}
    try:
        parse_headers(opts.get(CONF_REQUEST_HEADERS) or "")
    except ValueError:
        return {"base": "invalid_headers"}
    try:
        if pattern := opts.get(CONF_PATTERN):
            re.compile(pattern)
        if header := opts.get(CONF_RESPONSE_HEADER):
            parse_response_header(header)
    except re.error:
        return {"base": "invalid_pattern"}
    return {}


def _split(check_type: str, flat: dict[str, Any]) -> tuple[dict, dict, str | None]:
    """Split flat form input into (data, options, name)."""
    identity_keys = {
        CHECK_PING: (CONF_HOST,),
        CHECK_PORT: (CONF_HOST, CONF_PORT),
        CHECK_WEBSITE: (CONF_URL,),
    }[check_type]
    data = {CONF_CHECK_TYPE: check_type}
    data.update({k: flat[k] for k in identity_keys})
    name = (flat.get(CONF_NAME) or "").strip() or None
    options = {
        k: v
        for k, v in flat.items()
        if k not in identity_keys and k != CONF_NAME and v is not None
    }
    return data, options, name


class ServerMonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Server Monitor."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what kind of check to add."""
        return self.async_show_menu(step_id="user", menu_options=CHECK_TYPES)

    async def async_step_ping(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a ping check."""
        return await self._async_step_check(CHECK_PING, user_input)

    async def async_step_port(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a TCP port check."""
        return await self._async_step_check(CHECK_PORT, user_input)

    async def async_step_website(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a website check."""
        return await self._async_step_check(CHECK_WEBSITE, user_input)

    async def _async_step_check(
        self, check_type: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        defaults: dict[str, Any] = {}
        if user_input is not None:
            flat = _flatten(user_input)
            defaults = flat
            errors = self._validate_target(check_type, flat) or _validate_options(
                check_type, flat
            )
            if not errors:
                data, options, name = _split(check_type, flat)
                await self.async_set_unique_id(_unique_id(data))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=name or _default_title(data), data=data, options=options
                )

        schema: dict[Any, Any] = {
            vol.Optional(CONF_NAME, description=_suggest(defaults, CONF_NAME)): TEXT
        }
        if check_type == CHECK_WEBSITE:
            schema[vol.Required(CONF_URL, description=_suggest(defaults, CONF_URL))] = (
                URL
            )
        else:
            schema[
                vol.Required(CONF_HOST, description=_suggest(defaults, CONF_HOST))
            ] = TEXT
        if check_type == CHECK_PORT:
            schema[
                vol.Required(CONF_PORT, description=_suggest(defaults, CONF_PORT))
            ] = _number(1, 65535)
        schema.update(_options_schema(check_type, defaults))
        return self.async_show_form(
            step_id=check_type, data_schema=vol.Schema(schema), errors=errors
        )

    @staticmethod
    def _validate_target(check_type: str, flat: dict[str, Any]) -> dict[str, str]:
        if check_type == CHECK_WEBSITE:
            url = flat[CONF_URL] = flat[CONF_URL].strip()
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return {CONF_URL: "invalid_url"}
            return {}
        host = flat[CONF_HOST] = flat[CONF_HOST].strip()
        if not host or any(c.isspace() for c in host) or "/" in host:
            return {CONF_HOST: "invalid_host"}
        return {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> ServerMonitorOptionsFlow:
        """Return the options flow."""
        return ServerMonitorOptionsFlow()


class ServerMonitorOptionsFlow(OptionsFlowWithReload):
    """Edit the tunables of an existing check."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        check_type = self.config_entry.data[CONF_CHECK_TYPE]
        errors: dict[str, str] = {}
        defaults = dict(self.config_entry.options)
        if user_input is not None:
            flat = _flatten(user_input)
            errors = _validate_options(check_type, flat)
            if not errors:
                return self.async_create_entry(
                    data={k: v for k, v in flat.items() if v is not None}
                )
            defaults = flat
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(_options_schema(check_type, defaults)),
            errors=errors,
        )


def _unique_id(data: dict[str, Any]) -> str:
    check_type = data[CONF_CHECK_TYPE]
    if check_type == CHECK_WEBSITE:
        return f"{CHECK_WEBSITE}:{data[CONF_URL]}"
    if check_type == CHECK_PORT:
        return f"{CHECK_PORT}:{data[CONF_HOST].lower()}:{data[CONF_PORT]}"
    return f"{CHECK_PING}:{data[CONF_HOST].lower()}"


def _default_title(data: dict[str, Any]) -> str:
    check_type = data[CONF_CHECK_TYPE]
    if check_type == CHECK_WEBSITE:
        return urlsplit(data[CONF_URL]).hostname or data[CONF_URL]
    if check_type == CHECK_PORT:
        return f"{data[CONF_HOST]}:{data[CONF_PORT]}"
    return data[CONF_HOST]
