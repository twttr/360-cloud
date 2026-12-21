from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN
from .coordinator import S360Coordinator


class S360Entity(CoordinatorEntity[S360Coordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: S360Coordinator, unique_key: str) -> None:
        super().__init__(coordinator)
        serial = coordinator.data.get("robot", {}).get("sn") or coordinator.data.get("serverTime")
        self._serial = str(serial)
        self._attr_unique_id = f"{self._serial}_{unique_key}"

    @property
    def snapshot(self) -> dict[str, Any]:
        return self.coordinator.data

    @property
    def robot_status(self) -> dict[str, Any]:
        return self.snapshot.get("status", {})

    @property
    def device_info(self) -> DeviceInfo:
        robot = self.snapshot.get("robot", {})
        return DeviceInfo(
            identifiers={(DOMAIN, self._serial)},
            manufacturer="360",
            model=robot.get("model") or DEFAULT_NAME,
            name=robot.get("model") or DEFAULT_NAME,
            serial_number=robot.get("sn"),
            sw_version=robot.get("version"),
        )
