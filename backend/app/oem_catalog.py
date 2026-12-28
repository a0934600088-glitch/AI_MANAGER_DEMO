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
                    node_title TEXT NOT NULL DEFAULT '',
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
            conn.execute("ALTER TABLE oem_diagrams ADD COLUMN IF NOT EXISTS node_title TEXT NOT NULL DEFAULT ''")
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
            conn.execute("INSERT INTO oem_schema_migrations(version) VALUES (2) ON CONFLICT DO NOTHING")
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
                 JOIN oem_parts op ON op.id=p.part_id AND op.verified AND op.manufacturer_id=vv.manufacturer_id) AS diagram_positions,
              (SELECT COUNT(*) FROM oem_sources WHERE storage_allowed AND redistribution_allowed AND commercial_use_allowed AND reviewed_at IS NOT NULL) AS approved_sources,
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
            JOIN oem_sources variant_src ON variant_src.id=vv.source_id
              AND variant_src.storage_allowed AND variant_src.redistribution_allowed
              AND variant_src.commercial_use_allowed AND variant_src.reviewed_at IS NOT NULL
            JOIN oem_manufacturers m
              ON m.id=vv.manufacturer_id AND m.active
            JOIN oem_sources s
              ON s.id=vc.source_id AND s.storage_allowed AND s.redistribution_allowed AND s.commercial_use_allowed AND s.reviewed_at IS NOT NULL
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
            JOIN oem_sources s ON s.id=p.source_id AND s.storage_allowed AND s.redistribution_allowed AND s.commercial_use_allowed AND s.reviewed_at IS NOT NULL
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
    normalized = "".join(ch for ch in term.upper() if ch.isalnum())
    with _connect() as conn:
        rows = conn.execute("""
            SELECT d.id AS diagram_id,d.node_code,d.title AS diagram_title,
                   p.callout,p.label,p.x_percent,p.y_percent,
                   op.oem_number,op.description AS part_description,
                   m.name AS manufacturer,vv.model,vv.generation
            FROM oem_vin_configurations vc
            JOIN oem_sources vin_src ON vin_src.id=vc.source_id
              AND vin_src.storage_allowed AND vin_src.redistribution_allowed
              AND vin_src.commercial_use_allowed AND vin_src.reviewed_at IS NOT NULL
            JOIN oem_vehicle_variants vv ON vv.id=vc.vehicle_variant_id AND vv.verified
            JOIN oem_sources variant_src ON variant_src.id=vv.source_id
              AND variant_src.storage_allowed AND variant_src.redistribution_allowed
              AND variant_src.commercial_use_allowed AND variant_src.reviewed_at IS NOT NULL
            JOIN oem_manufacturers m ON m.id=vv.manufacturer_id AND m.active
            JOIN oem_diagrams d ON d.vehicle_variant_id=vv.id AND d.verified
            JOIN oem_sources diagram_src ON diagram_src.id=d.source_id
              AND diagram_src.storage_allowed AND diagram_src.redistribution_allowed
              AND diagram_src.commercial_use_allowed AND diagram_src.reviewed_at IS NOT NULL
            JOIN oem_diagram_positions p ON p.diagram_id=d.id
            JOIN oem_parts op ON op.id=p.part_id AND op.verified
              AND op.manufacturer_id=vv.manufacturer_id
            JOIN oem_sources part_src ON part_src.id=op.source_id
              AND part_src.storage_allowed AND part_src.redistribution_allowed
              AND part_src.commercial_use_allowed AND part_src.reviewed_at IS NOT NULL
            WHERE vc.vin_sha256=%s
              AND (op.normalized_number=%s OR p.label ILIKE %s OR op.description ILIKE %s)
            ORDER BY d.node_code,p.callout
            LIMIT 100
        """, (fingerprint, normalized, "%" + term + "%", "%" + term + "%")).fetchall()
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
            JOIN oem_vehicle_variants vv ON vv.id=d.vehicle_variant_id AND vv.verified
            JOIN oem_sources variant_src ON variant_src.id=vv.source_id
              AND variant_src.storage_allowed AND variant_src.redistribution_allowed
              AND variant_src.commercial_use_allowed AND variant_src.reviewed_at IS NOT NULL
            JOIN oem_sources s ON s.id=d.source_id AND s.storage_allowed AND s.redistribution_allowed AND s.commercial_use_allowed AND s.reviewed_at IS NOT NULL
            WHERE d.id=%s AND d.verified
        """, (diagram_id,)).fetchone()
    if not row:
        raise LookupError("Verified and licensed diagram not found")
    import boto3
    from botocore.config import Config
    client = boto3.client(
        "s3",
        endpoint_url=os.getenv("OEM_S3_PUBLIC_ENDPOINT_URL", os.environ["OEM_S3_ENDPOINT_URL"]),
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



def list_sources() -> list[dict]:
    ensure_schema()
    with _connect() as conn:
        rows = conn.execute("""
            SELECT id,source_key,display_name,terms_url,license_reference,
                   storage_allowed,redistribution_allowed,commercial_use_allowed,
                   reviewed_by,reviewed_at,notes
            FROM oem_sources ORDER BY display_name
        """).fetchall()
    return [dict(row) for row in rows]

def register_source(
    source_key: str, display_name: str, terms_url: str,
    license_reference: str, notes: str = "",
) -> dict:
    """Register a source as unapproved; registration never grants data rights."""
    key = source_key.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,79}", key):
        raise ValueError("Invalid source key")
    if not display_name.strip() or not terms_url.strip() or not license_reference.strip():
        raise ValueError("Source name, terms URL and license reference are required")
    ensure_schema()
    with _connect() as conn:
        row = conn.execute("""
            INSERT INTO oem_sources
              (source_key,display_name,terms_url,license_reference,notes)
            VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT(source_key) DO NOTHING
            RETURNING id,source_key,display_name,storage_allowed,
                      redistribution_allowed,commercial_use_allowed,
                      reviewed_by,reviewed_at
        """, (key, display_name.strip(), terms_url.strip(),
              license_reference.strip(), notes.strip()[:2000])).fetchone()
        if row:
            return dict(row)
        existing = conn.execute("""
            SELECT id,source_key,display_name,terms_url,license_reference,
                   storage_allowed,redistribution_allowed,commercial_use_allowed,
                   reviewed_by,reviewed_at
            FROM oem_sources WHERE source_key=%s
        """, (key,)).fetchone()
        if not existing:
            raise RuntimeError("Source registration did not persist")
        if (existing["display_name"] != display_name.strip()
                or existing["terms_url"] != terms_url.strip()
                or existing["license_reference"] != license_reference.strip()):
            raise ValueError("Source key already exists with different source or license metadata")
        return dict(existing)


def review_source(
    source_key: str, reviewed_by: str, storage_allowed: bool,
    redistribution_allowed: bool, commercial_use_allowed: bool,
) -> dict:
    """Apply explicit human-reviewed rights; never infer permissions from a URL."""
    key = source_key.strip().lower()
    reviewer = reviewed_by.strip()
    if not reviewer:
        raise ValueError("Reviewer identity is required")
    if redistribution_allowed and not storage_allowed:
        raise ValueError("Redistribution permission requires storage permission")
    ensure_schema()
    with _connect() as conn:
        source = conn.execute("""
            SELECT id,terms_url,license_reference FROM oem_sources
            WHERE source_key=%s
        """, (key,)).fetchone()
        if not source:
            raise LookupError("Catalogue source not found")
        if not source["terms_url"] or not source["license_reference"]:
            raise ValueError("Source terms URL and license reference are required before review")
        row = conn.execute("""
            UPDATE oem_sources
            SET storage_allowed=%s, redistribution_allowed=%s,
                commercial_use_allowed=%s, reviewed_by=%s, reviewed_at=NOW()
            WHERE id=%s
            RETURNING id,source_key,display_name,storage_allowed,
                      redistribution_allowed,commercial_use_allowed,
                      reviewed_by,reviewed_at
        """, (storage_allowed, redistribution_allowed,
              commercial_use_allowed, reviewer, source["id"])).fetchone()
    return dict(row)



def _private_s3_client(*, public_endpoint: bool = False):
    if not diagram_storage_configured():
        raise RuntimeError("Private diagram object storage is not configured")
    import boto3
    from botocore.config import Config
    return boto3.client(
        "s3",
        endpoint_url=(os.getenv("OEM_S3_PUBLIC_ENDPOINT_URL") or os.environ["OEM_S3_ENDPOINT_URL"]) if public_endpoint else os.environ["OEM_S3_ENDPOINT_URL"],
        aws_access_key_id=os.environ["OEM_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["OEM_S3_SECRET_ACCESS_KEY"],
        region_name=os.getenv("OEM_S3_REGION", "iad"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )



def create_diagram_upload_url(
    source_key: str, source_diagram_id: str, mime_type: str,
    expected_sha256: str, content_length: int,
) -> dict:
    key = source_key.strip().lower()
    diagram_id = source_diagram_id.strip()
    extensions = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,79}", key):
        raise ValueError("Invalid source key")
    if mime_type not in extensions:
        raise ValueError("Unsupported diagram image format")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", diagram_id) or ".." in diagram_id:
        raise ValueError("Invalid source diagram identifier")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha256):
        raise ValueError("Diagram SHA-256 must contain 64 hexadecimal characters")
    if content_length < 1 or content_length > 25 * 1024 * 1024:
        raise ValueError("Diagram asset must be between 1 byte and 25 MB")
    ensure_schema()
    with _connect() as conn:
        source = conn.execute("""
            SELECT storage_allowed,reviewed_at,terms_url,license_reference
            FROM oem_sources WHERE source_key=%s
        """, (key,)).fetchone()
    if not source:
        raise LookupError("Catalogue source not found")
    if not (source["storage_allowed"] and source["reviewed_at"]
            and source["terms_url"] and source["license_reference"]):
        raise PermissionError("Source is not approved for diagram storage")
    object_key = f"{key}/{diagram_id}-{expected_sha256[:12].lower()}.{extensions[mime_type]}"
    bucket = os.environ.get("OEM_S3_BUCKET", "").strip()
    if not bucket:
        raise RuntimeError("Private diagram object storage is not configured")
    url = _private_s3_client(public_endpoint=True).generate_presigned_url(
        "put_object",
        Params={
            "Bucket": bucket,
            "Key": object_key,
            "ContentType": mime_type,
            "ContentLength": content_length,
            "Metadata": {"sha256": expected_sha256.lower()},
        },
        ExpiresIn=300,
        HttpMethod="PUT",
    )
    return {
        "object_key": object_key,
        "upload_url": url,
        "required_headers": {
            "Content-Type": mime_type,
            "Content-Length": str(content_length),
            "x-amz-meta-sha256": expected_sha256.lower(),
        },
        "expires_in_seconds": 300,
        "maximum_size_bytes": 25 * 1024 * 1024,
    }

def _verify_private_diagram_asset(source_key: str, object_key: str,
                                  mime_type: str, expected_sha256: str) -> None:
    if mime_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise ValueError("Unsupported diagram image format")
    if (not object_key.startswith(source_key + "/")
            or ".." in object_key.split("/")
            or object_key.startswith("/")):
        raise ValueError("Diagram object key must be isolated under its source prefix")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_sha256):
        raise ValueError("Diagram SHA-256 must contain 64 hexadecimal characters")
    client = _private_s3_client()
    bucket = os.environ["OEM_S3_BUCKET"]
    head = client.head_object(Bucket=bucket, Key=object_key)
    size = int(head.get("ContentLength") or 0)
    if size < 1 or size > 25 * 1024 * 1024:
        raise ValueError("Diagram asset must be between 1 byte and 25 MB")
    if head.get("ContentType") != mime_type:
        raise ValueError("Diagram object MIME type does not match import manifest")
    metadata_hash = (head.get("Metadata") or {}).get("sha256", "").lower()
    if metadata_hash and not hmac.compare_digest(metadata_hash, expected_sha256.lower()):
        raise ValueError("Diagram object SHA-256 metadata does not match import manifest")
    asset = client.get_object(Bucket=bucket, Key=object_key)
    body = asset["Body"]
    try:
        content = body.read(25 * 1024 * 1024 + 1)
    finally:
        body.close()
    if len(content) != size or not hmac.compare_digest(
        hashlib.sha256(content).hexdigest(), expected_sha256.lower()
    ):
        raise ValueError("Diagram asset content does not match the declared SHA-256 checksum")

def import_vag_brand_batch(
    source_key: str, brand_slug: str, brand_name: str, category: str,
    variants: list[dict], vin_configurations: list[dict],
    parts: list[dict], diagrams: list[dict] | None = None,
) -> dict:
    """Import a bounded, provenance-bound VAG brand batch transactionally.

    VINs are fingerprinted immediately and never written in plaintext. Records
    are accepted only from a source explicitly reviewed for storage, commercial
    use and redistribution. Existing source-record IDs are immutable: conflicting
    re-imports fail instead of silently overwriting catalogue identity.
    """
    diagrams = diagrams or []
    key = source_key.strip().lower()
    slug = brand_slug.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,59}", slug):
        raise ValueError("Invalid manufacturer slug")
    if category not in {"passenger", "commercial", "special"}:
        raise ValueError("Invalid manufacturer category")
    if not brand_name.strip():
        raise ValueError("Manufacturer name is required")
    if len(variants) > 500 or len(vin_configurations) > 5000 or len(parts) > 5000 or len(diagrams) > 500:
        raise ValueError("Import batch exceeds the maximum record limit")
    if not variants and not vin_configurations and not parts and not diagrams:
        raise ValueError("Import batch is empty")

    fingerprints = []
    for item in vin_configurations:
        fingerprints.append(vin_fingerprint(item["vin"]))
    ensure_schema()

    with _connect() as conn:
        source = conn.execute("""
            SELECT id,storage_allowed,redistribution_allowed,commercial_use_allowed,
                   reviewed_by,reviewed_at,license_reference,terms_url
            FROM oem_sources WHERE source_key=%s
        """, (key,)).fetchone()
    if not source:
        raise LookupError("Catalogue source not found")
    if not (source["storage_allowed"] and source["redistribution_allowed"]
            and source["commercial_use_allowed"] and source["reviewed_by"]
            and source["reviewed_at"] and source["license_reference"]
            and source["terms_url"]):
        raise PermissionError("Source is not approved for storage, commercial use and redistribution")

    with _connect() as conn:
        job = conn.execute("""
            INSERT INTO oem_import_jobs(source_id,status,started_at)
            VALUES (%s,'running',NOW()) RETURNING id
        """, (source["id"],)).fetchone()
    job_id = job["id"]
    seen = (len(variants) + len(vin_configurations) + len(parts)
            + len(diagrams) + sum(len(item.get("positions", [])) for item in diagrams))
    accepted = 0
    rejected = 0
    try:
        # Validate remote object metadata before opening the data transaction.
        for diagram in diagrams:
            _verify_private_diagram_asset(
                key, diagram["object_key"], diagram["mime_type"], diagram["sha256"]
            )
        with _connect() as conn:
            manufacturer = conn.execute("""
                INSERT INTO oem_manufacturers(slug,name,category)
                VALUES (%s,%s,%s)
                ON CONFLICT(slug) DO NOTHING
                RETURNING id,name,category
            """, (slug, brand_name.strip(), category)).fetchone()
            if not manufacturer:
                manufacturer = conn.execute("""
                    SELECT id,name,category FROM oem_manufacturers WHERE slug=%s
                """, (slug,)).fetchone()
                if not manufacturer or manufacturer["name"] != brand_name.strip() or manufacturer["category"] != category:
                    raise ValueError("Manufacturer slug already exists with conflicting identity")
            manufacturer_id = manufacturer["id"]
            variant_ids: dict[str, int] = {}

            for item in variants:
                record_id = item["record_id"].strip()
                if record_id in variant_ids:
                    raise ValueError("Duplicate variant record_id in import batch")
                values = (
                    manufacturer_id, item["model"].strip(), item.get("generation", "").strip(),
                    item.get("year_from"), item.get("year_to"),
                    item.get("engine_code", "").strip(), item.get("engine_description", "").strip(),
                    item.get("transmission_code", "").strip(), item.get("market", "").strip(),
                    source["id"], record_id,
                )
                existing = conn.execute("""
                    SELECT id,model,generation,year_from,year_to,engine_code,
                           engine_description,transmission_code,market
                    FROM oem_vehicle_variants
                    WHERE manufacturer_id=%s AND source_id=%s AND source_record_id=%s
                """, (manufacturer_id, source["id"], record_id)).fetchone()
                expected = {
                    "model": values[1], "generation": values[2], "year_from": values[3],
                    "year_to": values[4], "engine_code": values[5],
                    "engine_description": values[6], "transmission_code": values[7],
                    "market": values[8],
                }
                if existing:
                    if any(existing[field] != value for field, value in expected.items()):
                        raise ValueError("Conflicting re-import for variant source record")
                    variant_id = existing["id"]
                    rejected += 1
                else:
                    inserted = conn.execute("""
                        INSERT INTO oem_vehicle_variants
                          (manufacturer_id,model,generation,year_from,year_to,
                           engine_code,engine_description,transmission_code,market,
                           source_id,source_record_id,verified)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,TRUE)
                        RETURNING id
                    """, values).fetchone()
                    variant_id = inserted["id"]
                    accepted += 1
                variant_ids[record_id] = variant_id

            for item, fingerprint in zip(vin_configurations, fingerprints):
                variant_id = variant_ids.get(item["variant_record_id"])
                if variant_id is None:
                    found = conn.execute("""
                        SELECT id FROM oem_vehicle_variants
                        WHERE manufacturer_id=%s AND source_id=%s AND source_record_id=%s
                          AND verified
                    """, (manufacturer_id, source["id"], item["variant_record_id"])).fetchone()
                    variant_id = found["id"] if found else None
                if variant_id is None:
                    raise ValueError("VIN configuration references an unknown variant record")
                inserted = conn.execute("""
                    INSERT INTO oem_vin_configurations
                      (vin_sha256,vehicle_variant_id,source_id,source_record_id,verified_at)
                    VALUES (%s,%s,%s,%s,NOW())
                    ON CONFLICT(vin_sha256) DO NOTHING
                    RETURNING id
                """, (fingerprint, variant_id, source["id"], item["record_id"].strip())).fetchone()
                if inserted:
                    accepted += 1
                else:
                    existing = conn.execute("""
                        SELECT vehicle_variant_id,source_id
                        FROM oem_vin_configurations WHERE vin_sha256=%s
                    """, (fingerprint,)).fetchone()
                    if (existing["vehicle_variant_id"] != variant_id
                            or existing["source_id"] != source["id"]):
                        raise ValueError("VIN already maps to a different catalogue identity")
                    rejected += 1

            for item in parts:
                number = item["oem_number"].strip().upper()
                normalized = "".join(ch for ch in number if ch.isalnum())
                if not normalized or len(normalized) > 64:
                    raise ValueError("Invalid OEM number in import batch")
                record_id = item["record_id"].strip()
                inserted = conn.execute("""
                    INSERT INTO oem_parts
                      (manufacturer_id,oem_number,normalized_number,description,
                       source_id,source_record_id,verified)
                    VALUES (%s,%s,%s,%s,%s,%s,TRUE)
                    ON CONFLICT(manufacturer_id,normalized_number,source_id) DO NOTHING
                    RETURNING id
                """, (manufacturer_id, number, normalized,
                      item.get("description", "").strip()[:500],
                      source["id"], record_id)).fetchone()
                if inserted:
                    accepted += 1
                else:
                    existing = conn.execute("""
                        SELECT oem_number,description,source_record_id
                        FROM oem_parts
                        WHERE manufacturer_id=%s AND normalized_number=%s AND source_id=%s
                    """, (manufacturer_id, normalized, source["id"])).fetchone()
                    if (existing["oem_number"] != number
                            or existing["description"] != item.get("description", "").strip()[:500]):
                        raise ValueError("Conflicting re-import for OEM part number")
                    rejected += 1

            for diagram in diagrams:
                source_diagram_id = diagram["source_diagram_id"].strip()
                node_code = diagram["node_code"].strip()
                title = diagram["title"].strip()
                variant_id = variant_ids.get(diagram["variant_record_id"])
                if variant_id is None:
                    found = conn.execute("""
                        SELECT id FROM oem_vehicle_variants
                        WHERE manufacturer_id=%s AND source_id=%s
                          AND source_record_id=%s AND verified
                    """, (manufacturer_id, source["id"], diagram["variant_record_id"])).fetchone()
                    variant_id = found["id"] if found else None
                if variant_id is None:
                    raise ValueError("Diagram references an unknown vehicle variant")
                node_title = diagram["node_title"].strip()
                if not node_title:
                    raise ValueError("Diagram node title is required")
                existing_node = conn.execute("""
                    SELECT node_title FROM oem_diagrams
                    WHERE vehicle_variant_id=%s AND node_code=%s AND verified
                    LIMIT 1
                """, (variant_id, node_code)).fetchone()
                if existing_node and existing_node["node_title"] != node_title:
                    raise ValueError("Conflicting human-readable title for an existing diagram node")
                values = (
                    variant_id, source["id"], node_code, node_title, title,
                    diagram.get("language", "en"), diagram["object_key"],
                    diagram["mime_type"], diagram["sha256"].lower(),
                    source_diagram_id, source["license_reference"],
                )
                inserted = conn.execute("""
                    INSERT INTO oem_diagrams
                      (vehicle_variant_id,source_id,node_code,node_title,title,language,
                       object_key,mime_type,sha256,source_diagram_id,
                       license_reference,verified)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,TRUE)
                    ON CONFLICT(vehicle_variant_id,source_id,source_diagram_id) DO NOTHING
                    RETURNING id
                """, values).fetchone()
                if inserted:
                    diagram_id = inserted["id"]
                    accepted += 1
                else:
                    existing = conn.execute("""
                        SELECT id,node_code,node_title,title,language,object_key,mime_type,sha256
                        FROM oem_diagrams
                        WHERE vehicle_variant_id=%s AND source_id=%s AND source_diagram_id=%s
                    """, (variant_id, source["id"], source_diagram_id)).fetchone()
                    expected = {
                        "node_code": node_code, "node_title": node_title, "title": title,
                        "language": diagram.get("language", "en"),
                        "object_key": diagram["object_key"], "mime_type": diagram["mime_type"],
                        "sha256": diagram["sha256"].lower(),
                    }
                    if not existing or any(existing[field] != value for field, value in expected.items()):
                        raise ValueError("Conflicting re-import for factory diagram")
                    diagram_id = existing["id"]
                    rejected += 1

                for position in diagram.get("positions", []):
                    part_number = position["oem_number"].strip().upper()
                    normalized_part = "".join(ch for ch in part_number if ch.isalnum())
                    part = conn.execute("""
                        SELECT id FROM oem_parts
                        WHERE manufacturer_id=%s AND source_id=%s
                          AND normalized_number=%s AND verified
                    """, (manufacturer_id, source["id"], normalized_part)).fetchone()
                    if not part:
                        raise ValueError("Diagram callout references an OEM part absent from this source")
                    callout = position["callout"].strip()
                    label = position.get("label", "").strip()
                    x_percent = position.get("x_percent")
                    y_percent = position.get("y_percent")
                    position_row = conn.execute("""
                        INSERT INTO oem_diagram_positions
                          (diagram_id,callout,part_id,label,x_percent,y_percent)
                        VALUES (%s,%s,%s,%s,%s,%s)
                        ON CONFLICT(diagram_id,callout,part_id) DO NOTHING
                        RETURNING id
                    """, (diagram_id, callout, part["id"], label, x_percent, y_percent)).fetchone()
                    if position_row:
                        accepted += 1
                    else:
                        existing_position = conn.execute("""
                            SELECT label,x_percent,y_percent FROM oem_diagram_positions
                            WHERE diagram_id=%s AND callout=%s AND part_id=%s
                        """, (diagram_id, callout, part["id"])).fetchone()
                        if (not existing_position or existing_position["label"] != label
                                or existing_position["x_percent"] != x_percent
                                or existing_position["y_percent"] != y_percent):
                            raise ValueError("Conflicting re-import for diagram callout")
                        rejected += 1

            conn.execute("""
                UPDATE oem_import_jobs
                SET status='completed',records_seen=%s,records_accepted=%s,
                    records_rejected=%s,finished_at=NOW()
                WHERE id=%s
            """, (seen, accepted, rejected, job_id))
        return {
            "job_id": job_id, "status": "completed", "records_seen": seen,
            "records_accepted": accepted, "records_rejected": rejected,
            "manufacturer": {"slug": slug, "name": brand_name.strip()},
        }
    except Exception as exc:
        with _connect() as conn:
            conn.execute("""
                UPDATE oem_import_jobs
                SET status='failed',records_seen=%s,records_accepted=%s,
                    records_rejected=%s,error_code=%s,finished_at=NOW()
                WHERE id=%s
            """, (seen, accepted, max(rejected, seen - accepted),
                  type(exc).__name__[:80], job_id))
        raise


def import_job_status(job_id: int) -> dict | None:
    ensure_schema()
    with _connect() as conn:
        row = conn.execute("""
            SELECT j.id,j.status,j.records_seen,j.records_accepted,
                   j.records_rejected,j.error_code,j.started_at,j.finished_at,
                   s.source_key,s.display_name AS source
            FROM oem_import_jobs j JOIN oem_sources s ON s.id=j.source_id
            WHERE j.id=%s
        """, (job_id,)).fetchone()
    return dict(row) if row else None


def list_vehicle_diagrams(vin: str) -> list[dict]:
    """List only verified, licensed diagrams attached to the exact VIN variant."""
    fingerprint = vin_fingerprint(vin)
    ensure_schema()
    with _connect() as conn:
        rows = conn.execute("""
            SELECT d.id,d.node_code,d.node_title,d.title,d.language,d.mime_type,d.sha256,
                   m.name AS manufacturer,vv.model,vv.generation,
                   s.display_name AS source,s.license_reference
            FROM oem_vin_configurations vc
            JOIN oem_sources vin_src ON vin_src.id=vc.source_id
              AND vin_src.storage_allowed AND vin_src.redistribution_allowed
              AND vin_src.commercial_use_allowed AND vin_src.reviewed_at IS NOT NULL
            JOIN oem_vehicle_variants vv ON vv.id=vc.vehicle_variant_id AND vv.verified
            JOIN oem_sources variant_src ON variant_src.id=vv.source_id
              AND variant_src.storage_allowed AND variant_src.redistribution_allowed
              AND variant_src.commercial_use_allowed AND variant_src.reviewed_at IS NOT NULL
            JOIN oem_manufacturers m ON m.id=vv.manufacturer_id AND m.active
            JOIN oem_diagrams d ON d.vehicle_variant_id=vv.id AND d.verified
            JOIN oem_sources s ON s.id=d.source_id
              AND s.storage_allowed AND s.redistribution_allowed
              AND s.commercial_use_allowed AND s.reviewed_at IS NOT NULL
            WHERE vc.vin_sha256=%s
            ORDER BY d.node_code,d.title
        """, (fingerprint,)).fetchall()
    return [dict(row) for row in rows]

def diagram_positions(diagram_id: int) -> list[dict]:
    ensure_schema()
    with _connect() as conn:
        rows = conn.execute("""
            SELECT p.callout,p.label,p.x_percent,p.y_percent,
                   op.oem_number,op.description AS part_description,
                   m.name AS manufacturer,diagram_src.display_name AS source
            FROM oem_diagrams d
            JOIN oem_sources diagram_src ON diagram_src.id=d.source_id
              AND diagram_src.storage_allowed AND diagram_src.redistribution_allowed
              AND diagram_src.commercial_use_allowed AND diagram_src.reviewed_at IS NOT NULL
            JOIN oem_vehicle_variants vv ON vv.id=d.vehicle_variant_id AND vv.verified
            JOIN oem_sources variant_src ON variant_src.id=vv.source_id
              AND variant_src.storage_allowed AND variant_src.redistribution_allowed
              AND variant_src.commercial_use_allowed AND variant_src.reviewed_at IS NOT NULL
            JOIN oem_diagram_positions p ON p.diagram_id=d.id
            JOIN oem_parts op ON op.id=p.part_id AND op.verified
              AND op.manufacturer_id=vv.manufacturer_id
            JOIN oem_sources part_src ON part_src.id=op.source_id
              AND part_src.storage_allowed AND part_src.redistribution_allowed
              AND part_src.commercial_use_allowed AND part_src.reviewed_at IS NOT NULL
            JOIN oem_manufacturers m ON m.id=vv.manufacturer_id AND m.active
            WHERE d.id=%s AND d.verified
            ORDER BY p.callout
        """, (diagram_id,)).fetchall()
    if not rows:
        with _connect() as conn:
            exists = conn.execute("""
                SELECT 1 FROM oem_diagrams d
                JOIN oem_sources s ON s.id=d.source_id
                  AND s.storage_allowed AND s.redistribution_allowed
                  AND s.commercial_use_allowed AND s.reviewed_at IS NOT NULL
                WHERE d.id=%s AND d.verified
            """, (diagram_id,)).fetchone()
        if not exists:
            raise LookupError("Verified and licensed diagram not found")
    return [dict(row) for row in rows]
