"""Config flow for MakerWorld Stats integration."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
from typing import Any
import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
    DOMAIN,
    API_BASE_URL,
    CONF_TOKEN,
    CONF_HANDLE,
    CONF_MONITOR_ALL_MODELS,
    CONF_WATCHED_MODELS,
    CONF_CUSTOM_MODEL_IDS,
    CONF_SCAN_INTERVAL,
    DEFAULT_MONITOR_ALL_MODELS,
    DEFAULT_SCAN_INTERVAL,
)
from .coordinator import async_fetch_uploaded_models

_LOGGER = logging.getLogger(__name__)


async def validate_token(token: str) -> tuple[bool, dict[str, Any] | str]:
    """Test if the token is valid by querying the MakerWorld API."""
    headers = {
        "Authorization": f"Bearer {token.strip()}",
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
    }
    try:
        async with asyncio.timeout(10):
            async with aiohttp.ClientSession() as session:
                async with session.get(API_BASE_URL, headers=headers) as response:
                    if response.status in (401, 403):
                        return False, "invalid_auth"
                    if response.status != 200:
                        return False, f"cannot_connect (HTTP {response.status})"
                    result = await response.json(content_type=None)
                    data = result.get("data", result) if isinstance(result, dict) else {}
                    user_info = data.get("user", {}) if isinstance(data.get("user"), dict) else {}
                    uid = str(user_info.get("uid") or data.get("uid") or "makerworld_account")
                    user_name = user_info.get("name") or data.get("name") or "MakerWorld"
                    handle = user_info.get("handle") or data.get("handle") or ""
                    return True, {"uid": uid, "user_name": user_name, "handle": handle}
    except Exception as err:
        _LOGGER.error("Failed to connect to MakerWorld: %s", err)
        return False, "cannot_connect"


class MakerWorldConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for MakerWorld Stats."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            success, result_or_error = await validate_token(token)

            if success:
                account_info = result_or_error
                uid = account_info["uid"]
                user_name = account_info["user_name"]
                handle = (
                    user_input.get(CONF_HANDLE, "").strip().lstrip("@")
                    or account_info.get("handle", "")
                )

                await self.async_set_unique_id(uid)
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title=f"MakerWorld ({user_name})",
                    data={
                        CONF_TOKEN: token,
                        CONF_HANDLE: handle,
                        CONF_MONITOR_ALL_MODELS: user_input.get(
                            CONF_MONITOR_ALL_MODELS, DEFAULT_MONITOR_ALL_MODELS
                        ),
                        CONF_CUSTOM_MODEL_IDS: user_input.get(
                            CONF_CUSTOM_MODEL_IDS, ""
                        ).strip(),
                    },
                )
            else:
                errors["base"] = str(result_or_error)

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_TOKEN): str,
                    vol.Optional(CONF_HANDLE, default=""): str,
                    vol.Optional(
                        CONF_MONITOR_ALL_MODELS, default=DEFAULT_MONITOR_ALL_MODELS
                    ): bool,
                    vol.Optional(CONF_CUSTOM_MODEL_IDS, default=""): str,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> FlowResult:
        """Handle reauthentication when the MakerWorld token expires."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm and save the refreshed token during reauth."""
        return await self._async_update_token_step(
            step_id="reauth_confirm",
            reason="reauth_successful",
            user_input=user_input,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Allow the user to update their Bearer token anytime via Reconfigure."""
        return await self._async_update_token_step(
            step_id="reconfigure",
            reason="reconfigure_successful",
            user_input=user_input,
        )

    async def _async_update_token_step(
        self,
        step_id: str,
        reason: str,
        user_input: dict[str, Any] | None,
    ) -> FlowResult:
        """Shared handler for reauth and reconfigure token updates."""
        errors: dict[str, str] = {}
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            return self.async_abort(reason="unknown")

        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            success, result_or_error = await validate_token(token)
            if success:
                self.hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_TOKEN: token},
                )
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason=reason)
            errors["base"] = str(result_or_error)

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({vol.Required(CONF_TOKEN): str}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Get options flow handler."""
        return MakerWorldOptionsFlowHandler()


class MakerWorldOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle options flow for MakerWorld Stats."""

    def __init__(self) -> None:
        """Initialize temporary state for multi-step options."""
        self._pending_options: dict[str, Any] = {}
        self._discovered_models: list[dict[str, Any]] = []

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage the general options and handle."""
        if user_input is not None:
            handle = user_input.get(CONF_HANDLE, "").strip().lstrip("@")
            monitor_all = bool(user_input.get(CONF_MONITOR_ALL_MODELS, False))
            self._pending_options = {
                CONF_HANDLE: handle,
                CONF_MONITOR_ALL_MODELS: monitor_all,
                CONF_CUSTOM_MODEL_IDS: user_input.get(CONF_CUSTOM_MODEL_IDS, "").strip(),
                CONF_SCAN_INTERVAL: user_input[CONF_SCAN_INTERVAL],
            }

            if not monitor_all and handle:
                token = self.config_entry.data.get(CONF_TOKEN, "")
                self._discovered_models, _ = await async_fetch_uploaded_models(handle, token)
                if self._discovered_models:
                    return await self.async_step_select_models()

            self._pending_options[CONF_WATCHED_MODELS] = self.config_entry.options.get(
                CONF_WATCHED_MODELS, []
            )
            return self.async_create_entry(title="", data=self._pending_options)

        current_handle = self.config_entry.options.get(
            CONF_HANDLE,
            self.config_entry.data.get(CONF_HANDLE, ""),
        )
        current_monitor_all = bool(
            self.config_entry.options.get(
                CONF_MONITOR_ALL_MODELS,
                self.config_entry.data.get(
                    CONF_MONITOR_ALL_MODELS, DEFAULT_MONITOR_ALL_MODELS
                ),
            )
        )
        current_custom = self.config_entry.options.get(
            CONF_CUSTOM_MODEL_IDS,
            self.config_entry.data.get(CONF_CUSTOM_MODEL_IDS, ""),
        )
        current_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_HANDLE, default=current_handle): str,
                    vol.Required(
                        CONF_MONITOR_ALL_MODELS, default=current_monitor_all
                    ): bool,
                    vol.Optional(CONF_CUSTOM_MODEL_IDS, default=current_custom): str,
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=current_interval
                    ): vol.All(vol.Coerce(int), vol.Range(min=5, max=1440)),
                }
            ),
        )

    async def async_step_select_models(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Let the user choose which uploaded models to monitor."""
        if user_input is not None:
            self._pending_options[CONF_WATCHED_MODELS] = user_input.get(
                CONF_WATCHED_MODELS, []
            )
            return self.async_create_entry(title="", data=self._pending_options)

        options = [
            selector.SelectOptionDict(
                value=m["designId"],
                label=f"{m['title']} ({m['download']} DL) [{m['designId']}]",
            )
            for m in self._discovered_models
        ]
        valid_ids = {m["designId"] for m in self._discovered_models}
        current_watched = [
            mid
            for mid in self.config_entry.options.get(CONF_WATCHED_MODELS, [])
            if mid in valid_ids
        ]

        return self.async_show_form(
            step_id="select_models",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_WATCHED_MODELS, default=current_watched
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            multiple=True,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )
