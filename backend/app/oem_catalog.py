"""Independent OEM catalogue storage and coverage API.

This module deliberately stores only catalog entities and VIN fingerprints.
Raw customer VINs, chat text, phone numbers and customer identifiers are never
persisted here. A diagram is eligible for serving only after its source record
has explicit storage/redistribution permission and the asset is marked verified.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from threading import Lock
from urllib.parse import urlparse, urlunparse

import psycopg
from psycopg.rows import dict_row

_READY = False
_LOCK = Lock()


def _dsn() -> str:
    value = os.getenv("OEM_DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("OEM_DATABASE_URL is not configured")
    parsed = urlparse(value)
    if parsed.scheme == "postgres":
        parsed = parsed._replace(scheme="postgresql")
    return urlunparse(parsed)


def _connect():
    return psycopg.connect(_dsn(), row_factory=dict_row, connect_timeout=5)


def vin_fingerprint(vin: str) -> str:
    normalized = vin.strip().upper()
    if not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", normalized):
        raise ValueError("VIN must contain 17 valid VIN characters")
    secret = os.getenv("OEM_VIN_HASH_KEY", "").encode("utf-8")
    if len(secret) < 32:
        raise RuntimeError("OEM_VIN_HASH_KEY must be configured with at least 32 characters")
    return hmac.new(secret, normalized.encode("ascii"), hashlib.sha256).hexdigest()


def ensure_schema() -> None:
    global _READY
    if _READY:
        return
    with _LOCK:
        if _READY:
            return
        with _connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_sources (
                    id BIGSERIAL PRIMARY KEY,
                    source_key TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    terms_url TEXT,
                    license_reference TEXT,
                    storage_allowed BOOLEAN NOT NULL DEFAULT FALSE,
                    redistribution_allowed BOOLEAN NOT NULL DEFAULT FALSE,
                    commercial_use_allowed BOOLEAN NOT NULL DEFAULT FALSE,
                    reviewed_by TEXT,
                    reviewed_at TIMESTAMPTZ,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CHECK (NOT redistribution_allowed OR storage_allowed)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_manufacturers (
                    id BIGSERIAL PRIMARY KEY,
                    slug TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL CHECK (category IN ('passenger','commercial','special')),
                    icon TEXT NOT NULL DEFAULT '🚘',
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_vehicle_variants (
                    id BIGSERIAL PRIMARY KEY,
                    manufacturer_id BIGINT NOT NULL REFERENCES oem_manufacturers(id),
                    model TEXT NOT NULL,
                    generation TEXT NOT NULL DEFAULT '',
                    year_from SMALLINT,
                    year_to SMALLINT,
                    engine_code TEXT NOT NULL DEFAULT '',
                    engine_description TEXT NOT NULL DEFAULT '',
                    transmission_code TEXT NOT NULL DEFAULT '',
                    market TEXT NOT NULL DEFAULT '',
                    source_id BIGINT REFERENCES oem_sources(id),
                    source_record_id TEXT,
                    verified BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    CHECK (year_from IS NULL OR year_to IS NULL OR year_from <= year_to)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_vin_configurations (
                    id BIGSERIAL PRIMARY KEY,
                    vin_sha256 CHAR(64) NOT NULL UNIQUE,
                    vehicle_variant_id BIGINT NOT NULL REFERENCES oem_vehicle_variants(id),
                    source_id BIGINT NOT NULL REFERENCES oem_sources(id),
                    source_record_id TEXT,
                    verified_at TIMESTAMPTZ NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_diagrams (
                    id BIGSERIAL PRIMARY KEY,
                    vehicle_variant_id BIGINT NOT NULL REFERENCES oem_vehicle_variants(id),
                    source_id BIGINT NOT NULL REFERENCES oem_sources(id),
                    node_code TEXT NOT NULL,
                    title TEXT NOT NULL,
                    language TEXT NOT NULL DEFAULT 'en',
                    object_key TEXT NOT NULL UNIQUE,
                    mime_type TEXT NOT NULL,
                    sha256 CHAR(64) NOT NULL,
                    source_diagram_id TEXT,
                    license_reference TEXT NOT NULL,
                    verified BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE(vehicle_variant_id, source_id, source_diagram_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_parts (
                    id BIGSERIAL PRIMARY KEY,
                    manufacturer_id BIGINT NOT NULL REFERENCES oem_manufacturers(id),
                    oem_number TEXT NOT NULL,
                    normalized_number TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    source_id BIGINT NOT NULL REFERENCES oem_sources(id),
                    source_record_id TEXT,
                    verified BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE(manufacturer_id, normalized_number, source_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_diagram_positions (
                    id BIGSERIAL PRIMARY KEY,
                    diagram_id BIGINT NOT NULL REFERENCES oem_diagrams(id) ON DELETE CASCADE,
                    callout TEXT NOT NULL,
                    part_id BIGINT NOT NULL REFERENCES oem_parts(id),
                    label TEXT NOT NULL DEFAULT '',
                    x_percent NUMERIC(6,3),
                    y_percent NUMERIC(6,3),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE(diagram_id, callout, part_id),
                    CHECK (x_percent IS NULL OR (x_percent >= 0 AND x_percent <= 100)),
                    CHECK (y_percent IS NULL OR (y_percent >= 0 AND y_percent <= 100))
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_coverage_targets (
                    id BIGSERIAL PRIMARY KEY,
                    manufacturer_id BIGINT NOT NULL REFERENCES oem_manufacturers(id),
                    metric TEXT NOT NULL CHECK (metric IN ('vin','parts','diagrams','positions')),
                    target_count BIGINT NOT NULL CHECK (target_count > 0),
                    basis TEXT NOT NULL,
                    reviewed_at TIMESTAMPTZ NOT NULL,
                    UNIQUE(manufacturer_id, metric)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oem_import_jobs (
                    id BIGSERIAL PRIMARY KEY,
                    source_id BIGINT NOT NULL REFERENCES oem_sources(id),
                    status TEXT NOT NULL CHECK (status IN ('queued','running','completed','failed','cancelled')),
                    records_seen BIGINT NOT NULL DEFAULT 0,
                    records_accepted BIGINT NOT NULL DEFAULT 0,
                    records_rejected BIGINT NOT NULL DEFAULT 0,
                    error_code TEXT,
                    started_at TIMESTAMPTZ,
                    finished_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS ix_oem_variant_lookup ON oem_vehicle_variants(manufacturer_id, model, year_from, year_to)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_oem_vin_variant ON oem_vin_configurations(vehicle_variant_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_oem_diagram_variant ON oem_diagrams(vehicle_variant_id, verified)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_oem_part_number ON oem_parts(normalized_number, verified)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_oem_position_diagram ON oem_diagram_positions(diagram_id)")
            conn.execute("INSERT INTO oem_schema_migrations(version) VALUES (1) ON CONFLICT DO NOTHING")
        _READY = True


def database_health() -> dict:
    try:
        ensure_schema()
        with _connect() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "connected", "schema": "ready"}
    except Exception as exc:
        return {"status": "unavailable", "error_type": type(exc).__name__}


def summary() -> dict:
    ensure_schema()
    with _connect() as conn:
        counts = conn.execute("""
            SELECT
              (SELECT COUNT(*) FROM oem_manufacturers WHERE active) AS manufacturers,
              (SELECT COUNT(*) FROM oem_vehicle_variants WHERE verified) AS vehicle_variants,
              (SELECT COUNT(*) FROM oem_vin_configurations) AS vin_configurations,
              (SELECT COUNT(*) FROM oem_parts WHERE verified) AS original_parts,
              (SELECT COUNT(*) FROM oem_diagrams WHERE verified) AS factory_diagrams,
              (SELECT COUNT(*) FROM oem_diagram_positions p
                 JOIN oem_diagrams d ON d.id=p.diagram_id AND d.verified
                 JOIN oem_parts op ON op.id=p.part_id AND op.verified) AS diagram_positions,
              (SELECT COUNT(*) FROM oem_sources WHERE storage_allowed) AS approved_sources,
              (SELECT COUNT(*) FROM oem_import_jobs WHERE status IN ('queued','running')) AS active_imports
        """).fetchone()
    return {"database": "connected", "counts": dict(counts), "is_demo_data": False}


def manufacturer_coverage() -> list[dict]:
    ensure_schema()
    with _connect() as conn:
        rows = conn.execute("""
            SELECT m.id,m.slug,m.name,m.category,m.icon,
              (SELECT COUNT(*) FROM oem_vin_configurations v
                JOIN oem_vehicle_variants vv ON vv.id=v.vehicle_variant_id
                WHERE vv.manufacturer_id=m.id) AS vin_count,
              (SELECT COUNT(*) FROM oem_parts p WHERE p.manufacturer_id=m.id AND p.verified) AS part_count,
              (SELECT COUNT(*) FROM oem_diagrams d
                JOIN oem_vehicle_variants vv ON vv.id=d.vehicle_variant_id
                WHERE vv.manufacturer_id=m.id AND d.verified) AS diagram_count,
              (SELECT COUNT(*) FROM oem_diagram_positions p
                JOIN oem_diagrams d ON d.id=p.diagram_id AND d.verified
                JOIN oem_vehicle_variants vv ON vv.id=d.vehicle_variant_id
                WHERE vv.manufacturer_id=m.id) AS position_count,
              (SELECT jsonb_object_agg(t.metric,jsonb_build_object(
                    'target',t.target_count,'basis',t.basis,
                    'percent',ROUND(LEAST(100.0,(
                      CASE t.metric WHEN 'vin' THEN
                        (SELECT COUNT(*) FROM oem_vin_configurations v JOIN oem_vehicle_variants vv ON vv.id=v.vehicle_variant_id WHERE vv.manufacturer_id=m.id)
                      WHEN 'parts' THEN
                        (SELECT COUNT(*) FROM oem_parts p WHERE p.manufacturer_id=m.id AND p.verified)
                      WHEN 'diagrams' THEN
                        (SELECT COUNT(*) FROM oem_diagrams d JOIN oem_vehicle_variants vv ON vv.id=d.vehicle_variant_id WHERE vv.manufacturer_id=m.id AND d.verified)
                      ELSE
                        (SELECT COUNT(*) FROM oem_diagram_positions p JOIN oem_diagrams d ON d.id=p.diagram_id AND d.verified JOIN oem_vehicle_variants vv ON vv.id=d.vehicle_variant_id WHERE vv.manufacturer_id=m.id)
                      END
                    )::numeric/t.target_count*100),2)))
                FROM oem_coverage_targets t WHERE t.manufacturer_id=m.id) AS coverage
            FROM oem_manufacturers m WHERE m.active ORDER BY m.name
        """).fetchall()
    return [dict(row) for row in rows]



def identify_vehicle(vin: str) -> dict | None:
    """Resolve a VIN only through a verified variant and an approved source."""
    fingerprint = vin_fingerprint(vin)
    ensure_schema()
    with _connect() as conn:
        row = conn.execute("""
            SELECT m.name AS manufacturer, m.category AS vehicle_category,
                   vv.model, vv.generation, vv.year_from, vv.year_to,
                   vv.engine_code, vv.engine_description,
                   vv.transmission_code, vv.market,
                   s.display_name AS source, s.license_reference,
                   vc.verified_at
            FROM oem_vin_configurations vc
            JOIN oem_vehicle_variants vv
              ON vv.id=vc.vehicle_variant_id AND vv.verified
            JOIN oem_manufacturers m
              ON m.id=vv.manufacturer_id AND m.active
            JOIN oem_sources s
              ON s.id=vc.source_id AND s.storage_allowed AND s.redistribution_allowed AND s.commercial_use_allowed
            WHERE vc.vin_sha256=%s
            LIMIT 1
        """, (fingerprint,)).fetchone()
    return dict(row) if row else None

def search_oem_number(number: str) -> list[dict]:
    normalized = "".join(ch for ch in number.upper() if ch.isalnum())
    if not normalized or len(normalized) > 64:
        raise ValueError("Invalid OEM number")
    ensure_schema()
    with _connect() as conn:
        rows = conn.execute("""
            SELECT p.oem_number,p.description,m.name AS manufacturer,s.display_name AS source
            FROM oem_parts p
            JOIN oem_manufacturers m ON m.id=p.manufacturer_id
            JOIN oem_sources s ON s.id=p.source_id AND s.storage_allowed AND s.redistribution_allowed AND s.commercial_use_allowed
            WHERE p.normalized_number=%s AND p.verified
            ORDER BY m.name
        """, (normalized,)).fetchall()
    return [dict(row) for row in rows]


def search_diagram_positions(vin: str, query: str) -> list[dict]:
    fingerprint = vin_fingerprint(vin)
    term = query.strip()[:160]
    if not term:
        raise ValueError("A part name or OEM number is required")
    ensure_schema()
    with _connect() as conn:
        rows = conn.execute("""
            SELECT d.id AS diagram_id,d.node_code,d.title AS diagram_title,
              p.callout,p.label,op.oem_number,op.description AS part_description,
              m.name AS manufacturer,vv.model,vv.generation
            FROM oem_vin_configurations vc
            JOIN oem_sources vin_src ON vin_src.id=vc.source_id AND vin_src.storage_allowed AND vin_src.redistribution_allowed AND vin_src.commercial_use_allowed
            JOIN oem_vehicle_variants vv ON vv.id=vc.vehicle_variant_id AND vv.verified
            JOIN oem_manufacturers m ON m.id=vv.manufacturer_id
            JOIN oem_diagrams d ON d.vehicle_variant_id=vv.id AND d.verified
            JOIN oem_diagram_positions p ON p.diagram_id=d.id
            JOIN oem_parts op ON op.id=p.part_id AND op.verified
            JOIN oem_sources part_src ON part_src.id=op.source_id AND part_src.storage_allowed AND part_src.redistribution_allowed AND part_src.commercial_use_allowed
            JOIN oem_sources src ON src.id=d.source_id AND src.storage_allowed AND src.redistribution_allowed AND src.commercial_use_allowed
            WHERE vc.vin_sha256=%s
              AND (op.normalized_number=%s OR p.label ILIKE %s OR op.description ILIKE %s)
            ORDER BY d.node_code,p.callout
            LIMIT 100
        """, (fingerprint, "".join(ch for ch in term.upper() if ch.isalnum()),
              "%" + term + "%", "%" + term + "%")).fetchall()
    return [dict(row) for row in rows]


def diagram_download_url(diagram_id: int) -> str:
    """Return a short-lived signed URL only for a verified, licensed diagram."""
    if not diagram_storage_configured():
        raise RuntimeError("Private diagram object storage is not configured")
    ensure_schema()
    with _connect() as conn:
        row = conn.execute("""
            SELECT d.object_key, d.mime_type
            FROM oem_diagrams d
            JOIN oem_sources s ON s.id=d.source_id AND s.storage_allowed AND s.redistribution_allowed AND s.commercial_use_allowed
            WHERE d.id=%s AND d.verified
        """, (diagram_id,)).fetchone()
    if not row:
        raise LookupError("Verified and licensed diagram not found")
    import boto3
    from botocore.config import Config
    client = boto3.client(
        "s3",
        endpoint_url=os.environ["OEM_S3_ENDPOINT_URL"],
        aws_access_key_id=os.environ["OEM_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["OEM_S3_SECRET_ACCESS_KEY"],
        region_name=os.getenv("OEM_S3_REGION", "iad"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": os.environ["OEM_S3_BUCKET"], "Key": row["object_key"]},
        ExpiresIn=300,
    )


def diagram_storage_configured() -> bool:
    required = ("OEM_S3_ENDPOINT_URL","OEM_S3_BUCKET","OEM_S3_ACCESS_KEY_ID","OEM_S3_SECRET_ACCESS_KEY")
    return all(os.getenv(key, "").strip() for key in required)
