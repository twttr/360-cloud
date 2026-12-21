import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import aiohttp


class S360ApiError(Exception):
    pass


class S360AuthenticationError(S360ApiError):
    pass


class S360ConnectionError(S360ApiError):
    pass


class S360ApiClient:
    def __init__(self, session: aiohttp.ClientSession, base_url: str, token: str) -> None:
        self._session = session
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}

    async def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                f"{self._base_url}/pwa/api{path}",
                headers=self._headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as response:
                if response.status == 401:
                    raise S360AuthenticationError("The server rejected the access token")
                data = await response.json(content_type=None)
                if not 200 <= response.status < 300:
                    raise S360ApiError(data.get("error") or f"Server returned HTTP {response.status}")
                if not isinstance(data, dict):
                    raise S360ApiError("Server returned an invalid response")
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            raise S360ConnectionError(f"Cannot communicate with 360 Local: {error}") from error

    async def async_status(self) -> dict[str, Any]:
        return await self._request("GET", "/status")

    async def async_command(self, action: str) -> None:
        await self._request("POST", "/command", {"action": action})

    async def async_set_fan_speed(self, mode: str) -> None:
        await self._request("POST", "/power", {"mode": mode})

    async def async_clean_rooms(self, room_ids: list[int], repeats: int) -> None:
        await self._request("POST", "/clean-rooms", {"roomIds": room_ids, "repeats": repeats})

    async def async_clean_zones(self, zones: list[list[float]], repeats: int) -> None:
        await self._request("POST", "/clean-zones", {"zones": zones, "repeats": repeats})

    async def async_events(self) -> AsyncIterator[dict[str, Any]]:
        try:
            async with self._session.get(
                f"{self._base_url}/pwa/api/events",
                headers=self._headers,
                timeout=aiohttp.ClientTimeout(total=None, connect=20, sock_connect=20, sock_read=45),
            ) as response:
                if response.status == 401:
                    raise S360AuthenticationError("The server rejected the access token")
                if response.status != 200:
                    raise S360ConnectionError(f"Event stream returned HTTP {response.status}")
                async for line in response.content:
                    if not line.startswith(b"data:"):
                        continue
                    try:
                        data = json.loads(line[5:].strip())
                    except ValueError as error:
                        raise S360ConnectionError("Event stream returned invalid JSON") from error
                    if isinstance(data, dict):
                        yield data
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:
            raise S360ConnectionError(f"Event stream disconnected: {error}") from error
