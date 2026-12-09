"""plan.parts relay adapter for OEM-number diagram lookup.

The API relays third-party catalogue data; keep credentials server-side and
do not persist or bulk-harvest provider data.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

BASE_URL = "https://cdn.plan.parts"


class PlanPartsError(Exception):
    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class PlanPartsAdapter:
    def __init__(self, api_key: str, timeout_seconds: float = 25.0):
        if not api_key or not api_key.strip():
            raise ValueError("plan.parts API key is required")
        self._api_key = api_key.strip()
        self._timeout = timeout_seconds

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    BASE_URL + path,
                    params=params or {},
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Accept": "application/json",
                    },
                )
        except httpx.TimeoutException:
            raise PlanPartsError("timeout", "plan.parts request timed out.") from None
        except httpx.RequestError:
            raise PlanPartsError("unavailable", "plan.parts API is unreachable.") from None

        messages = {
            401: ("authorization_error", "plan.parts rejected the API key."),
            402: ("insufficient_tokens", "plan.parts account has insufficient test tokens."),
            429: ("rate_limited", "plan.parts rate limit reached."),
        }
        if response.status_code in messages:
            code, message = messages[response.status_code]
            raise PlanPartsError(code, message, response.status_code)
        if response.status_code >= 500:
            raise PlanPartsError("unavailable", f"plan.parts server error ({response.status_code}).", response.status_code)
        if response.status_code >= 400:
            raise PlanPartsError("upstream_error", f"plan.parts rejected the request ({response.status_code}).", response.status_code)
        try:
            return response.json()
        except ValueError:
            raise PlanPartsError("invalid_response", "plan.parts returned non-JSON data.", response.status_code) from None

    async def ping(self) -> Any:
        return await self._get("/api/v1/ping")

    async def search_oem(self, number: str, lang: str = "en") -> Any:
        value = number.strip()
        if not value or len(value) > 80:
            raise PlanPartsError("invalid_oem_number", "OEM number must contain 1–80 characters.")
        return await self._get("/api/v1/aftermarket/search", {
            "q": value, "type": "OEM",
            "lang": lang if lang in {"en", "ru", "de"} else "en",
            "limit": 100,
        })

    async def part_images(
        self, number: str, catalog: str = "VW", epis_typ: int | None = None
    ) -> Any:
        value = number.strip()
        if not value or len(value) > 80:
            raise PlanPartsError("invalid_oem_number", "OEM number must contain 1–80 characters.")
        catalog_value = catalog.strip().upper()
        if catalog_value not in {"AU", "VW", "SK", "SE", "PO", "ML"}:
            raise PlanPartsError("invalid_catalog", "VAG catalog must be AU, VW, SK, SE, PO or ML.")
        params: dict[str, Any] = {"catalog": catalog_value}
        if epis_typ is not None:
            params["epis_typ"] = epis_typ
        return await self._get(
            f"/api/v1/vag/part/{quote(value, safe='')}/images", params
        )
