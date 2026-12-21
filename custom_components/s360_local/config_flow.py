from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import S360ApiClient, S360ApiError, S360AuthenticationError
from .const import DEFAULT_NAME, DOMAIN


def normalize_url(value: str) -> str:
    value = value.strip().rstrip("/")
    for suffix in ("/pwa/api", "/pwa"):
        if value.endswith(suffix):
            value = value[:-len(suffix)]
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError("Invalid server URL")
    return value


class S360ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._reauth_entry = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors = {}
        if user_input is not None:
            try:
                url = normalize_url(user_input[CONF_URL])
                session = async_get_clientsession(self.hass, user_input[CONF_VERIFY_SSL])
                api = S360ApiClient(session, url, user_input[CONF_ACCESS_TOKEN])
                snapshot = await api.async_status()
            except ValueError:
                errors["base"] = "invalid_url"
            except S360AuthenticationError:
                errors["base"] = "invalid_auth"
            except S360ApiError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                model = snapshot.get("robot", {}).get("model", DEFAULT_NAME)
                data = dict(user_input)
                data[CONF_URL] = url
                return self.async_create_entry(title=model, data=data)
        schema = vol.Schema({
            vol.Required(CONF_URL): str,
            vol.Required(CONF_ACCESS_TOKEN): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Required(CONF_VERIFY_SSL, default=True): bool,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(self, entry_data: dict[str, Any]):
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None):
        errors = {}
        if user_input is not None and self._reauth_entry is not None:
            data = {**self._reauth_entry.data, CONF_ACCESS_TOKEN: user_input[CONF_ACCESS_TOKEN]}
            session = async_get_clientsession(self.hass, data[CONF_VERIFY_SSL])
            api = S360ApiClient(session, data[CONF_URL], data[CONF_ACCESS_TOKEN])
            try:
                await api.async_status()
            except S360AuthenticationError:
                errors["base"] = "invalid_auth"
            except S360ApiError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(self._reauth_entry, data=data)
        schema = vol.Schema({
            vol.Required(CONF_ACCESS_TOKEN): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            )
        })
        return self.async_show_form(step_id="reauth_confirm", data_schema=schema, errors=errors)
