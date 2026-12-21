import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntryAuthFailed
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import S360ApiClient, S360ApiError, S360AuthenticationError
from .const import DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)


class S360Coordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, api: S360ApiClient) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=UPDATE_INTERVAL)
        self.api = api
        self._event_task: asyncio.Task[None] | None = None

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            return await self.api.async_status()
        except S360AuthenticationError as error:
            raise ConfigEntryAuthFailed(str(error)) from error
        except S360ApiError as error:
            raise UpdateFailed(str(error)) from error

    def async_start_events(self) -> None:
        if self._event_task is None or self._event_task.done():
            self._event_task = self.hass.async_create_background_task(
                self._async_event_loop(), "s360_local_events"
            )

    async def _async_event_loop(self) -> None:
        while True:
            try:
                async for snapshot in self.api.async_events():
                    self.async_set_updated_data(snapshot)
            except asyncio.CancelledError:
                raise
            except S360ApiError as error:
                _LOGGER.debug("360 Local event stream reconnecting: %s", error)
            await asyncio.sleep(5)

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        if self._event_task is not None:
            self._event_task.cancel()
            try:
                await self._event_task
            except asyncio.CancelledError:
                pass
            self._event_task = None
