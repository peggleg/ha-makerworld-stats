"""Tests for token validation and the user/reauth config flows."""
import asyncio

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.makerworld.config_flow import validate_token
from custom_components.makerworld.const import (
    API_BASE_URL,
    CONF_HANDLE,
    CONF_TOKEN,
    DOMAIN,
)
from helpers import MockResponse

PROFILE_PAYLOAD = {
    "data": {
        "point": 1000,
        "user": {"uid": 7, "name": "Maker", "handle": "maker"},
    }
}


async def test_validate_token_success(routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)

    ok, info = await validate_token(" token ")

    assert ok is True
    assert info == {"uid": "7", "user_name": "Maker", "handle": "maker"}


@pytest.mark.parametrize("status", [401, 403])
async def test_validate_token_invalid_auth(routes, status):
    routes[API_BASE_URL] = MockResponse(status)

    assert await validate_token("token") == (False, "invalid_auth")


async def test_validate_token_other_status(routes):
    routes[API_BASE_URL] = MockResponse(500)

    assert await validate_token("token") == (False, "cannot_connect (HTTP 500)")


async def test_validate_token_network_error(routes):
    routes[API_BASE_URL] = asyncio.TimeoutError()

    assert await validate_token("token") == (False, "cannot_connect")


async def test_user_flow_creates_entry(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "form"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_TOKEN: " token ",
            CONF_HANDLE: "@maker",
        },
    )

    assert result["type"] == "create_entry"
    assert result["data"][CONF_TOKEN] == "token"
    assert result["data"][CONF_HANDLE] == "maker"


async def test_reauth_updates_token(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_TOKEN: "old-token", CONF_HANDLE: "maker"},
        unique_id="7",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "reauth", "entry_id": entry.entry_id},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_TOKEN: " new-token "}
    )

    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == "new-token"
