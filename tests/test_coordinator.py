"""Tests for coordinator retry, error and timeout handling."""
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.makerworld import coordinator as coordinator_module
from custom_components.makerworld.const import (
    API_BASE_URL,
    CONF_HANDLE,
    CONF_MONITOR_ALL_MODELS,
    CONF_TOKEN,
    CONF_WATCHED_MODELS,
    DESIGN_API_URL,
    DOMAIN,
    MAX_CONCURRENT_MODEL_FETCHES,
    MODEL_OVERVIEW_URL,
    PUBLISHED_DESIGNS_URL,
    RETRY_AFTER_DEFAULT_SECONDS,
    UPLOAD_PAGE_URL,
)
from custom_components.makerworld.coordinator import MakerWorldDataUpdateCoordinator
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
        "printCount": 2,
    }
}


def make_coordinator() -> MakerWorldDataUpdateCoordinator:
    """Build a coordinator instance with only what the fetch helpers need."""
    coordinator = object.__new__(MakerWorldDataUpdateCoordinator)
    coordinator._fetch_semaphore = asyncio.Semaphore(MAX_CONCURRENT_MODEL_FETCHES)
    coordinator._point_history = []
    return coordinator


def make_entry(hass, watched: list[str], monitor_all: bool = False) -> MockConfigEntry:
    """Create and register a config entry watching the given models."""
    options = {CONF_WATCHED_MODELS: watched}
    if monitor_all:
        options[CONF_MONITOR_ALL_MODELS] = True
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_TOKEN: "token", CONF_HANDLE: "maker" if monitor_all else ""},
        options=options,
        unique_id="u1",
    )
    entry.add_to_hass(hass)
    return entry


PUBLISHED_URL = PUBLISHED_DESIGNS_URL.format(uid="u1", offset=0, limit=50)
UPLOAD_URL = UPLOAD_PAGE_URL.format(handle="maker")
EMPTY_UPLOAD_HTML = '<script id="__NEXT_DATA__" type="application/json">{}</script>'


def overview_html(design_ids: list[str]) -> str:
    """Build a data-overview page carrying the given design IDs."""
    stat_list = [
        {
            "designId": design_id,
            "title": f"Model {design_id}",
            "cover": "c.png",
            "download": 10,
            "like": 1,
            "print": 1,
            "boost": 0,
            "point": 0,
            "collect": 0,
            "view": 5,
        }
        for design_id in design_ids
    ]
    payload = {"props": {"pageProps": {"statisticalList": stat_list}}}
    return (
        '<script id="__NEXT_DATA__" type="application/json">'
        f"{json.dumps(payload)}</script>"
    )


class FakeResponse:
    def __init__(self, status, payload=None, headers=None):
        self.status = status
        self._payload = payload or {}
        self.headers = headers or {}

    async def json(self, content_type=None):
        return self._payload


class FakeRequest:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, url, headers=None):
        response = self.responses[self.calls]
        self.calls += 1
        return FakeRequest(response)


# --- Retry-After parsing ---


def test_retry_after_seconds_value():
    coordinator = make_coordinator()
    assert coordinator._retry_after_seconds("7") == 7.0
    assert coordinator._retry_after_seconds("0") == 0.0


def test_retry_after_seconds_defaults():
    coordinator = make_coordinator()
    assert coordinator._retry_after_seconds(None) == RETRY_AFTER_DEFAULT_SECONDS
    assert coordinator._retry_after_seconds("not-a-date") == RETRY_AFTER_DEFAULT_SECONDS


def test_retry_after_seconds_http_date():
    coordinator = make_coordinator()
    future = format_datetime(
        datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True
    )
    assert 8.0 <= coordinator._retry_after_seconds(future) <= 10.0

    past = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=10), usegmt=True)
    assert coordinator._retry_after_seconds(past) == 0.0


# --- Per-model fetch ---


async def test_fetch_design_json_retries_429():
    coordinator = make_coordinator()
    session = FakeSession(
        [
            FakeResponse(429, headers={"Retry-After": "0"}),
            FakeResponse(200, {"ok": True}),
        ]
    )
    raw = await coordinator._async_fetch_design_json(session, "url", {}, "1")
    assert raw == {"ok": True}
    assert session.calls == 2


async def test_fetch_design_json_gives_up_after_two_429s():
    coordinator = make_coordinator()
    session = FakeSession(
        [
            FakeResponse(429, headers={"Retry-After": "0"}),
            FakeResponse(429, headers={"Retry-After": "0"}),
        ]
    )
    assert await coordinator._async_fetch_design_json(session, "url", {}, "1") is None
    assert session.calls == 2


async def test_fetch_design_json_does_not_retry_other_errors():
    coordinator = make_coordinator()
    session = FakeSession([FakeResponse(500)])
    assert await coordinator._async_fetch_design_json(session, "url", {}, "1") is None
    assert session.calls == 1


async def test_fetch_design_json_long_retry_after_gives_up():
    coordinator = make_coordinator()
    session = FakeSession([FakeResponse(429, headers={"Retry-After": "120"})])
    assert await coordinator._async_fetch_design_json(session, "url", {}, "1") is None
    assert session.calls == 1


async def test_fetch_design_json_missing_retry_after_uses_default(monkeypatch):
    coordinator = make_coordinator()
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(coordinator_module.asyncio, "sleep", fake_sleep)

    session = FakeSession([FakeResponse(429), FakeResponse(200, {"ok": True})])
    raw = await coordinator._async_fetch_design_json(session, "url", {}, "1")
    assert raw == {"ok": True}
    assert sleeps == [RETRY_AFTER_DEFAULT_SECONDS]


async def test_fetch_design_parses_payload():
    coordinator = make_coordinator()
    session = FakeSession(
        [
            FakeResponse(
                200,
                {
                    "data": {
                        "id": "7",
                        "title": "Benchy",
                        "cover": "c.png",
                        "downloadCount": 5,
                        "likeCount": 3,
                        "printCount": 2,
                        "boostCnt": "1.2k",
                        "point": 10,
                        "collectCount": 4,
                        "viewCount": 100,
                        "instances": [
                            {"downloadCount": 1, "printCount": 2},
                            {"downloadCount": 3, "printCount": 4},
                        ],
                    }
                },
            )
        ]
    )
    model = await coordinator._async_fetch_design(session, "7", {})
    assert model["designId"] == "7"
    assert model["download"] == 5
    assert model["profile_downloads"] == 4
    assert model["profile_prints"] == 6
    assert model["boost"] == 1200


# --- Poll updates ---


async def test_update_401_raises_auth_failed(hass, routes):
    routes[API_BASE_URL] = MockResponse(401)
    coordinator = MakerWorldDataUpdateCoordinator(hass, make_entry(hass, []))

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_update_403_raises_auth_failed(hass, routes):
    routes[API_BASE_URL] = MockResponse(403)
    coordinator = MakerWorldDataUpdateCoordinator(hass, make_entry(hass, []))

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_update_server_error_raises_update_failed(hass, routes):
    routes[API_BASE_URL] = MockResponse(500)
    coordinator = MakerWorldDataUpdateCoordinator(hass, make_entry(hass, []))

    with pytest.raises(UpdateFailed, match="HTTP 500"):
        await coordinator._async_update_data()


async def test_update_collects_watched_models(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    coordinator = MakerWorldDataUpdateCoordinator(hass, make_entry(hass, ["1"]))

    data = await coordinator._async_update_data()

    assert data["points"] == 1000
    assert data["models"]["1"]["download"] == 42
    assert data["models"]["1"]["rank"] == 1
    assert data["gift_cards_available"] == 1


async def test_update_partial_failure_reuses_previous_data(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(500)
    coordinator = MakerWorldDataUpdateCoordinator(hass, make_entry(hass, ["1"]))
    coordinator.data = {
        "models": {"1": {"designId": "1", "title": "Old", "download": 10}}
    }

    data = await coordinator._async_update_data()

    assert data["models"]["1"]["download"] == 10
    assert data["models"]["1"]["title"] == "Old"


async def test_update_bounds_concurrent_model_fetches(hass, monkeypatch):
    class TrackingSession:
        def __init__(self):
            self.active = 0
            self.peak = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, url, headers=None):
            return TrackingRequest(self)

    class TrackingRequest:
        def __init__(self, session):
            self.session = session

        async def __aenter__(self):
            self.session.active += 1
            self.session.peak = max(self.session.peak, self.session.active)
            await asyncio.sleep(0.01)
            return FakeResponse(
                200,
                {
                    "data": {
                        "point": 100,
                        "user": {"uid": "u1"},
                        "downloadCount": 7,
                    }
                },
            )

        async def __aexit__(self, *exc):
            self.session.active -= 1
            return False

    session = TrackingSession()
    monkeypatch.setattr(
        coordinator_module.aiohttp, "ClientSession", lambda: session
    )

    watched = [str(i) for i in range(1, 11)]
    coordinator = MakerWorldDataUpdateCoordinator(hass, make_entry(hass, watched))
    data = await coordinator._async_update_data()

    assert len(data["models"]) == len(watched)
    assert session.peak == MAX_CONCURRENT_MODEL_FETCHES


class FakeTimeout:
    def __init__(self, delay):
        self.delay = delay
        self.reschedules = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def reschedule(self, when):
        self.reschedules.append(when)


@pytest.mark.parametrize(("count", "expected_seconds"), [(3, 65), (12, 185)])
async def test_update_reschedules_timeout_for_model_count(
    hass, routes, monkeypatch, count, expected_seconds
):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [str(i) for i in range(1, count + 1)])
    )

    async def fake_fetch(session, design_id, headers):
        return {"designId": design_id, "title": design_id, "download": 1}

    fake_timeout = FakeTimeout(60)
    monkeypatch.setattr(coordinator, "_async_fetch_design", fake_fetch)
    monkeypatch.setattr(
        coordinator_module.asyncio, "timeout", lambda delay: fake_timeout
    )

    data = await coordinator._async_update_data()

    assert len(data["models"]) == count
    assert len(fake_timeout.reschedules) == 1
    remaining = fake_timeout.reschedules[0] - asyncio.get_running_loop().time()
    assert abs(remaining - expected_seconds) < 1.5


# --- Discovery degradation (Cloudflare blocking HTML pages) ---


async def test_upload_page_403_keeps_models_without_warning(hass, routes, caplog):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(200, text=overview_html(["1"]))
    routes[UPLOAD_URL] = MockResponse(403)
    routes[PUBLISHED_URL] = MockResponse(200, {"hits": [], "total": 0})
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    caplog.set_level(logging.WARNING, logger="custom_components.makerworld.coordinator")
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [], monitor_all=True)
    )

    data = await coordinator._async_update_data()

    assert data["models"]["1"]["download"] == 42
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


async def test_discovery_falls_back_to_published_api(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(403)
    routes[UPLOAD_URL] = MockResponse(403)
    routes[PUBLISHED_URL] = MockResponse(
        200, {"hits": [{"id": "1", "boostCnt": 0}], "total": 1}
    )
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [], monitor_all=True)
    )

    data = await coordinator._async_update_data()

    assert set(data["models"]) == {"1"}
    assert data["models"]["1"]["download"] == 42


async def test_discovery_failure_keeps_previous_models_and_warns_once(
    hass, routes, caplog
):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(403)
    routes[UPLOAD_URL] = MockResponse(403)
    routes[PUBLISHED_URL] = MockResponse(200, {"hits": [], "total": 0})
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    caplog.set_level(logging.WARNING, logger="custom_components.makerworld.coordinator")
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [], monitor_all=True)
    )
    coordinator.data = {
        "models": {"1": {"designId": "1", "title": "Old", "download": 10}}
    }

    first = await coordinator._async_update_data()
    second = await coordinator._async_update_data()

    assert first["models"]["1"]["download"] == 42
    assert second["models"]["1"]["download"] == 42
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1


async def test_discovery_warning_resets_after_success(hass, routes, caplog):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(403)
    routes[UPLOAD_URL] = MockResponse(403)
    routes[PUBLISHED_URL] = MockResponse(200, {"hits": [], "total": 0})
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    caplog.set_level(logging.WARNING, logger="custom_components.makerworld.coordinator")
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [], monitor_all=True)
    )

    await coordinator._async_update_data()
    routes[MODEL_OVERVIEW_URL] = MockResponse(200, text=overview_html(["1"]))
    await coordinator._async_update_data()
    routes[MODEL_OVERVIEW_URL] = MockResponse(403)
    await coordinator._async_update_data()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2


async def test_clean_empty_discovery_clears_previous_models(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(200, text=overview_html([]))
    routes[UPLOAD_URL] = MockResponse(200, text=EMPTY_UPLOAD_HTML)
    routes[PUBLISHED_URL] = MockResponse(200, {"hits": [], "total": 0})
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [], monitor_all=True)
    )
    coordinator.data = {
        "models": {"1": {"designId": "1", "title": "Old", "download": 10}}
    }

    data = await coordinator._async_update_data()

    assert data["models"] == {}
    assert coordinator.last_discovery_complete is True


async def test_watched_mode_ignores_published_discovery_ids(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[PUBLISHED_URL] = MockResponse(
        200, {"hits": [{"id": "2", "boostCnt": 0}], "total": 1}
    )
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    routes[DESIGN_API_URL.format(design_id="2")] = MockResponse(
        200, {"data": {"id": "2", "title": "Two", "downloadCount": 5}}
    )
    coordinator = MakerWorldDataUpdateCoordinator(hass, make_entry(hass, ["1"]))

    data = await coordinator._async_update_data()

    assert set(data["models"]) == {"1"}


async def test_partial_published_discovery_retains_previous_models(hass, routes):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(403)
    routes[UPLOAD_URL] = MockResponse(403)
    routes[PUBLISHED_URL] = MockResponse(
        200, {"hits": [{"id": "1", "boostCnt": 0}], "total": 1}
    )
    routes[DESIGN_API_URL.format(design_id="1")] = MockResponse(200, DESIGN_PAYLOAD)
    routes[DESIGN_API_URL.format(design_id="2")] = MockResponse(
        200, {"data": {"id": "2", "title": "Two", "downloadCount": 5}}
    )
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [], monitor_all=True)
    )
    coordinator.data = {
        "models": {"2": {"designId": "2", "title": "Old", "download": 3}}
    }

    data = await coordinator._async_update_data()

    assert set(data["models"]) == {"1", "2"}
    assert data["models"]["2"]["download"] == 5


async def test_timeout_budget_counts_retained_models(hass, routes, monkeypatch):
    routes[API_BASE_URL] = MockResponse(200, PROFILE_PAYLOAD)
    routes[MODEL_OVERVIEW_URL] = MockResponse(403)
    routes[UPLOAD_URL] = MockResponse(403)
    routes[PUBLISHED_URL] = MockResponse(200, {"hits": [], "total": 0})
    coordinator = MakerWorldDataUpdateCoordinator(
        hass, make_entry(hass, [], monitor_all=True)
    )
    coordinator.data = {
        "models": {
            str(i): {"designId": str(i), "title": str(i), "download": 1}
            for i in range(1, 13)
        }
    }

    async def fake_fetch(session, design_id, headers):
        return {"designId": design_id, "title": design_id, "download": 1}

    fake_timeout = FakeTimeout(60)
    monkeypatch.setattr(coordinator, "_async_fetch_design", fake_fetch)
    monkeypatch.setattr(
        coordinator_module.asyncio, "timeout", lambda delay: fake_timeout
    )

    data = await coordinator._async_update_data()

    assert len(data["models"]) == 12
    assert len(fake_timeout.reschedules) == 1
    remaining = fake_timeout.reschedules[0] - asyncio.get_running_loop().time()
    assert abs(remaining - 185) < 1.5

