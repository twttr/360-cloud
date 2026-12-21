from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import S360ApiClient
from .coordinator import S360Coordinator

PLATFORMS = [Platform.VACUUM, Platform.SENSOR]

type S360ConfigEntry = ConfigEntry[S360Coordinator]


async def async_setup_entry(hass: HomeAssistant, entry: S360ConfigEntry) -> bool:
    session = async_get_clientsession(hass, entry.data[CONF_VERIFY_SSL])
    api = S360ApiClient(session, entry.data[CONF_URL], entry.data[CONF_ACCESS_TOKEN])
    coordinator = S360Coordinator(hass, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.async_start_events()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: S360ConfigEntry) -> bool:
    await entry.runtime_data.async_shutdown()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
