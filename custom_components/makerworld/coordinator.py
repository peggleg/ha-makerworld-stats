"""DataUpdateCoordinator for MakerWorld Stats."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import aiohttp

from custom_components.makerworld.const import MAX_CONCURRENT_MODEL_FETCHES
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    API_BASE_URL,
    DESIGN_API_URL,
    UPLOAD_PAGE_URL,
    MODEL_OVERVIEW_URL,
    PUBLISHED_DESIGNS_URL,
    CONF_TOKEN,
    CONF_HANDLE,
    CONF_MONITOR_ALL_MODELS,
    CONF_WATCHED_MODELS,
    CONF_CUSTOM_MODEL_IDS,
    CONF_GIFT_CARD_TARGET,
    CONF_GIFT_CARD_VALUE,
    CONF_CURRENCY,
    CONF_SCAN_INTERVAL,
    DEFAULT_MONITOR_ALL_MODELS,
    DEFAULT_GIFT_CARD_TARGET,
    DEFAULT_GIFT_CARD_VALUE,
    DEFAULT_CURRENCY,
    DEFAULT_SCAN_INTERVAL,
    RETRY_AFTER_DEFAULT_SECONDS,
    RETRY_AFTER_MAX_SECONDS,
)

_LOGGER = logging.getLogger(__name__)
NEXT_DATA_RE = re.compile(
    r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL,
)

MODEL_URL_RE = re.compile(r"/models/(\d+)")
PLAIN_ID_RE = re.compile(r"^\d+$")

_SUFFIX_MULTIPLIERS = {"k": 1_000, "m": 1_000_000}


def _to_int(value: Any) -> int:
    """Convert MakerWorld numeric values (int, numeric string, "1.2k") to int."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip().lower().replace(",", "")
        if not text:
            return 0
        multiplier = 1
        if text[-1] in _SUFFIX_MULTIPLIERS:
            multiplier = _SUFFIX_MULTIPLIERS[text[-1]]
            text = text[:-1]
        try:
            return int(float(text) * multiplier)
        except ValueError:
            return 0
    return 0


def parse_model_ids(raw: str) -> list[str]:
    """Extract MakerWorld model IDs from comma/newline-separated IDs or URLs."""
    if not raw:
        return []
    seen: set[str] = set()
    ids: list[str] = []
    for token in re.split(r"[\s,;]+", raw.strip()):
        if not token:
            continue
        url_match = MODEL_URL_RE.search(token)
        if url_match:
            model_id = url_match.group(1)
        elif PLAIN_ID_RE.match(token):
            model_id = token
        else:
            continue
        if model_id not in seen:
            seen.add(model_id)
            ids.append(model_id)
    return ids


def _extract_designs_from_next_data(obj: Any, found: dict[str, dict[str, Any]]) -> None:
    """Recursively collect design dicts containing id/designId and title."""
    if isinstance(obj, list):
        for item in obj:
            _extract_designs_from_next_data(item, found)
    elif isinstance(obj, dict):
        design_id = obj.get("designId") or obj.get("id")
        title = obj.get("title")
        if (
            design_id
            and isinstance(design_id, (int, str))
            and str(design_id).isdigit()
            and isinstance(title, str)
            and title.strip()
        ):
            # Avoid picking up print profile objects that lack cover/stats when a design exists
            if any(k in obj for k in ("cover", "coverUrl", "downloadCount", "download")):
                key = str(design_id)
                if key not in found:
                    found[key] = obj
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _extract_designs_from_next_data(val, found)


async def async_fetch_uploaded_models(
    handle: str, token: str = ""
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch uploaded models; the bool is False when full data-overview failed to load."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if token:
        headers["Cookie"] = token if "token=" in token else f"token={token}"

    merged_by_id: dict[str, dict[str, Any]] = {}
    clean_handle = handle.strip().lstrip("@")
    overview_ok = False
    upload_ok = False

    async with asyncio.timeout(25):
        async with aiohttp.ClientSession() as session:
            # 1. Authenticated creator data-overview (returns full historical statisticalList)
            if token:
                try:
                    async with session.get(MODEL_OVERVIEW_URL, headers=headers) as resp:
                        if resp.status == 200:
                            html = await resp.text()
                            match = NEXT_DATA_RE.search(html)
                            if match:
                                next_data = json.loads(match.group(1))
                                stat_list = (
                                    next_data.get("props", {})
                                    .get("pageProps", {})
                                    .get("statisticalList", [])
                                )
                                for item in stat_list:
                                    if isinstance(item, dict) and item.get("designId"):
                                        did = str(item["designId"])
                                        merged_by_id[did] = {
                                            "designId": did,
                                            "title": item.get("title", f"Model {did}"),
                                            "cover": item.get("cover", ""),
                                            "download": int(item.get("download", 0) or 0),
                                            "like": int(item.get("like", 0) or 0),
                                            "print": int(item.get("print", 0) or 0),
                                            "boost": _to_int(item.get("boost", 0)),
                                            "point": int(item.get("point", 0) or 0),
                                            "collect": int(item.get("collect", 0) or 0),
                                            "view": int(item.get("view", 0) or 0),
                                        }
                                overview_ok = True
                        else:
                            _LOGGER.debug(
                                "MakerWorld data-overview returned HTTP %s", resp.status
                            )
                except Exception as err:
                    _LOGGER.debug("data-overview model fetch error: %s", err)

            # 2. Public @handle/upload page (always includes newest published models immediately)
            if clean_handle:
                url = UPLOAD_PAGE_URL.format(handle=clean_handle)
                try:
                    async with session.get(url, headers=headers) as resp:
                        if resp.status == 200:
                            html = await resp.text()
                            match = NEXT_DATA_RE.search(html)
                            if match:
                                next_data = json.loads(match.group(1))
                                found: dict[str, dict[str, Any]] = {}
                                _extract_designs_from_next_data(
                                    next_data.get("props", {}).get("pageProps", {}),
                                    found,
                                )
                                for design_id, item in found.items():
                                    if design_id not in merged_by_id:
                                        merged_by_id[design_id] = {
                                            "designId": design_id,
                                            "title": item.get("title", f"Model {design_id}"),
                                            "cover": item.get("cover") or item.get("coverUrl") or "",
                                            "download": _to_int(item.get("downloadCount", item.get("download", 0))),
                                            "like": _to_int(item.get("likeCount", item.get("like", 0))),
                                            "print": _to_int(item.get("printCount", item.get("print", 0))),
                                            "boost": _to_int(
                                                item.get(
                                                    "boostCnt",
                                                    item.get("boostCount", item.get("boost", 0)),
                                                )
                                            ),
                                        }
                                upload_ok = True
                        elif resp.status == 403:
                            _LOGGER.debug(
                                "MakerWorld upload page challenge for @%s (HTTP 403)",
                                clean_handle,
                            )
                        else:
                            _LOGGER.warning(
                                "Failed to fetch MakerWorld upload page for @%s (HTTP %s)",
                                clean_handle,
                                resp.status,
                            )
                except Exception as err:
                    _LOGGER.warning(
                        "Error fetching MakerWorld upload page for @%s: %s",
                        clean_handle,
                        err,
                    )

    models = list(merged_by_id.values())
    models.sort(key=lambda m: m["download"], reverse=True)
    return models, (overview_ok if token else upload_ok)


class MakerWorldDataUpdateCoordinator(DataUpdateCoordinator[dict]):
    """Class to manage fetching MakerWorld statistics from Bambu Lab API."""

    def __init__(self, hass: HomeAssistant, entry) -> None:
        """Initialize the coordinator."""
        self.entry = entry
        self.token = entry.data[CONF_TOKEN]
        self._store = Store(hass, 1, f"{DOMAIN}_{entry.entry_id}")
        self._store_loaded = False
        self._gift_card_target = int(
            entry.options.get(
                CONF_GIFT_CARD_TARGET,
                entry.data.get(CONF_GIFT_CARD_TARGET, DEFAULT_GIFT_CARD_TARGET),
            )
            or DEFAULT_GIFT_CARD_TARGET
        )
        self._gift_card_value = int(
            entry.options.get(
                CONF_GIFT_CARD_VALUE,
                entry.data.get(CONF_GIFT_CARD_VALUE, DEFAULT_GIFT_CARD_VALUE),
            )
            or DEFAULT_GIFT_CARD_VALUE
        )
        self._currency = str(
            entry.options.get(
                CONF_CURRENCY,
                entry.data.get(CONF_CURRENCY, DEFAULT_CURRENCY),
            )
            or DEFAULT_CURRENCY
        )
        self._point_history: list[list[float]] = []

        self._fetch_semaphore = asyncio.Semaphore(MAX_CONCURRENT_MODEL_FETCHES)
        self.last_discovery_complete = True

        scan_interval_min = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=scan_interval_min),
        )

    async def _async_ensure_store_loaded(self) -> None:
        """Load persisted reward settings and 7-day point history once."""
        if self._store_loaded:
            return
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            if "gift_card_target" in stored:
                self._gift_card_target = int(stored["gift_card_target"])
            if "gift_card_value" in stored:
                self._gift_card_value = int(stored["gift_card_value"])
            if "currency" in stored:
                self._currency = str(stored["currency"])
            if isinstance(stored.get("point_history"), list):
                self._point_history = stored["point_history"]
        self._store_loaded = True

    async def _async_save_store(self) -> None:
        """Persist reward settings and 7-day point history."""
        await self._store.async_save(
            {
                "gift_card_target": self._gift_card_target,
                "gift_card_value": self._gift_card_value,
                "currency": self._currency,
                "point_history": self._point_history,
            }
        )

    def _compute_reward_metrics(self, points: int) -> dict[str, Any]:
        """Calculate gift cards, cash value, progress, velocity, and days remaining."""
        target = self._gift_card_target if self._gift_card_target > 0 else DEFAULT_GIFT_CARD_TARGET
        card_val = self._gift_card_value if self._gift_card_value >= 0 else DEFAULT_GIFT_CARD_VALUE
        raw_curr = self._currency or DEFAULT_CURRENCY
        symbol = raw_curr.split(" ")[0] if " " in raw_curr else raw_curr

        cards = points // target
        points_in_tier = points % target
        points_to_next = target - points_in_tier
        progress_pct = round((points_in_tier / target) * 100, 1)
        raw_amount = cards * card_val

        velocity = 0.0
        if len(self._point_history) >= 2:
            first_ts = self._point_history[0][0]
            last_ts = self._point_history[-1][0]
            dt_days = (last_ts - first_ts) / 86400.0
            earned_pts = sum(
                max(0.0, curr_pts - prev_pts)
                for (_, prev_pts), (_, curr_pts) in zip(
                    self._point_history, self._point_history[1:]
                )
            )
            if dt_days > 0 and earned_pts > 0:
                velocity = round(earned_pts / dt_days, 2)

        if velocity > 0:
            days_to_next: str | float = f"{round(points_to_next / velocity, 1)} days"
        else:
            days_to_next = "Waiting for points..."

        return {
            "gift_card_target": target,
            "gift_card_value": card_val,
            "currency": raw_curr,
            "currency_symbol": symbol,
            "gift_cards_available": cards,
            "redeemable_raw_amount": raw_amount,
            "redeemable_cash_value": f"{symbol}{raw_amount}",
            "points_to_next_card": points_to_next,
            "progress_to_next_card": progress_pct,
            "points_velocity": velocity,
            "days_to_next_card": days_to_next,
        }

    async def async_set_reward_setting(self, key: str, value: Any) -> None:
        """Update a reward setting from a UI Number/Select entity and refresh sensors."""
        await self._async_ensure_store_loaded()
        if key == CONF_GIFT_CARD_TARGET:
            self._gift_card_target = max(1, int(value))
        elif key == CONF_GIFT_CARD_VALUE:
            self._gift_card_value = max(0, int(value))
        elif key == CONF_CURRENCY:
            self._currency = str(value)

        await self._async_save_store()
        if self.data:
            updated = dict(self.data)
            updated.update(self._compute_reward_metrics(int(updated.get("points", 0))))
            self.async_set_updated_data(updated)

    def _get_watched_ids(self) -> list[str]:
        """Return deduplicated list of model IDs selected by the user."""
        selected = self.entry.options.get(CONF_WATCHED_MODELS, [])
        custom_raw = self.entry.options.get(
            CONF_CUSTOM_MODEL_IDS,
            self.entry.data.get(CONF_CUSTOM_MODEL_IDS, ""),
        )
        custom_ids = parse_model_ids(custom_raw)

        seen: set[str] = set()
        merged: list[str] = []
        for mid in list(selected) + custom_ids:
            mid_str = str(mid).strip()
            if mid_str and mid_str not in seen:
                seen.add(mid_str)
                merged.append(mid_str)
        return merged

    @staticmethod
    def _retry_after_seconds(value: str | None) -> float:
        """Parse Retry-After as delay-seconds or an HTTP-date; default 2s."""
        if value is not None:
            try:
                return float(max(0, int(value)))
            except (ValueError, OverflowError):
                try:
                    retry_at = parsedate_to_datetime(value)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    return max(0.0, retry_at.timestamp() - time.time())
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
        return RETRY_AFTER_DEFAULT_SECONDS

    async def _async_fetch_design_json(self, session, url, headers, design_id):
        """Fetch design JSON, retrying once on HTTP 429."""
        async with self._fetch_semaphore:
            for attempt in range(2):
                async with asyncio.timeout(15):
                    async with session.get(url, headers=headers) as resp:
                        if resp.status == 200:
                            return await resp.json(content_type=None)
                        if resp.status != 429:
                            _LOGGER.warning(
                                "Failed to fetch model %s (HTTP %s)", design_id, resp.status
                            )
                            return None
                        if attempt == 1:
                            _LOGGER.warning(
                                "Rate limited fetching model %s after retry", design_id
                            )
                            return None
                        delay = self._retry_after_seconds(resp.headers.get("Retry-After"))
                if delay > RETRY_AFTER_MAX_SECONDS:
                    _LOGGER.warning(
                        "Rate limited fetching model %s; Retry-After exceeds %.0fs",
                        design_id,
                        RETRY_AFTER_MAX_SECONDS,
                    )
                    return None
                _LOGGER.debug(
                    "Rate limited fetching model %s; retrying in %.0fs",
                    design_id,
                    delay,
                )
                await asyncio.sleep(delay)
        return None

    async def _async_fetch_design(self, session, design_id, headers):
        url = DESIGN_API_URL.format(design_id=design_id)
        try:
            raw = await self._async_fetch_design_json(session, url, headers, design_id)
        except Exception as err:
            _LOGGER.warning("Error fetching model %s: %s", design_id, err)
            return None
        if raw is None:
            return None

        d = raw.get("data", raw) if isinstance(raw, dict) else {}
        if not isinstance(d, dict) or not d:
            return None

        ext = d.get("designExtension", {}) if isinstance(d.get("designExtension"), dict) else {}
        instances = d.get("instances", []) if isinstance(d.get("instances"), list) else []
        profile_downloads = sum(
            int(inst.get("downloadCount", 0) or 0)
            for inst in instances
            if isinstance(inst, dict)
        )
        profile_prints = sum(
            int(inst.get("printCount", 0) or 0)
            for inst in instances
            if isinstance(inst, dict)
        )
        return {
            "designId": str(d.get("id") or design_id),
            "title": d.get("title") or f"Model {design_id}",
            "cover": d.get("cover") or d.get("coverUrl") or ext.get("cover") or "",
            "download": int(d.get("downloadCount", d.get("download", 0)) or 0),
            "profile_downloads": profile_downloads,
            "like": int(d.get("likeCount", d.get("like", 0)) or 0),
            "print": int(d.get("printCount", d.get("print", 0)) or 0),
            "profile_prints": profile_prints,
            "boost": _to_int(
                d.get("boostCnt", d.get("boostCount", d.get("boost", 0)))
            ),
            "point": _to_int(d.get("point", 0)),
            "collect": _to_int(d.get("collectCount", d.get("collect", 0))),
            "view": _to_int(d.get("viewCount", d.get("view", 0))),
        }
    async def _async_fetch_published_boosts(
        self, session: aiohttp.ClientSession, uid: str, headers: dict[str, str]
    ) -> dict[str, int]:
        """Map design ID -> boost count from the published-designs listing.

        The design-detail endpoint exposes no boost field; ``boostCnt`` is only
        returned on the published-designs list route.
        """
        boosts: dict[str, int] = {}
        if not uid:
            return boosts

        offset = 0
        limit = 50
        max_pages = 40
        for _ in range(max_pages):
            url = PUBLISHED_DESIGNS_URL.format(uid=uid, offset=offset, limit=limit)
            try:
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        _LOGGER.debug(
                            "Failed to fetch published designs for %s (HTTP %s)",
                            uid,
                            resp.status,
                        )
                        break
                    payload = await resp.json(content_type=None)
            except Exception as err:
                _LOGGER.debug(
                    "Error fetching published designs for %s: %s", uid, err
                )
                break

            hits = payload.get("hits") if isinstance(payload, dict) else None
            if not isinstance(hits, list) or not hits:
                break

            for hit in hits:
                if not isinstance(hit, dict):
                    continue
                design_id = hit.get("id")
                if design_id is None:
                    continue
                boosts[str(design_id)] = _to_int(
                    hit.get("boostCnt", hit.get("boostCount", hit.get("boostGained", 0)))
                )

            total = _to_int(payload.get("total", 0))
            offset += len(hits)
            if len(hits) < limit or (total and offset >= total):
                break

        return boosts

    async def _async_update_data(self) -> dict:
        """Fetch profile data and watched model stats."""
        await self._async_ensure_store_loaded()

        headers = {
            "Authorization": f"Bearer {self.token}",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        }

        monitor_all = bool(
            self.entry.options.get(
                CONF_MONITOR_ALL_MODELS,
                self.entry.data.get(CONF_MONITOR_ALL_MODELS, DEFAULT_MONITOR_ALL_MODELS),
            )
        )
        watched_ids = self._get_watched_ids()

        try:
            async with asyncio.timeout(60) as update_timeout:
                async with aiohttp.ClientSession() as session:
                    async with session.get(API_BASE_URL, headers=headers) as response:
                        if response.status in (401, 403):
                            raise ConfigEntryAuthFailed(
                                "Authentication failed: invalid or expired MakerWorld token"
                            )
                        if response.status != 200:
                            raise UpdateFailed(
                                f"MakerWorld API returned HTTP {response.status}"
                            )

                        raw_json = await response.json(content_type=None)

                    profile_data = (
                        raw_json.get("data", raw_json) if isinstance(raw_json, dict) else {}
                    )
                    user_profile = (
                        profile_data.get("user")
                        if isinstance(profile_data.get("user"), dict)
                        else {}
                    )
                    resolved_uid = str(
                        user_profile.get("uid") or profile_data.get("uid") or ""
                    )
                    boosts_by_id = await self._async_fetch_published_boosts(
                        session, resolved_uid, headers
                    )

                    previous_models: dict[str, dict[str, Any]] = (self.data or {}).get(
                        "models", {}
                    )
                    target_ids: list[str] = []
                    seen_ids: set[str] = set()
                    fallback_by_id: dict[str, dict[str, Any]] = {}
                    discovery_complete = True

                    if monitor_all:
                        data_preview = profile_data
                        user_preview = user_profile
                        resolved_handle = (
                            self.entry.options.get(CONF_HANDLE)
                            or self.entry.data.get(CONF_HANDLE)
                            or user_preview.get("handle")
                            or data_preview.get("handle")
                            or ""
                        )
                        all_models, discovery_complete = (
                            await async_fetch_uploaded_models(resolved_handle, self.token)
                        )
                        for m in all_models:
                            mid = str(m["designId"])
                            fallback_by_id[mid] = m
                            if mid not in seen_ids:
                                seen_ids.add(mid)
                                target_ids.append(mid)
                        # Published-designs API is already fetched for boosts; use its IDs
                        # so discovery survives Cloudflare blocking the HTML pages.
                        for mid in boosts_by_id:
                            if mid not in seen_ids:
                                seen_ids.add(mid)
                                target_ids.append(mid)
                        if not discovery_complete:
                            for mid in previous_models:
                                if mid not in seen_ids:
                                    seen_ids.add(mid)
                                    target_ids.append(mid)

                    for mid in watched_ids:
                        if mid not in seen_ids:
                            seen_ids.add(mid)
                            target_ids.append(mid)

                    if not discovery_complete and self.last_discovery_complete:
                        _LOGGER.warning(
                            "MakerWorld model discovery is degraded (HTML pages blocked); "
                            "keeping %d known models",
                            len(target_ids),
                        )
                    self.last_discovery_complete = discovery_complete

                    # Each batch allows two 15s attempts plus a 30s rate-limit wait.
                    batches = (
                        len(target_ids) + MAX_CONCURRENT_MODEL_FETCHES - 1
                    ) // MAX_CONCURRENT_MODEL_FETCHES
                    update_timeout.reschedule(
                        asyncio.get_running_loop().time() + 60 * batches + 5
                    )

                    fetched = await asyncio.gather(
                        *(self._async_fetch_design(session, mid, headers) for mid in target_ids),
                        return_exceptions=True,
                    )
                    models_list: list[dict[str, Any]] = []
                    for mid, res in zip(target_ids, fetched):
                        if isinstance(res, dict):
                            models_list.append(res)
                        elif mid in fallback_by_id:
                            models_list.append(fallback_by_id[mid])
                        elif mid in previous_models:
                            _LOGGER.debug("Reusing previous data for failed model %s", mid)
                            models_list.append(dict(previous_models[mid]))

                    for item in models_list:
                        mid = str(item.get("designId"))
                        boost_val = boosts_by_id.get(mid)
                        if boost_val is None:
                            boost_val = _to_int(item.get("boost", 0))
                        if not boost_val and mid in fallback_by_id:
                            boost_val = _to_int(fallback_by_id[mid].get("boost", 0))
                        item["boost"] = boost_val
        except (UpdateFailed, ConfigEntryAuthFailed):
            raise
        except Exception as err:
            raise UpdateFailed(f"Error communicating with MakerWorld API: {err}") from err

        models_list.sort(key=lambda m: m["download"], reverse=True)
        models: dict[str, dict[str, Any]] = {}
        for rank, item in enumerate(models_list, start=1):
            item["rank"] = rank
            design_id = item["designId"]
            models[design_id] = item

            if design_id in previous_models:
                prev = previous_models[design_id]
                for field, event_suffix in (
                    ("download", "downloaded"),
                    ("like", "liked"),
                    ("boost", "boosted"),
                    ("print", "printed"),
                ):
                    old_val = int(prev.get(field, 0) or 0)
                    new_val = int(item.get(field, 0) or 0)
                    if new_val > old_val:
                        self.hass.bus.async_fire(
                            f"{DOMAIN}_model_{event_suffix}",
                            {
                                "design_id": design_id,
                                "title": item.get("title", f"Model {design_id}"),
                                "added": new_val - old_val,
                                "total": new_val,
                                "previous": old_val,
                                "downloads": int(item.get("download", 0) or 0),
                                "likes": int(item.get("like", 0) or 0),
                                "boosts": int(item.get("boost", 0) or 0),
                                "prints": int(item.get("print", 0) or 0),
                                "url": f"https://makerworld.com/en/models/{design_id}",
                                "entity_picture": item.get("cover", ""),
                            },
                        )

        data = raw_json.get("data", raw_json) if isinstance(raw_json, dict) else {}

        points = int(data.get("point", 0) or 0)
        boost = int(data.get("boost", 0) or 0)
        boost_gained = int(data.get("boostGained", 0) or 0)
        level = int(data.get("level", data.get("grade", 0)) or 0)

        mw_count = data.get("MWCount", {}) if isinstance(data.get("MWCount"), dict) else {}
        model_downloads = int(
            mw_count.get("myDesignDownloadCount", mw_count.get("designDownloadCount", 0)) or 0
        )
        profile_downloads = int(
            mw_count.get("myInstanceDownloadCount", mw_count.get("instanceDownloadCount", 0)) or 0
        )
        model_prints = int(
            mw_count.get("myDesignPrintCount", mw_count.get("designPrintCount", 0)) or 0
        )
        profile_prints = int(
            mw_count.get("myInstancePrintCount", mw_count.get("instancePrintCount", 0)) or 0
        )
        downloads = int(
            data.get("downloadCount")
            or mw_count.get("download")
            or (model_downloads + profile_downloads)
            or 0
        )
        prints = int(
            data.get("printCount")
            or mw_count.get("print")
            or (model_prints + profile_prints)
            or 0
        )
        likes = int(
            data.get("likeCount", mw_count.get("likeCount", mw_count.get("like", 0))) or 0
        )
        followers = int(
            data.get("fanCount", mw_count.get("fanCount", data.get("followerCount", 0))) or 0
        )
        collections = int(
            data.get("collectCount", mw_count.get("collectCount", mw_count.get("collect", 0))) or 0
        )

        # Record 7-day rolling point history for velocity calculation
        now = time.time()
        cutoff = now - (7 * 86400)
        self._point_history = [pt for pt in self._point_history if pt[0] >= cutoff]
        if not self._point_history or self._point_history[-1][1] != points or (now - self._point_history[-1][0]) >= 3600:
            self._point_history.append([now, points])
        await self._async_save_store()

        reward_metrics = self._compute_reward_metrics(points)

        user_info = data.get("user", {}) if isinstance(data.get("user"), dict) else {}
        user_name = (
            user_info.get("name")
            or data.get("handle")
            or data.get("name")
            or "MakerWorld Creator"
        )
        uid = str(user_info.get("uid") or data.get("uid") or "unknown")
        handle = (
            self.entry.options.get(CONF_HANDLE)
            or self.entry.data.get(CONF_HANDLE)
            or user_info.get("handle")
            or data.get("handle")
            or ""
        )

        return {
            "uid": uid,
            "user_name": user_name,
            "handle": handle,
            "points": points,
            **reward_metrics,
            "boost": boost,
            "boost_gained": boost_gained,
            "level": level,
            "downloads": downloads,
            "model_downloads": model_downloads,
            "profile_downloads": profile_downloads,
            "prints": prints,
            "model_prints": model_prints,
            "profile_prints": profile_prints,
            "likes": likes,
            "followers": followers,
            "collections": collections,
            "models": models,
            "raw": data,
        }
