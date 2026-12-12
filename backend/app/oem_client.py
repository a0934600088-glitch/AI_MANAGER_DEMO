"""Private server-to-server client for the shared Intelligent Catalogue API."""
from __future__ import annotations

import os
import httpx


def _configuration() -> tuple[str, str] | None:
    base_url = os.getenv("OEM_CATALOG_API_URL", "").strip().rstrip("/")
    service_key = os.getenv("OEM_SERVICE_API_KEY", "").strip()
    if not base_url or len(service_key) < 32:
        return None
    return base_url, service_key


async def _request(method: str, path: str, *, payload: dict | None = None) -> dict:
    config = _configuration()
    if not config:
        raise RuntimeError("Internal catalogue client is not configured")
    base_url, service_key = config
    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
        response = await client.request(
            method,
            f"{base_url}/api/oem/v1{path}",
            json=payload,
            headers={"X-OEM-Service-Key": service_key},
        )
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict):
        raise RuntimeError("Intelligent Catalogue returned a non-object response")
    return result


async def identify_vehicle(vin: str) -> dict | None:
    if not _configuration():
        return None
    payload = await _request("POST", "/vehicles/identify", payload={"vin": vin})
    if payload.get("status") == "not_found":
        return None
    if payload.get("status") != "matched" or not isinstance(payload.get("vehicle"), dict):
        raise RuntimeError("Intelligent Catalogue returned an invalid vehicle identity response")
    return payload["vehicle"]


async def _vehicle_diagrams(vin: str) -> list[dict]:
    payload = await _request("POST", "/vehicles/diagrams", payload={"vin": vin})
    if payload.get("status") != "matched":
        return []
    groups = payload.get("groups")
    if not isinstance(groups, list):
        raise RuntimeError("Intelligent Catalogue returned an invalid diagram group response")
    diagrams: list[dict] = []
    for group in groups:
        if isinstance(group, dict):
            for diagram in group.get("diagrams", []):
                if isinstance(diagram, dict):
                    diagrams.append(diagram)
    return diagrams


async def _diagram_with_image(diagram: dict) -> dict | None:
    diagram_id = diagram.get("id")
    if not isinstance(diagram_id, int):
        return None
    payload = await _request("GET", f"/diagrams/{diagram_id}/download-url")
    image_url = payload.get("url")
    if not isinstance(image_url, str) or not image_url.startswith("https://"):
        return None
    return {
        **diagram,
        "groupId": diagram.get("node_code"),
        "name": diagram.get("title"),
        "img": image_url,
        "diagramId": diagram_id,
    }


async def _diagram_parts(diagram_id: int) -> dict:
    payload = await _request("GET", f"/diagrams/{diagram_id}/positions")
    positions = payload.get("positions")
    if not isinstance(positions, list):
        raise RuntimeError("Intelligent Catalogue returned invalid diagram positions")
    parts = []
    overlay = []
    for position in positions:
        if not isinstance(position, dict):
            continue
        callout = str(position.get("callout") or "")
        parts.append({
            "oeNumber": position.get("oem_number"),
            "callout": callout,
            "description": position.get("part_description") or position.get("label") or "",
        })
        x = position.get("x_percent")
        y = position.get("y_percent")
        if x is not None and y is not None:
            overlay.append({
                "number": callout,
                "x": float(x) / 100.0,
                "y": float(y) / 100.0,
            })
    return {"partGroups": [{"parts": parts}], "positions": overlay}


async def lookup(
    vin: str,
    mode: str,
    query: str | None = None,
    lang: str = "en",
    group_id: str | int | None = None,
) -> dict | None:
    """Return a TradeSoft-compatible result shape or None for safe provider fallback."""
    if mode == "models" or not _configuration():
        return None
    vehicle = await identify_vehicle(vin)
    if not vehicle:
        return None
    diagrams = await _vehicle_diagrams(vin)
    if not diagrams:
        return None

    if mode == "groups":
        groups = []
        seen = set()
        for diagram in diagrams:
            node_code = str(diagram.get("node_code") or "")
            if node_code and node_code not in seen:
                seen.add(node_code)
                groups.append({"groupId": node_code, "name": diagram.get("node_title") or node_code, "hasSubgroups": False})
        return {"vehicle": vehicle, "catalogId": "intelligent_catalogue",
                "groups": {"items": groups}}

    if mode in {"diagrams", "diagram"}:
        schemas = []
        for diagram in diagrams:
            rendered = await _diagram_with_image(diagram)
            if rendered:
                schemas.append(rendered)
        if not schemas:
            return None
        return {"vehicle": vehicle, "catalogId": "intelligent_catalogue",
                "schemas": {"list": schemas}}

    if mode != "parts":
        return None

    if group_id is not None:
        candidates = [
            item for item in diagrams
            if str(item.get("node_code") or "") == str(group_id)
        ]
        if len(candidates) != 1:
            return {
                "status": "ambiguous" if candidates else "not_found",
                "candidates": candidates,
            }
        rendered = await _diagram_with_image(candidates[0])
        if not rendered:
            return None
        parts = await _diagram_parts(rendered["diagramId"])
        if not parts["partGroups"][0]["parts"]:
            return None
        return {
            "vehicle": vehicle,
            "catalogId": "intelligent_catalogue",
            "parts": {"img": rendered["img"], **parts},
            "selectedSchema": rendered,
            "resolvedGroupId": group_id,
        }

    if not query or not query.strip():
        return None
    matches = await _request(
        "POST", "/diagrams/search", payload={"vin": vin, "query": query.strip()}
    )
    positions = matches.get("positions")
    if not isinstance(positions, list) or not positions:
        return None
    diagram_ids = {row.get("diagram_id") for row in positions if isinstance(row, dict)}
    schemas = []
    for diagram in diagrams:
        if diagram.get("id") in diagram_ids:
            rendered = await _diagram_with_image(diagram)
            if rendered:
                schemas.append(rendered)
    if not schemas:
        return None
    return {
        "vehicle": vehicle,
        "catalogId": "intelligent_catalogue",
        "query": query.strip(),
        "suggestions": [],
        "schemas": {"list": schemas},
        "matchedPositions": positions,
        "note": "Select the exact verified factory diagram for this VIN.",
    }
