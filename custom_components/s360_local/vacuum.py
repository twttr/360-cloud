from typing import Any

import voluptuous as vol

from homeassistant.components.vacuum import StateVacuumEntity, VacuumEntityFeature

try:
    from homeassistant.components.vacuum import VacuumActivity
except ImportError:
    from homeassistant.components.vacuum import (
        STATE_CLEANING,
        STATE_DOCKED,
        STATE_ERROR,
        STATE_IDLE,
        STATE_PAUSED,
        STATE_RETURNING,
    )
else:
    STATE_CLEANING = VacuumActivity.CLEANING
    STATE_DOCKED = VacuumActivity.DOCKED
    STATE_ERROR = VacuumActivity.ERROR
    STATE_IDLE = VacuumActivity.IDLE
    STATE_PAUSED = VacuumActivity.PAUSED
    STATE_RETURNING = VacuumActivity.RETURNING
from homeassistant.helpers import entity_platform
import homeassistant.helpers.config_validation as cv

from . import S360ConfigEntry
from .const import FAN_SPEEDS
from .entity import S360Entity

SUPPORTED_FEATURES = (
    VacuumEntityFeature.STATE
    | VacuumEntityFeature.STATUS
    | VacuumEntityFeature.START
    | VacuumEntityFeature.PAUSE
    | VacuumEntityFeature.RETURN_HOME
    | getattr(VacuumEntityFeature, "BATTERY", 0)
    | VacuumEntityFeature.FAN_SPEED
    | VacuumEntityFeature.LOCATE
)


async def async_setup_entry(hass, entry: S360ConfigEntry, async_add_entities) -> None:
    async_add_entities([S360Vacuum(entry.runtime_data)])
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        "clean_rooms",
        {
            vol.Required("room_ids"): [vol.Coerce(int)],
            vol.Optional("repeats", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=2)),
        },
        "async_clean_rooms",
    )
    platform.async_register_entity_service(
        "clean_zones",
        {
            vol.Required("zones"): [[vol.Coerce(float)]],
            vol.Optional("repeats", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=2)),
        },
        "async_clean_zones",
    )


class S360Vacuum(S360Entity, StateVacuumEntity):
    _attr_name = None
    _attr_supported_features = SUPPORTED_FEATURES
    _attr_fan_speed_list = FAN_SPEEDS

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "vacuum")
        self._attr_unique_id = f"{self._serial}_vacuum"

    @property
    def state(self) -> str:
        status = self.robot_status
        errors = status.get("errorState")
        if isinstance(errors, list) and any(errors):
            return STATE_ERROR
        mode = status.get("mode", status.get("workState", status.get("state")))
        if isinstance(mode, (int, float)):
            return {
                0: STATE_IDLE,
                1: STATE_CLEANING,
                2: STATE_PAUSED,
                3: STATE_RETURNING,
                4: STATE_DOCKED,
                5: STATE_DOCKED,
            }.get(mode, STATE_IDLE)
        value = str(mode or "").lower()
        if "pause" in value:
            return STATE_PAUSED
        if "charge" in value or "dock" in value:
            return STATE_DOCKED
        if any(word in value for word in ("return", "gohome", "go_home", "home")):
            return STATE_RETURNING
        if any(word in value for word in ("clean", "sweep", "work", "room", "zone", "spot", "smart", "auto")):
            return STATE_CLEANING
        return STATE_IDLE

    @property
    def status(self) -> str | None:
        mode = self.robot_status.get("mode", self.robot_status.get("workState"))
        return str(mode) if mode is not None else None

    @property
    def battery_level(self) -> int | None:
        value = self.robot_status.get("elecReal", self.robot_status.get("elec"))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(0, min(100, round(value)))
        return None

    @property
    def fan_speed(self) -> str | None:
        value = self.robot_status.get("workNoisy")
        return value if value in FAN_SPEEDS else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "cleaning_area": self.robot_status.get("cleanArea"),
            "cleaning_time": self.robot_status.get("cleanTime"),
            "total_area": self.robot_status.get("allArea"),
            "total_time": self.robot_status.get("allTime"),
            "last_updated": self.snapshot.get("updatedAt"),
        }

    async def _command(self, action: str) -> None:
        await self.coordinator.api.async_command(action)
        await self.coordinator.async_request_refresh()

    async def async_start(self, **kwargs: Any) -> None:
        await self._command("start")

    async def async_pause(self, **kwargs: Any) -> None:
        await self._command("pause")

    async def async_return_to_base(self, **kwargs: Any) -> None:
        await self._command("dock")

    async def async_locate(self, **kwargs: Any) -> None:
        await self._command("find")

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        if fan_speed not in FAN_SPEEDS:
            raise ValueError(f"Unsupported fan speed: {fan_speed}")
        await self.coordinator.api.async_set_fan_speed(fan_speed)
        await self.coordinator.async_request_refresh()

    async def async_clean_rooms(self, room_ids: list[int], repeats: int = 1) -> None:
        await self.coordinator.api.async_clean_rooms(room_ids, repeats)
        await self.coordinator.async_request_refresh()

    async def async_clean_zones(self, zones: list[list[float]], repeats: int = 1) -> None:
        await self.coordinator.api.async_clean_zones(zones, repeats)
        await self.coordinator.async_request_refresh()
