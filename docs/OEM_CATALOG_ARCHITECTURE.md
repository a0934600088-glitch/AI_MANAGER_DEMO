# Independent OEM catalogue architecture

## Release 2.4.41 foundation

The OEM catalogue is an independent data domain. It does not use the existing partner server or reuse the operational analytics database.

### Components
- Dedicated PostgreSQL service: manufacturer registry, vehicle variants, VIN fingerprints, verified OEM numbers, diagram metadata, callout-to-part relations, source licence records, coverage targets and import audit.
- Private S3-compatible object storage: original diagram files and thumbnails. Objects are private; never expose bucket credentials or public bucket ACLs.
- Existing FastAPI service: authenticated admin API and deterministic catalogue lookup. Database connection uses `OEM_DATABASE_URL`, separate from `DATABASE_URL`.
- Existing admin panel: super-admin only; coverage values are shown only when there is a verified numerator and an explicitly reviewed target denominator.

### VIN -> diagram -> OEM workflow
1. Validate VIN syntax and resolve the vehicle against an authorized source.
2. Resolve a canonical vehicle variant. Store only a keyed HMAC-SHA-256 VIN fingerprint for deduplication; the key is a Railway-managed secret. Do not persist raw VIN or customer chat data in the OEM database.
3. Find diagrams for that exact variant, not merely make/model/year.
4. Require a verified diagram asset, source provenance, and explicit storage permission.
5. Link diagram callouts to verified OE part records.
6. Return the selected OE number and provenance to the store CRM. Analogue/cross-reference lookup remains in the store CRM.

### Security controls
- Separate DB service and separate DB credential from analytics/auth data.
- Railway private networking; do not expose the OEM database publicly.
- S3 bucket private, access only from backend; signed URLs are short-lived.
- No VINs, chat text, phone numbers, API keys or DB connection strings in logs.
- Admin routes require authenticated `super_admin`.
- No automatic mirroring, scraping or bulk export from third-party catalogs.
- Every source must have a reviewed licence record. Storage/redistribution flags default to false.
- A diagram cannot be served unless its source allows storage and the diagram/part/position are verified.
- Backups and restore drills are required before production catalogue ingestion.

### Coverage math
No fabricated percentages. A percentage is returned only when a reviewed coverage target exists for that manufacturer and metric. The target record stores its basis and review timestamp. Without a target, UI must display “— / нет базы для расчёта”.

### Not enabled until configured
The runtime requires `OEM_DATABASE_URL` for database operations and `OEM_VIN_HASH_KEY` (32+ random characters) for keyed VIN fingerprints and `OEM_S3_ENDPOINT_URL`, `OEM_S3_BUCKET`, `OEM_S3_ACCESS_KEY_ID`, `OEM_S3_SECRET_ACCESS_KEY` for object storage. Secrets must be generated/managed in Railway, never committed to Git. The TradeSoft API licence must explicitly permit the intended persistence and storage before any of its payloads are imported.

### Current limitations
This release provides the data model and read/query foundation. It does not claim to contain a global OEM dataset, actual factory diagrams, a licensed bulk import, or complete VIN coverage. Those require source agreements and data ingestion.
