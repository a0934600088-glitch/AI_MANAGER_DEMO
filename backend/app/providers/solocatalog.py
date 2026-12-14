"""SoloCatalog OEM Parts API adapter.

All VIN identity and diagram data is requested live from SoloCatalog. The adapter
never substitutes model-level or synthetic diagrams for a VIN-scoped figure.
API credentials remain server-side and provider responses are not persisted.
"""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import parse_qsl, quote, urlparse

import httpx

BASE_URL = "https://solocatalog.com/api/v1"
ALLOWED_HOSTS = {"solocatalog.com", "www.solocatalog.com"}
SUPPORTED_LANGS = {"en", "az", "ru", "fr", "es", "de", "tr", "ar"}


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
        enabled = os.getenv("SOLOCATALOG_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}
        key = os.getenv("SOLOCATALOG_API_KEY", "").strip()
        return cls(key) if enabled and key else None

    @staticmethod
    def _lang(lang: str) -> str:
        candidate = (lang or "en").lower().split("-")[0]
        return candidate if candidate in SUPPORTED_LANGS else "en"

    async def _request(self, method: str, path: str, *, payload: dict | None = None,
                       params: dict | None = None, lang: str = "en") -> tuple[Any, dict[str, str]]:
        if not path.startswith("/") or path.startswith("//") or ".." in path.split("/"):
            raise SoloCatalogError("invalid_path", "Invalid SoloCatalog API path.")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=5.0)) as client:
                response = await client.request(
                    method, BASE_URL + path, json=payload, params=params,
                    headers={
                        "Authorization": f"Bearer {self._key}",
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                        "X-Catalog-Lang": self._lang(lang),
                    },
                )
        except httpx.TimeoutException:
            raise SoloCatalogError("timeout", "SoloCatalog API request timed out.") from None
        except httpx.RequestError:
            raise SoloCatalogError("unavailable", "SoloCatalog API is unreachable.") from None
        if response.status_code == 401:
            raise SoloCatalogError("authorization_error", "SoloCatalog rejected the API key.", 401)
        if response.status_code == 402:
            raise SoloCatalogError("quota_exhausted", "SoloCatalog API allowance is exhausted.", 402)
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

    @staticmethod
    def _rows(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        if isinstance(payload, dict):
            for key in ("diagrams", "figures", "schemas", "items", "results", "data", "list", "parts"):
                value = payload.get(key)
                if isinstance(value, list):
                    return [row for row in value if isinstance(row, dict)]
                if isinstance(value, dict):
                    rows = SoloCatalogAdapter._rows(value)
                    if rows:
                        return rows
        return []

    @staticmethod
    def _catalogue_url(value: str) -> tuple[str, dict[str, str]]:
        parsed = urlparse(value)
        if parsed.scheme or parsed.netloc:
            if parsed.scheme != "https" or parsed.netloc not in ALLOWED_HOSTS:
                raise SoloCatalogError("invalid_catalogue_url", "Catalogue returned an untrusted URL.")
        path = parsed.path if parsed.scheme or parsed.netloc else value.split("?", 1)[0]
        query = parsed.query if parsed.scheme or parsed.netloc else (value.split("?", 1)[1] if "?" in value else "")
        if not path.startswith("/api/v1/catalogue/") or ".." in path.split("/"):
            raise SoloCatalogError("invalid_catalogue_url", "Catalogue returned an invalid catalogue URL.")
        return path.removeprefix("/api/v1"), dict(parse_qsl(query, keep_blank_values=True))

    @staticmethod
    def _with_quota(data: dict, headers: dict[str, str]) -> dict:
        result = dict(data)
        result["_provider"] = "solocatalog"
        result["_quota"] = {
            "remaining": headers.get("x-search-remaining"),
            "limit": headers.get("x-search-limit"),
            "charged": headers.get("x-search-charged"),
        }
        return result

    async def decode(self, vin: str, lang: str = "en") -> dict:
        clean_vin = vin.strip().upper()
        data, headers = await self._request(
            "POST", "/vin/decode",
            payload={"vin": clean_vin, "lang": self._lang(lang)}, lang=lang,
        )
        if not isinstance(data, dict):
            raise SoloCatalogError("invalid_response", "SoloCatalog VIN response is not an object.")
        returned_vin = str(data.get("vin") or "").strip().upper()
        if returned_vin != clean_vin:
            raise SoloCatalogError("vin_mismatch", "SoloCatalog response does not confirm the requested VIN.")
        if not data.get("catalogueRegion") or not data.get("catalogueGroupCode"):
            raise SoloCatalogError("catalogue_unavailable", "SoloCatalog did not return an exact OEM catalogue group for this VIN.")
        return self._with_quota(data, headers)

    async def _list_vin_figures(self, vin: str, lang: str) -> tuple[dict, list[dict[str, Any]], dict[str, str]]:
        vehicle = await self.decode(vin, lang)
        figures_url = vehicle.get("figuresUrl")
        if isinstance(figures_url, str) and figures_url.strip():
            path, params = self._catalogue_url(figures_url)
        else:
            region = quote(str(vehicle["catalogueRegion"]), safe="")
            group = quote(str(vehicle["catalogueGroupCode"]), safe="")
            path, params = f"/catalogue/epc/{region}/{group}/figures", {"vin": vin}
        params["vin"] = vin
        data, headers = await self._request("GET", path, params=params, lang=lang)
        if not isinstance(data, dict):
            raise SoloCatalogError("invalid_response", "SoloCatalog diagram list is not an object.")
        rows = self._rows(data)
        return data, rows, headers

    async def lookup(self, vin: str, mode: str, query: str | None = None,
                     diagram_id: str | None = None, lang: str = "en") -> dict:
        if mode == "groups":
            mode = "diagrams"
        if mode == "diagrams":
            data, _, headers = await self._list_vin_figures(vin, lang)
        elif mode in {"diagram", "parts"} and diagram_id:
            vehicle, figures, _ = await self._list_vin_figures(vin, lang)
            selected = next((row for row in figures if str(
                row.get("figureNumber") or row.get("figure_number") or row.get("id")
                or row.get("diagramId") or row.get("diagram_id")
            ) == str(diagram_id)), None)
            if selected is None:
                raise SoloCatalogError("not_found", "The selected figure is not present in this VIN-scoped catalogue.")
            figure_url = selected.get("figureUrl") or selected.get("figure_url")
            if isinstance(figure_url, str) and figure_url.strip():
                path, params = self._catalogue_url(figure_url)
            else:
                figures_url = vehicle.get("figuresUrl")
                if isinstance(figures_url, str) and figures_url.strip():
                    base_path, params = self._catalogue_url(figures_url)
                else:
                    region = quote(str(vehicle["catalogueRegion"]), safe="")
                    group = quote(str(vehicle["catalogueGroupCode"]), safe="")
                    base_path, params = f"/catalogue/epc/{region}/{group}/figures", {}
                path = base_path.rstrip("/") + "/" + quote(str(diagram_id), safe="")
            params["vin"] = vin
            data, headers = await self._request("GET", path, params=params, lang=lang)
        elif mode == "parts":
            data, headers = await self._request(
                "POST", "/lookup",
                payload={"vin": vin, "q": (query or "")[:80], "lang": self._lang(lang)},
                lang=lang,
            )
        else:
            raise SoloCatalogError("unsupported_mode", "Unsupported SoloCatalog lookup mode.")
        if not isinstance(data, dict):
            raise SoloCatalogError("invalid_response", "SoloCatalog lookup response is not an object.")
        return self._with_quota(data, headers)

    async def fetch_catalogue_image(self, path: str) -> tuple[bytes, str]:
        safe_path, params = self._catalogue_url(path)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=5.0)) as client:
                response = await client.get(
                    BASE_URL + safe_path, params=params,
                    headers={"Authorization": f"Bearer {self._key}", "Accept": "image/*"},
                )
        except httpx.RequestError:
            raise SoloCatalogError("unavailable", "SoloCatalog image service is unreachable.") from None
        if response.status_code == 401:
            raise SoloCatalogError("authorization_error", "SoloCatalog rejected the API key.", 401)
        if response.status_code >= 400:
            raise SoloCatalogError("image_unavailable", f"SoloCatalog image returned HTTP {response.status_code}.", response.status_code)
        mime = response.headers.get("content-type", "application/octet-stream").split(";")[0].strip().lower()
        if not mime.startswith("image/") or len(response.content) > 15 * 1024 * 1024:
            raise SoloCatalogError("invalid_image", "SoloCatalog returned an unsupported image asset.")
        return response.content, mime
