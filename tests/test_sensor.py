"""Tests for sensor platform setup and stale entity pruning."""
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.makerworld.const import (
    API_BASE_URL,
    CONF_HANDLE,
    CONF_MONITOR_ALL_MODELS,
    CONF_TOKEN,
    CONF_WATCHED_MODELS,
    DESIGN_API_URL,
    DOMAIN,
    MODEL_OVERVIEW_URL,
    PUBLISHED_DESIGNS_URL,
)
from helpers import MockResponse

PROFILE_PAYLOAD = {
    "data": {"point": 1000, "user": {"uid": "u1", "name": "Maker"}},
}

DESIGN_PAYLOAD = {
    "data": {
        "id": "1",
        "title": "Benchy",
        "cover": "cover.png",
        "downloadCount": 42,
        "likeCount": 3,
    }
}


def make_entry(hass, watched: list[str]) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_TOKEN: "token", CONF_HANDLE: ""},
        options={CONF_WATCHED_MODELS: watched},
        unique_id="u1",
    )
    entry.add_to_hass(hass)
    return entry


async def test_setup_creates_profile_and_model_sensors(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    entry = make_entry(hass, ["1"])

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    gift_cards = hass.states.get("sensor.makerworld_available_gift_cards")
    assert gift_cards is not None
    assert gift_cards.state == "1"

    model_sensors = [
        state
        for state in hass.states.async_all("sensor")
        if state.attributes.get("design_id") == "1"
    ]
    assert len(model_sensors) == 1
    assert model_sensors[0].state == "42"
    assert model_sensors[0].attributes["title"] == "Benchy"
    assert model_sensors[0].attributes["likes"] == 3


async def test_empty_discovery_keeps_registry_entries(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    entry = make_entry(hass, [])

    registry = er.async_get(hass)
    stale = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "makerworld_u1_model_999",
        suggested_object_id="makerworld_model_999",
        config_entry=entry,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get(stale.entity_id) is not None


async def test_known_models_prune_unselected_sensors(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    entry = make_entry(hass, ["1"])

    registry = er.async_get(hass)
    stale = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "makerworld_u1_model_999",
        suggested_object_id="makerworld_model_999",
        config_entry=entry,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get(stale.entity_id) is None


async def test_degraded_discovery_skips_pruning(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(403)
    routes[
        PUBLISHED_DESIGNS_URL.format(uid="u1", offset=0, limit=50)
    ] = MockResponse(200, {"hits": [{"id": "1", "boostCnt": 0}], "total": 1})
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_TOKEN: "token", CONF_HANDLE: ""},
        options={CONF_WATCHED_MODELS: [], CONF_MONITOR_ALL_MODELS: True},
        unique_id="u1",
    )
    entry.add_to_hass(hass)

    registry = er.async_get(hass)
    stale = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "makerworld_u1_model_999",
        suggested_object_id="makerworld_model_999",
        config_entry=entry,
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get(stale.entity_id) is not None
