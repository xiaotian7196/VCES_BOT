"""Async HTTP client for phpVMS v7 VA operations endpoints."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlparse

import aiohttp

DEFAULT_BASE_URL = "https://sys.vmscesva.com"


class PhpVmsApiError(RuntimeError):
    """Raised when the phpVMS v7 API request fails or returns unexpected data."""


def normalize_base_url(base_url: str) -> str:
    """Validate and normalize the configured VA base URL."""
    cleaned = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"无效的 VA 系统地址: {base_url!r}，必须以 http:// 或 https:// 开头")
    return cleaned


class PhpVmsClient:
    """Shared async client for VCES phpVMS v7 APIs.

    Add new endpoint methods here as additional VA dispatch features are built.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str = "",
        timeout: int = 15,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.api_key = (api_key or "").strip()
        self.timeout = max(1, int(timeout))
        self._session: aiohttp.ClientSession | None = None

    @property
    def livemap_url(self) -> str:
        return f"{self.base_url}/livemap"

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {
                "User-Agent": "AstrBot-VCES-Ops/0.6.2",
            }
            self._session = aiohttp.ClientSession(
                headers=headers,
                connector=aiohttp.TCPConnector(limit=32),
                timeout=aiohttp.ClientTimeout(total=self.timeout),
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """Send an async GET request to a phpVMS v7 API path and decode JSON."""
        url = f"{self.base_url}/{path.lstrip('/')}"
        session = self._get_session()
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        try:
            async with session.get(url, params=params, headers=headers) as resp:
                if resp.status != 200:
                    raise PhpVmsApiError(f"VA 接口返回 HTTP {resp.status} ({path})")
                try:
                    return await resp.json(content_type=None)
                except Exception as exc:
                    raise PhpVmsApiError(f"VA 接口响应不是有效 JSON ({path})") from exc
        except PhpVmsApiError:
            raise
        except aiohttp.ClientError as exc:
            raise PhpVmsApiError(f"无法连接 VA 服务器: {exc}") from exc
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise PhpVmsApiError(f"请求 VA 服务器超时（>{self.timeout}s）") from exc

    async def get_live_flights(self) -> list[dict[str, Any]]:
        """Fetch active ACARS flights backing https://sys.vmscesva.com/livemap."""
        payload = await self.get_json("/api/acars")
        data = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(data, list):
            raise PhpVmsApiError("实时航班接口返回格式异常，缺少列表字段 data")
        return [item for item in data if isinstance(item, dict)]

    async def get_pirep_track(self, pirep_id: str) -> list[tuple[float, float]]:
        """Fetch flown GeoJSON track as (lat, lon) pairs for a live PIREP."""
        cleaned = (pirep_id or "").strip()
        if not cleaned or "/" in cleaned or ".." in cleaned:
            return []
        try:
            payload = await self.get_json(f"/api/pireps/{cleaned}/acars/geojson")
        except PhpVmsApiError:
            return []
        data = payload.get("data") if isinstance(payload, dict) else None
        line = data.get("line") if isinstance(data, dict) else None
        features = line.get("features") if isinstance(line, dict) else None
        if not isinstance(features, list):
            return []

        coords: list[tuple[float, float]] = []
        for feat in features:
            geom = feat.get("geometry") if isinstance(feat, dict) else None
            if not isinstance(geom, dict) or geom.get("type") != "LineString":
                continue
            for pt in geom.get("coordinates") or ():
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    try:
                        lon, lat = float(pt[0]), float(pt[1])
                    except (TypeError, ValueError):
                        continue
                    coords.append((lat, lon))
        return coords

    async def fetch_bytes(self, url: str, timeout: int = 4) -> bytes | None:
        """Fetch raw binary content (e.g. map tiles) without sending VA API keys."""
        session = self._get_session()
        try:
            async with session.get(
                url,
                headers={"Accept": "image/*,*/*;q=0.8"},
                timeout=aiohttp.ClientTimeout(total=max(1, int(timeout))),
            ) as resp:
                if resp.status != 200:
                    return None
                return await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError):
            return None
