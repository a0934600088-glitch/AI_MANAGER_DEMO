"""SoloCatalog OEM Parts API adapter.

Uses the provider's documented 100-request free trial. The API key is server-side
only; catalogue results are not copied into our database or publicly cached.
"""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

import httpx

BASE_URL = "https://solocatalog.com/api/v1"


class SoloCatalogError(Exception):
    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class SoloCatalogAdapter:
    def __init__(self, api_key: str, timeout_seconds: float = 20.0):
        if not api_key or not api_key.strip():
            raise ValueError("SoloCatalog API key is required")
        self._key = api_key.strip()
        self._timeout = timeout_seconds

    @classmethod
    def from_environment(cls) -> "SoloCatalogAdapter | None":
        key = os.getenv("SOLOCATALOG_API_KEY", "").strip()
        return cls(key) if key else None

    async def _request(self, method: str, path: str, *, payload: dict | None = None,
                       params: dict | None = None) -> tuple[Any, dict[str, str]]:
        if not path.startswith("/"):
            raise SoloCatalogError("invalid_path", "Invalid SoloCatalog API path.")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=5.0)) as client:
                response = await client.request(
                    method, BASE_URL + path, json=payload, params=params,
                    headers={"Authorization": f"Bearer {self._key}", "Accept": "application/json",
                             "Content-Type": "application/json", "X-Catalog-Lang": "en"},
                )
        except httpx.TimeoutException:
            raise SoloCatalogError("timeout", "SoloCatalog API request timed out.") from None
        except httpx.RequestError:
            raise SoloCatalogError("unavailable", "SoloCatalog API is unreachable.") from None
        if response.status_code == 401:
            raise SoloCatalogError("authorization_error", "SoloCatalog rejected the API key.", 401)
        if response.status_code == 402:
            raise SoloCatalogError("quota_exhausted", "SoloCatalog free API allowance is exhausted.", 402)
        if response.status_code == 404:
            raise SoloCatalogError("not_found", "SoloCatalog has no matching catalogue record.", 404)
        if response.status_code == 429:
            raise SoloCatalogError("rate_limited", "SoloCatalog API rate limit reached.", 429)
        if response.status_code >= 400:
            raise SoloCatalogError("upstream_error", f"SoloCatalog returned HTTP {response.status_code}.", response.status_code)
        try:
            data = response.json()
        except ValueError:
            raise SoloCatalogError("invalid_response", "SoloCatalog returned invalid JSON.", response.status_code) from None
        headers = {key.lower(): value for key, value in response.headers.items()}
        return data, headers

    async def decode(self, vin: str, lang: str = "en") -> dict:
        data, headers = await self._request("POST", "/vin/decode",
            payload={"vin": vin, "lang": lang if lang in {"en", "ru", "uk"} else "en"})
        if not isinstance(data, dict):
            raise SoloCatalogError("invalid_response", "SoloCatalog VIN response is not an object.")
        result = dict(data)
        result["_provider"] = "solocatalog"
        result["_quota"] = {
            "remaining": headers.get("x-search-remaining"),
            "limit": headers.get("x-search-limit"),
            "charged": headers.get("x-search-charged"),
        }
        return result

    async def lookup(self, vin: str, mode: str, query: str | None = None,
                     diagram_id: str | None = None, lang: str = "en") -> dict:
        if mode == "groups":
            mode = "diagrams"
        if mode == "parts":
            payload = {"vin": vin, "q": (query or "")[:80], "lang": lang}
        elif mode == "diagrams":
            payload = {"mode": "diagrams", "vin": vin, "lang": lang}
        elif mode == "diagram":
            payload = {"mode": "diagram", "vin": vin, "diagram": str(diagram_id or ""), "lang": lang}
        else:
            raise SoloCatalogError("unsupported_mode", "Unsupported SoloCatalog lookup mode.")
        data, headers = await self._request("POST", "/lookup", payload=payload)
        if not isinstance(data, dict):
            raise SoloCatalogError("invalid_response", "SoloCatalog lookup response is not an object.")
        result = dict(data)
        result["_provider"] = "solocatalog"
        result["_quota"] = {
            "remaining": headers.get("x-search-remaining"),
            "limit": headers.get("x-search-limit"),
            "charged": headers.get("x-search-charged"),
        }
        return result

    async def fetch_catalogue_image(self, path: str) -> tuple[bytes, str]:
        parsed = urlparse(path)
        safe_path = parsed.path if parsed.scheme or parsed.netloc else path
        if parsed.scheme and (parsed.scheme != "https" or parsed.netloc not in {"solocatalog.com", "www.solocatalog.com"}):
            raise SoloCatalogError("invalid_image_url", "Image host is not allowed.")
        if not safe_path.startswith("/api/v1/catalogue/") or ".." in safe_path.split("/"):
            raise SoloCatalogError("invalid_image_url", "Image path is not an allowed catalogue asset.")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=5.0)) as client:
                response = await client.get(
                    BASE_URL + safe_path.removeprefix("/api/v1"),
                    params=dict(__import__("urllib.parse", fromlist=["parse_qsl"]).parse_qsl(parsed.query)),
                    headers={"Authorization": f"Bearer {self._key}", "Accept": "image/*"},
                )
        except httpx.RequestError:
            raise SoloCatalogError("unavailable", "SoloCatalog image service is unreachable.") from None
        if response.status_code >= 400:
            raise SoloCatalogError("image_unavailable", f"SoloCatalog image returned HTTP {response.status_code}.", response.status_code)
        mime = response.headers.get("content-type", "application/octet-stream").split(";")[0].strip().lower()
        if not mime.startswith("image/") or len(response.content) > 15 * 1024 * 1024:
            raise SoloCatalogError("invalid_image", "SoloCatalog returned an unsupported image asset.")
        return response.content, mime
