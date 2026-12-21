from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE
from homeassistant.helpers.entity import EntityCategory

from . import S360ConfigEntry
from .const import CONSUMABLE_LIFETIMES
from .entity import S360Entity


async def async_setup_entry(hass, entry: S360ConfigEntry, async_add_entities) -> None:
    async_add_entities([
        S360ConsumableSensor(entry.runtime_data, part, name, lifetime, icon)
        for part, (name, lifetime, icon) in CONSUMABLE_LIFETIMES.items()
    ])


class S360ConsumableSensor(S360Entity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, part: str) -> None:
        super().__init__(coordinator, f"{part}_remaining")
        self._part = part
        name, self._lifetime, self._attr_icon = CONSUMABLE_LIFETIMES[part]
        self._attr_name = f"{name} remaining"
        self._attr_unique_id = f"{self._serial}_{part}_remaining"

    @property
    def remaining_hours(self) -> float | None:
        seconds = self.snapshot.get("consumables", {}).get(self._part)
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
            return None
        return max(0.0, self._lifetime - seconds / 3600)

    @property
    def native_value(self) -> int | None:
        remaining = self.remaining_hours
        if remaining is None:
            return None
        return max(0, min(100, round(remaining / self._lifetime * 100)))

    @property
    def extra_state_attributes(self) -> dict[str, float]:
        remaining = self.remaining_hours
        return {"remaining_hours": round(remaining, 1)} if remaining is not None else {}
