# Internal OEM Catalogue Service — Architecture and Delivery Plan

Status: architecture baseline for the AI Manager internal service. This is not a claim that a complete multi-brand dataset exists.

## Product boundary

The OEM catalogue is the shared automotive intelligence core of the platform. It is developed first as an internal service consumed by AI Manager, but its domain model and API boundary must support a standalone commercial Intelligent Catalogue product. It exposes a versioned API to:
- AI Manager customer chat and parts-selection workflow;
- platform administration and licensed-data ingestion;
- future external commercial API consumers, after entitlement, metering, tenant isolation and legal review are implemented.

The service owns vehicle identity references, manufacturer/model variants, OEM part records, diagram metadata, callout positions, source provenance, licence permissions, import jobs and coverage metrics. CRM remains responsible for aftermarket offers, pricing, stock and order handoff.

## Non-negotiable data rules

1. Never fabricate VIN decoding, OEM numbers, diagrams, callouts or fitment.
2. Persist only data for which the source terms explicitly permit storage; redistribute or expose diagram assets only when redistribution rights are explicit.
3. Keep source name, source record identifier, licence reference, verification status and import provenance with every imported record.
4. An unverified record is not eligible for customer-facing search results.
5. Keep customer identifiers and raw chat transcripts out of the catalogue database. VIN lookup persistence uses a keyed HMAC fingerprint, not a raw VIN.
6. A failed or ambiguous lookup must remain failed or ambiguous; never silently fall back to guessed compatibility.

## Existing implementation discovered in the repository

The backend already contains an initial independent OEM storage module at `backend/app/oem_catalog.py` and super-admin routes in `backend/app/main.py`:
- health and coverage summary;
- manufacturer coverage;
- OEM number lookup;
- VIN-to-diagram-position lookup;
- short-lived signed diagram download URLs;
- tables for sources, manufacturers, vehicle variants, VIN fingerprints, diagrams, parts, callout positions, coverage targets and import jobs.

The schema currently expects a separate `OEM_DATABASE_URL`, a private `OEM_VIN_HASH_KEY` (minimum 32 characters), and private S3-compatible diagram storage credentials. This is a foundation, not a populated global catalogue. The existing TradeSoft adapter remains a provider integration; it must not be represented as owned data or copied into permanent storage unless the relevant contract allows it.

## Relationship to AI Manager

The catalogue is not a second copy of the AI Manager and AI Manager is not a second catalogue. Both use one canonical automotive intelligence domain and the same deterministic identity, fitment, OEM and diagram services. The catalogue product exposes those capabilities as data/search APIs. AI Manager adds customer dialogue, AI intent interpretation, shop-specific CRM adapters, pricing/stock, offers, order creation and human handoff. AI interpretation may select tools and explain results but cannot invent or override automotive facts. See `docs/AI_MANAGER_AND_INTELLIGENT_CATALOGUE_ARCHITECTURE.md` for the two-product platform boundary and data ownership model.\n\n## Implemented API slice on the current development branch

The development branch now contains the following versioned API at `/api/oem/v1`:
- `GET /health`, `GET /summary`, `GET /coverage`;
- `POST /vehicles/identify` (verified VIN-to-vehicle identity);
- `POST /vehicles/diagrams` (VIN-specific diagram nodes and diagrams);
- `POST /diagrams/search` (VIN + requested part text + verified callout positions);
- `GET /diagrams/{diagram_id}/positions` (verified callout coordinates and OEM records);
- `GET /parts/{oem_number}` and `GET /diagrams/{diagram_id}/download-url`;
- admin-only `GET/POST /sources`, `PUT /sources/{source_key}/review`, `POST /sources/{source_key}/diagram-upload-url`;
- admin-only `POST /imports/vag` and `GET /imports/{job_id}`.

The private read API accepts either a backend service key (`OEM_SERVICE_API_KEY`, minimum 32 characters, sent as `X-OEM-Service-Key`) or a `super_admin` session. Write operations (source registration, permission review and imports) require a `super_admin` session; a service key cannot approve sources or import data.

A source is registered with all permissions false. An administrator must explicitly record the licence reference, terms URL and reviewer, then approve storage, commercial use and redistribution. All read queries and imports require a completed human review. The VAG importer accepts Volkswagen Group brands only, hashes VINs immediately, keeps raw VINs out of PostgreSQL, imports variants/VIN mappings/OEM parts transactionally, and rejects conflicting re-imports. Diagram assets are uploaded through a short-lived presigned PUT URL issued only to an administrator for a reviewed storage-approved source. Object keys are source-scoped and content-addressed. The importer verifies object existence, allowed image MIME type, 25 MB size limit, declared metadata and the actual downloaded bytes against SHA-256 before transactionally creating a verified diagram. Each callout must resolve to an OEM part from the same manufacturer and approved source. The importer does not upload files itself and never fabricates diagrams or coordinates. Each diagram node carries a source-provided human-readable node title; conflicting labels for the same vehicle node are rejected.

AI Manager's VIN decode and parts/diagram lookup paths can call the same versioned API using `OEM_CATALOG_API_URL` and `OEM_SERVICE_API_KEY`. A confirmed internal match is preferred; if no internal vehicle/diagram data is available or the service is unavailable, the existing TradeSoft provider remains the fallback. Internal diagram selection requires one exact diagram per selected node; ambiguous node matches are returned as ambiguous rather than guessed. Existing TradeSoft behaviour remains intact when internal service configuration is absent.

Automated tests cover API auth, source registration, VAG brand validation, VIN normalization, diagram endpoints and the private AI Manager client. GitHub Actions must pass before the branch is test-ready. No source dataset has been imported and no production/test deployment has been triggered.

## Target architecture

- API: FastAPI module, versioned under `/api/oem/v1`.
- Persistence: PostgreSQL OEM database, separate from analytics/finance data.
- Diagram objects: private S3-compatible object storage; signed URLs with short expiry.
- Ingestion: source-specific adapters and queued import jobs; each adapter enforces rate limits, retries, provenance and licence policy.
- Search: indexed exact OEM number lookup first; VIN fingerprint to verified vehicle variant; then verified diagram and callout lookup.
- Auth: internal service-to-service credentials initially; per-tenant API keys, scopes, quotas, usage metering and revocation before external sale.
- Observability: request IDs, latency, source attribution and safe error codes. Never log raw VINs or secrets.

## Canonical API contract (target)

### Vehicle identification
`POST /api/oem/v1/vehicles/identify`
Request: `{ "identifier": "...", "identifier_type": "vin|frame|serial", "manufacturer_hint": null }`
Response status: `matched | ambiguous | not_found | source_unavailable`; matched results include normalized vehicle attributes, source provenance and verification state. Never return a guessed match.

### Vehicle part groups and diagrams
`GET /api/oem/v1/vehicles/{vehicle_id}/groups`
`GET /api/oem/v1/vehicles/{vehicle_id}/diagrams?group_id=...`
Responses include only verified records from storage-approved sources. Diagram image access is via a short-lived signed URL only when redistribution is permitted.

### Diagram positions and OEM
`GET /api/oem/v1/diagrams/{diagram_id}/positions`
Returns callout, label, OEM number, description and applicability provenance. Position coordinates are optional; do not infer coordinates from a picture.

### OEM number lookup
`GET /api/oem/v1/parts/{oem_number}`
Returns verified source-backed OEM records and documented supersession links only. Analogues, prices and stock remain outside this service and are resolved by the shop CRM.

### Operations
`GET /api/oem/v1/health`
`GET /api/oem/v1/coverage` (admin scope)
`POST /api/oem/v1/import-jobs` (ingestion scope)
`GET /api/oem/v1/import-jobs/{job_id}` (ingestion/admin scope)

## Universal transport model

The schema must support passenger vehicles, light commercial vehicles, heavy trucks, buses, motorcycles, agricultural/construction machinery and stationary/industrial equipment. Identity is not VIN-only: support VIN, chassis/frame, manufacturer serial number and engine/aggregate serial identifiers with explicit identifier type and source.

Manufacturer coverage begins with VAG (Volkswagen, Audi, Škoda, SEAT/CUPRA and VW Commercial Vehicles), then Mercedes-Benz. This is an ingestion priority, not a schema limitation.

## Delivery sequence

1. Audit and harden existing OEM schema/routes and add automated tests for auth, source licensing gates, tenant scope, VIN privacy and fail-closed behaviour.
2. Implement the versioned internal API contract and service-to-service authentication; keep it private to AI Manager.
3. Implement a source registry and ingestion adapter framework. Do not scrape or bulk-copy closed commercial catalogues.
4. Add the first legally usable VAG source set; validate real VIN -> vehicle -> group -> diagram -> callout -> OEM path.
5. Add Mercedes-Benz and expand vehicle classes and manufacturers.
6. Before selling API access: tenant API keys/scopes, per-tenant rate limits, quotas, metering, billing, audit logs, abuse controls, SLA and source licence review.

## Acceptance criteria

- No unlicensed source data or diagram asset is imported or redistributed.
- An ambiguous VIN never resolves to an arbitrary vehicle.
- Every customer-visible OEM result has source provenance and verified status.
- Diagram, callout and part records refer to the same vehicle variant and diagram.
- API tests cover unauthenticated access, wrong scope, cross-tenant access, unavailable database, unapproved source and unverified records.
- The API contract is documented and versioned; CRM price/stock/analogue data are not mixed into OEM truth.
