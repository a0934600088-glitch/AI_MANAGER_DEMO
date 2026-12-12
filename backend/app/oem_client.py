"""Private server-to-server client for the shared Intelligent Catalogue API."""
from __future__ import annotations

import os
import httpx


async def identify_vehicle(vin: str) -> dict | None:
    base_url = os.getenv("OEM_CATALOG_API_URL", "").strip().rstrip("/")
    service_key = os.getenv("OEM_SERVICE_API_KEY", "").strip()
    if not base_url or len(service_key) < 32:
        return None

    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
        response = await client.post(
            f"{base_url}/api/oem/v1/vehicles/identify",
            json={"vin": vin},
            headers={"X-OEM-Service-Key": service_key},
        )
        response.raise_for_status()
        payload = response.json()

    if payload.get("status") == "not_found":
        return None
    if payload.get("status") != "matched" or not isinstance(payload.get("vehicle"), dict):
        raise RuntimeError("Intelligent Catalogue returned an invalid vehicle identity response")
    return payload["vehicle"]
