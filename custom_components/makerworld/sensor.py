"""Sensor platform for MakerWorld Stats."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MakerWorldDataUpdateCoordinator


@dataclass(frozen=True)
class MakerWorldSensorDescription(SensorEntityDescription):
    """Class describing MakerWorld sensor entities."""
    value_fn: Callable[[dict[str, Any]], Any] = lambda data: None
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any] | None] = lambda data: None


SENSOR_DESCRIPTIONS: tuple[MakerWorldSensorDescription, ...] = (
    MakerWorldSensorDescription(
        key="gift_cards_available",
        name="Available Gift Cards",
        icon="mdi:gift-outline",
        native_unit_of_measurement="cards",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("gift_cards_available"),
    ),
    MakerWorldSensorDescription(
        key="redeemable_cash_value",
        name="Redeemable Cash Value",
        icon="mdi:cash-multiple",
        value_fn=lambda data: data.get("redeemable_cash_value"),
        attrs_fn=lambda data: {
            "raw_amount": data.get("redeemable_raw_amount"),
            "currency_symbol": data.get("currency_symbol"),
            "selected_region": data.get("currency"),
        },
    ),
    MakerWorldSensorDescription(
        key="points_to_next_card",
        name="Points to Next Gift Card",
        icon="mdi:target",
        native_unit_of_measurement="pts",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("points_to_next_card"),
    ),
    MakerWorldSensorDescription(
        key="progress_to_next_card",
        name="Gift Card Progress",
        icon="mdi:percent",
        native_unit_of_measurement="%",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("progress_to_next_card"),
    ),
    MakerWorldSensorDescription(
        key="points_velocity",
        name="Points Velocity",
        icon="mdi:trending-up",
        native_unit_of_measurement="pts/d",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.get("points_velocity"),
    ),
    MakerWorldSensorDescription(
        key="days_to_next_card",
        name="Days to Next Gift Card",
        icon="mdi:calendar-clock",
        value_fn=lambda data: data.get("days_to_next_card"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up MakerWorld sensors from a config entry."""
    coordinator: MakerWorldDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[SensorEntity] = [
        MakerWorldSensor(coordinator, description, entry)
        for description in SENSOR_DESCRIPTIONS
    ]

    known_model_ids: set[str] = set()
    models = (coordinator.data or {}).get("models", {})
    for design_id in models:
        known_model_ids.add(design_id)
        entities.append(MakerWorldModelSensor(coordinator, design_id, entry))

    # Remove stale profile sensors or unselected model sensors from registry.
    # Skip when discovery returned no models or was degraded: an empty or partial
    # list also happens when Cloudflare blocks the HTML pages, and pruning then
    # would delete valid entities.
    if models and coordinator.last_discovery_complete:
        valid_unique_ids = {e.unique_id for e in entities}
        ent_reg = er.async_get(hass)
        for reg_entry in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            if reg_entry.domain == "sensor" and reg_entry.unique_id not in valid_unique_ids:
                ent_reg.async_remove(reg_entry.entity_id)

    async_add_entities(entities)

    @callback
    def _async_check_new_models() -> None:
        current_models = (coordinator.data or {}).get("models", {})
        new_entities = []
        for design_id in current_models:
            if design_id not in known_model_ids:
                known_model_ids.add(design_id)
                new_entities.append(MakerWorldModelSensor(coordinator, design_id, entry))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_async_check_new_models))


class MakerWorldSensor(CoordinatorEntity[MakerWorldDataUpdateCoordinator], SensorEntity):
    """Representation of a MakerWorld sensor."""

    entity_description: MakerWorldSensorDescription

    def __init__(
        self,
        coordinator: MakerWorldDataUpdateCoordinator,
        description: MakerWorldSensorDescription,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        uid = coordinator.data.get("uid", entry.entry_id)
        self._attr_unique_id = f"makerworld_{uid}_{description.key}"
        self._attr_name = f"MakerWorld {description.name}"

    @property
    def native_value(self) -> Any:
        """Return the state of the sensor."""
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return optional extra attributes for the sensor."""
        if not self.coordinator.data:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information about MakerWorld profile."""
        uid = self.coordinator.data.get("uid", "unknown")
        user_name = self.coordinator.data.get("user_name", "MakerWorld Profile")
        return DeviceInfo(
            identifiers={(DOMAIN, uid)},
            name=f"MakerWorld ({user_name})",
            manufacturer="Bambu Lab / MakerWorld",
            model="Creator Profile",
            configuration_url="https://makerworld.com/en/my/points",
        )


class MakerWorldModelSensor(CoordinatorEntity[MakerWorldDataUpdateCoordinator], SensorEntity):
    """Representation of an individual MakerWorld model's stats."""

    _attr_native_unit_of_measurement = "downloads"
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:cube-outline"

    def __init__(
        self,
        coordinator: MakerWorldDataUpdateCoordinator,
        design_id: str,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the model sensor."""
        super().__init__(coordinator)
        self._design_id = design_id
        uid = coordinator.data.get("uid", entry.entry_id)
        self._attr_unique_id = f"makerworld_{uid}_model_{design_id}"

    @property
    def _model_data(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("models", {}).get(self._design_id, {})

    @property
    def name(self) -> str:
        """Return the model title as the sensor name."""
        return self._model_data.get("title") or f"MakerWorld Model {self._design_id}"

    @property
    def entity_picture(self) -> str | None:
        """Return the model thumbnail image URL."""
        return self._model_data.get("cover") or None

    @property
    def available(self) -> bool:
        """Return True if the coordinator has data for this model."""
        return super().available and bool(self._model_data)

    @property
    def native_value(self) -> int | None:
        """Return total downloads for this model, or None when unavailable."""
        if not self._model_data:
            return None
        return int(self._model_data.get("download", 0) or 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return per-model stats as attributes."""
        m = self._model_data
        return {
            "rank": m.get("rank"),
            "design_id": self._design_id,
            "title": m.get("title"),
            "downloads": int(m.get("download", 0) or 0),
            "profile_downloads": int(m.get("profile_downloads", 0) or 0),
            "likes": int(m.get("like", 0) or 0),
            "prints": int(m.get("print", 0) or 0),
            "profile_prints": int(m.get("profile_prints", 0) or 0),
            "boosts": int(m.get("boost", 0) or 0),
            "points": int(m.get("point", 0) or 0),
            "collects": int(m.get("collect", 0) or 0),
            "views": int(m.get("view", 0) or 0),
            "url": f"https://makerworld.com/en/models/{self._design_id}",
        }

    @property
    def device_info(self) -> DeviceInfo:
        """Attach model sensors to the same MakerWorld Profile device."""
        uid = self.coordinator.data.get("uid", "unknown")
        user_name = self.coordinator.data.get("user_name", "MakerWorld Profile")
        return DeviceInfo(
            identifiers={(DOMAIN, uid)},
            name=f"MakerWorld ({user_name})",
            manufacturer="Bambu Lab / MakerWorld",
            model="Creator Profile",
            configuration_url="https://makerworld.com/en/my/data-overview/model",
        )
