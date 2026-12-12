"""Versioned read-only API for the shared automotive intelligence catalogue.

This first API slice accepts a private backend service key or a super-admin session.
It is not an externally sellable API and does not yet accept third-party tenant keys.
"""
from __future__ import annotations

import asyncio
import os
import secrets
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator

from app import auth, oem_catalog

router = APIRouter(prefix="/api/oem/v1", tags=["Intelligent Catalogue"])
_bearer = HTTPBearer(auto_error=False)


async def require_catalog_access(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    x_oem_service_key: str | None = Header(default=None, alias="X-OEM-Service-Key"),
) -> dict[str, Any]:
    """Allow a configured backend service key or an interactive super-admin session."""
    expected_key = os.getenv("OEM_SERVICE_API_KEY", "").strip()
    if expected_key and len(expected_key) < 32:
        raise HTTPException(status_code=503, detail="OEM service key must contain at least 32 characters.")
    if expected_key and x_oem_service_key and secrets.compare_digest(
        x_oem_service_key, expected_key
    ):
        return {"id": None, "role": "catalogue_service", "tenant_id": None,
                "auth_method": "service_key"}
    token = credentials.credentials if credentials else None
    user = await asyncio.to_thread(auth.authenticate, token)
    return auth.require_role(user, "super_admin")


class VehicleIdentifyRequest(BaseModel):
    vin: str = Field(min_length=17, max_length=17, pattern=r"^[A-HJ-NPR-Z0-9]{17}$")

    @field_validator("vin", mode="before")
    @classmethod
    def normalize_vin(cls, value: str) -> str:
        return value.strip().upper() if isinstance(value, str) else value


class DiagramSearchRequest(BaseModel):
    vin: str = Field(min_length=17, max_length=17, pattern=r"^[A-HJ-NPR-Z0-9]{17}$")
    query: str = Field(min_length=1, max_length=160)

    @field_validator("vin", mode="before")
    @classmethod
    def normalize_vin(cls, value: str) -> str:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("query", mode="before")
    @classmethod
    def normalize_query(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value


@router.get("/health")
async def catalogue_health(_: dict = Depends(require_catalog_access)):
    result = await asyncio.to_thread(oem_catalog.database_health)
    status_code = 200 if result.get("status") == "connected" else 503
    if status_code != 200:
        raise HTTPException(status_code=503, detail="Independent OEM catalogue database is unavailable.")
    return {
        "status": "ok",
        "service": "intelligent_catalogue",
        "api_version": "v1",
        "database": result,
        "is_demo_data": False,
    }


@router.get("/summary")
async def catalogue_summary(_: dict = Depends(require_catalog_access)):
    health = await asyncio.to_thread(oem_catalog.database_health)
    if health.get("status") != "connected":
        raise HTTPException(status_code=503, detail="Independent OEM catalogue database is unavailable.")
    return await asyncio.to_thread(oem_catalog.summary)


@router.get("/coverage")
async def catalogue_coverage(_: dict = Depends(require_catalog_access)):
    health = await asyncio.to_thread(oem_catalog.database_health)
    if health.get("status") != "connected":
        raise HTTPException(status_code=503, detail="Independent OEM catalogue database is unavailable.")
    return {"manufacturers": await asyncio.to_thread(oem_catalog.manufacturer_coverage)}


@router.post("/vehicles/identify")
async def identify_vehicle(
    payload: VehicleIdentifyRequest,
    _: dict = Depends(require_catalog_access),
):
    try:
        vehicle = await asyncio.to_thread(oem_catalog.identify_vehicle, payload.vin)
        if vehicle is None:
            return {"status": "not_found", "vehicle": None, "is_demo_data": False}
        return {"status": "matched", "vehicle": vehicle, "is_demo_data": False}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Vehicle identification is temporarily unavailable.") from exc


@router.post("/diagrams/search")
async def search_diagrams(
    payload: DiagramSearchRequest,
    _: dict = Depends(require_catalog_access),
):
    try:
        positions = await asyncio.to_thread(
            oem_catalog.search_diagram_positions, payload.vin, payload.query
        )
        return {
            "status": "matched" if positions else "not_found",
            "positions": positions,
            "count": len(positions),
            "is_demo_data": False,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Diagram search is temporarily unavailable.") from exc


@router.get("/parts/{oem_number}")
async def lookup_oem_number(
    oem_number: str,
    _: dict = Depends(require_catalog_access),
):
    try:
        parts = await asyncio.to_thread(oem_catalog.search_oem_number, oem_number)
        return {
            "status": "matched" if parts else "not_found",
            "parts": parts,
            "count": len(parts),
            "is_demo_data": False,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="OEM number lookup is temporarily unavailable.") from exc


@router.get("/diagrams/{diagram_id}/download-url")
async def diagram_download(
    diagram_id: int,
    _: dict = Depends(require_catalog_access),
):
    try:
        url = await asyncio.to_thread(oem_catalog.diagram_download_url, diagram_id)
        return {"url": url, "expires_in_seconds": 300}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Licensed diagram storage is unavailable.") from exc
