"""Versioned private API for the shared automotive intelligence catalogue.

Read/search calls accept a private backend service key or a super-admin session.
Source governance and ingestion calls require a super-admin session. This is not
an externally sellable API and does not yet accept third-party tenant keys.
"""
from __future__ import annotations

import asyncio
import os
import secrets
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator, model_validator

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


async def require_catalog_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict[str, Any]:
    token = credentials.credentials if credentials else None
    user = await asyncio.to_thread(auth.authenticate, token)
    return auth.require_role(user, "super_admin")


class SourceRegisterRequest(BaseModel):
    source_key: str = Field(min_length=2, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]+$")
    display_name: str = Field(min_length=2, max_length=160)
    terms_url: str = Field(min_length=8, max_length=500, pattern=r"^https://")
    license_reference: str = Field(min_length=2, max_length=240)
    notes: str = Field(default="", max_length=2000)


class SourceReviewRequest(BaseModel):
    storage_allowed: bool = False
    redistribution_allowed: bool = False
    commercial_use_allowed: bool = False


class DiagramUploadUrlRequest(BaseModel):
    source_diagram_id: str = Field(min_length=1, max_length=160)
    mime_type: str = Field(pattern=r"^(image/png|image/jpeg|image/webp)$")
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    content_length: int = Field(ge=1, le=25 * 1024 * 1024)


class VariantImportRecord(BaseModel):
    record_id: str = Field(min_length=1, max_length=160)
    model: str = Field(min_length=1, max_length=120)
    generation: str = Field(default="", max_length=120)
    year_from: int | None = Field(default=None, ge=1886, le=2100)
    year_to: int | None = Field(default=None, ge=1886, le=2100)
    engine_code: str = Field(default="", max_length=80)
    engine_description: str = Field(default="", max_length=240)
    transmission_code: str = Field(default="", max_length=80)
    market: str = Field(default="", max_length=80)

    @model_validator(mode="after")
    def validate_year_range(self):
        if self.year_from and self.year_to and self.year_from > self.year_to:
            raise ValueError("year_from must not be after year_to")
        return self


class VinImportRecord(BaseModel):
    record_id: str = Field(min_length=1, max_length=160)
    vin: str = Field(min_length=17, max_length=17, pattern=r"^[A-HJ-NPR-Z0-9]{17}$")
    variant_record_id: str = Field(min_length=1, max_length=160)

    @field_validator("vin", mode="before")
    @classmethod
    def normalize_vin(cls, value: str) -> str:
        return value.strip().upper() if isinstance(value, str) else value


class PartImportRecord(BaseModel):
    record_id: str = Field(min_length=1, max_length=160)
    oem_number: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)


class DiagramPositionImportRecord(BaseModel):
    callout: str = Field(min_length=1, max_length=32)
    oem_number: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=240)
    x_percent: float | None = Field(default=None, ge=0, le=100)
    y_percent: float | None = Field(default=None, ge=0, le=100)


class DiagramImportRecord(BaseModel):
    source_diagram_id: str = Field(min_length=1, max_length=160)
    variant_record_id: str = Field(min_length=1, max_length=160)
    node_code: str = Field(min_length=1, max_length=80)
    node_title: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=240)
    language: str = Field(default="en", min_length=2, max_length=12)
    object_key: str = Field(min_length=3, max_length=500)
    mime_type: str = Field(pattern=r"^(image/png|image/jpeg|image/webp)$")
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    positions: list[DiagramPositionImportRecord] = Field(min_length=1, max_length=300)


class VagImportRequest(BaseModel):
    source_key: str = Field(min_length=2, max_length=80)
    brand_slug: str = Field(min_length=2, max_length=60, pattern=r"^[a-z0-9][a-z0-9-]+$")
    brand_name: str = Field(min_length=2, max_length=120)
    category: str = Field(default="passenger", pattern=r"^(passenger|commercial|special)$")
    variants: list[VariantImportRecord] = Field(default_factory=list, max_length=500)
    vin_configurations: list[VinImportRecord] = Field(default_factory=list, max_length=5000)
    parts: list[PartImportRecord] = Field(default_factory=list, max_length=5000)
    diagrams: list[DiagramImportRecord] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def validate_batch_references(self):
        allowed_vag_brands = {
            "volkswagen", "volkswagen-commercial", "audi", "seat", "skoda", "cupra"
        }
        if self.brand_slug not in allowed_vag_brands:
            raise ValueError("This importer is limited to Volkswagen Group brands")
        variant_ids = [item.record_id for item in self.variants]
        if len(variant_ids) != len(set(variant_ids)):
            raise ValueError("Variant record_id values must be unique within the batch")
        for item in self.vin_configurations:
            if item.variant_record_id not in set(variant_ids):
                # Existing source records are permitted; the importer validates them in PostgreSQL.
                continue
        if not (self.variants or self.vin_configurations or self.parts or self.diagrams):
            raise ValueError("Import batch cannot be empty")
        return self


class VehicleIdentifyRequest(BaseModel):
    vin: str = Field(min_length=17, max_length=17, pattern=r"^[A-HJ-NPR-Z0-9]{17}$")

    @field_validator("vin", mode="before")
    @classmethod
    def normalize_vin(cls, value: str) -> str:
        return value.strip().upper() if isinstance(value, str) else value


class VehicleDiagramsRequest(BaseModel):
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


@router.get("/sources")
async def list_catalogue_sources(
    _: dict = Depends(require_catalog_admin),
):
    return {"sources": await asyncio.to_thread(oem_catalog.list_sources)}


@router.post("/sources", status_code=201)
async def register_catalogue_source(
    payload: SourceRegisterRequest,
    _: dict = Depends(require_catalog_admin),
):
    try:
        source = await asyncio.to_thread(
            oem_catalog.register_source,
            payload.source_key, payload.display_name, payload.terms_url,
            payload.license_reference, payload.notes,
        )
        return {"source": source, "approval_required": True}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Source registration is unavailable.") from exc



@router.post("/sources/{source_key}/diagram-upload-url")
async def create_catalogue_diagram_upload_url(
    source_key: str,
    payload: DiagramUploadUrlRequest,
    _: dict = Depends(require_catalog_admin),
):
    try:
        result = await asyncio.to_thread(
            oem_catalog.create_diagram_upload_url,
            source_key, payload.source_diagram_id, payload.mime_type,
            payload.sha256, payload.content_length,
        )
        return result
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Private diagram upload is unavailable.") from exc


@router.put("/sources/{source_key}/review")
async def review_catalogue_source(
    source_key: str,
    payload: SourceReviewRequest,
    user: dict = Depends(require_catalog_admin),
):
    try:
        source = await asyncio.to_thread(
            oem_catalog.review_source,
            source_key, user.get("username") or f"admin:{user.get('id')}",
            payload.storage_allowed, payload.redistribution_allowed,
            payload.commercial_use_allowed,
        )
        return {"source": source}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Source review could not be saved.") from exc


@router.post("/imports/vag")
async def import_vag_catalogue_batch(
    payload: VagImportRequest,
    _: dict = Depends(require_catalog_admin),
):
    try:
        result = await asyncio.to_thread(
            oem_catalog.import_vag_brand_batch,
            payload.source_key, payload.brand_slug, payload.brand_name,
            payload.category,
            [item.model_dump() for item in payload.variants],
            [item.model_dump() for item in payload.vin_configurations],
            [item.model_dump() for item in payload.parts],
            [item.model_dump() for item in payload.diagrams],
        )
        return result
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Catalogue import failed; inspect the import job status.") from exc


@router.get("/imports/{job_id}")
async def get_catalogue_import_job(
    job_id: int,
    _: dict = Depends(require_catalog_admin),
):
    try:
        job = await asyncio.to_thread(oem_catalog.import_job_status, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Import job not found.")
        return {"job": job}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Import job status is unavailable.") from exc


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


@router.post("/vehicles/diagrams")
async def vehicle_diagrams(
    payload: VehicleDiagramsRequest,
    _: dict = Depends(require_catalog_access),
):
    try:
        diagrams = await asyncio.to_thread(oem_catalog.list_vehicle_diagrams, payload.vin)
        groups: dict[str, dict[str, Any]] = {}
        for diagram in diagrams:
            code = diagram["node_code"]
            group = groups.setdefault(code, {
                "node_code": code, "name": diagram.get("node_title") or code, "diagrams": []
            })
            group["diagrams"].append(diagram)
        return {
            "status": "matched" if diagrams else "not_found",
            "groups": list(groups.values()),
            "count": len(diagrams),
            "is_demo_data": False,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Vehicle diagram lookup is unavailable.") from exc


@router.get("/diagrams/{diagram_id}/positions")
async def get_diagram_positions(
    diagram_id: int,
    _: dict = Depends(require_catalog_access),
):
    try:
        positions = await asyncio.to_thread(oem_catalog.diagram_positions, diagram_id)
        return {
            "status": "matched" if positions else "empty",
            "positions": positions,
            "count": len(positions),
            "is_demo_data": False,
        }
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Diagram positions are unavailable.") from exc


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
