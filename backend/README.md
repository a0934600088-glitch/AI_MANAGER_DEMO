# AI Manager — v2.4.43

FastAPI backend for the AI Manager test release. The provider chain is the internal verified Intelligent Catalogue first, SoloCatalog OEM API second when configured, and TradeSoft as the optional fallback. All provider credentials remain server-side.

## Active provider

- **SoloCatalog OEM API** — optional VIN decoding, VIN-scoped figures, OEM lookup and authenticated diagram image delivery. Requires `SOLOCATALOG_ENABLED=true` and `SOLOCATALOG_API_KEY`; the provider currently documents 100 one-time free API requests per account.
- **TradeSoft OEM Parts.Catalogs** — optional VIN/FRAME lookup, vehicle-specific catalogue schemas, group navigation and OEM parts/diagram data.
- **NHTSA vPIC / Wenmar Open** — VIN/specification-only sources; neither supplies factory EPC diagrams and neither is treated as an OEM parts provider.
- **Parts-Info** — not called by this backend.

## TradeSoft REST API

Base URL: `https://api.parts-catalogs.com/v1`

Authentication: raw API key in the `Authorization` header (no `Bearer` prefix).

Documented flow:
1. `GET /car/info?q={VIN}` returns vehicle candidates with `catalogId`, `carId`, `criteria` and any parameters included in CarInfo.
2. For one unambiguous match, `GET /catalogs/{catalogId}/cars2/{carId}?criteria={criteria}` retrieves the detailed selected vehicle record and its parameter collection.
3. The backend preserves both raw responses and normalizes named parameter/value rows into the stable `vehicle_attributes` contract used by the customer card.
4. `GET /catalogs/{catalogId}/groups2/` navigates vehicle-specific catalogue groups.
5. `GET /catalogs/{catalogId}/schemas` returns vehicle schemas and can be filtered by `partName`.
6. `GET /catalogs/{catalogId}/parts2` retrieves OE parts, diagram image and callout positions for a selected `groupId`.

The backend preserves the provider's `catalogId`, `carId` and `criteria` values. If the detailed Car2 request is unavailable, the base VIN identity remains available and the response marks `vehicle_details_status=unavailable`; no missing characteristics are fabricated. The enriched VIN result is cached in process memory for 24 hours.

## API routes

- `GET /health` — backend process health and active provider state; does not prove upstream reachability.
- `GET /api/catalog/v1/providers` — configured provider state.
- `POST /api/catalog/v1/vehicles/decode` — internal catalogue first, then SoloCatalog when explicitly enabled and keyed, then TradeSoft. SoloCatalog results are accepted only when the response echoes the exact requested VIN and includes a catalogue region and group code.
- `POST /api/catalog/v1/lookup` — `groups`, `diagrams`, `parts` and `models` requests. SoloCatalog diagram listing follows the VIN response's `figuresUrl`; opening a selected figure follows its catalogue `figureUrl` (or the documented VIN-scoped figure route) and never substitutes a model-only drawing. Authenticated image delivery is proxied through `/api/catalog/v1/solocatalog/image`. For `parts`, send `group_id` after selecting a VIN-scoped figure to retrieve that exact figure's OE part rows and callouts; without `group_id`, `q` searches parts for the VIN.
- `GET /api/admin/traces` — recent provider request trace; requires a valid bearer session for the `super_admin` role.
- `GET /docs` — interactive API documentation.

## Request examples

```json
POST /api/catalog/v1/vehicles/decode
{"vin":"WVWZZZAUZJP594600","lang":"ru"}
```

```json
POST /api/catalog/v1/lookup
{"mode":"groups","vin":"WVWZZZAUZJP594600","lang":"ru"}
```

```json
POST /api/catalog/v1/lookup
{"mode":"diagrams","vin":"WVWZZZAUZJP594600","lang":"ru"}
```

```json
POST /api/catalog/v1/lookup
{"mode":"parts","vin":"WVWZZZAUZJP594600","q":"brake pads","lang":"en"}
```

```json
POST /api/catalog/v1/lookup
{"mode":"parts","vin":"WVWZZZAUZJP594600","group_id":"<selected-group-id>","lang":"ru"}
```

## Internal Intelligent Catalogue service

A separate internal OEM database is available under `/api/oem/v1`. It is independent of the existing TradeSoft provider and must not be confused with TradeSoft's licensed live API.

- `OEM_DATABASE_URL` — dedicated PostgreSQL database for owned/licensed catalogue records.
- `OEM_VIN_HASH_KEY` — private HMAC key, minimum 32 characters; raw VINs are not stored.
- `OEM_SERVICE_API_KEY` — private backend-to-backend key, minimum 32 characters, sent as `X-OEM-Service-Key` for read-only catalogue calls.
- `OEM_CATALOG_API_URL` — internal catalogue API base URL used by the AI Manager VIN decoder. If unset, AI Manager continues using the existing TradeSoft path.
- `OEM_S3_ENDPOINT_URL`, `OEM_S3_BUCKET`, `OEM_S3_ACCESS_KEY_ID`, `OEM_S3_SECRET_ACCESS_KEY` — private diagram object storage.

The internal API provides verified VIN identification, VIN-specific diagram listing, diagram callout positions, OEM number lookup and short-lived licensed diagram URLs. Source registration, source-rights review and VAG import are super-admin-only; the service key cannot perform write operations. A source must be explicitly reviewed for storage, commercial use and redistribution before its records are imported or returned by customer-facing search.

The VAG importer accepts vehicle variants, hashed VIN mappings, OEM parts, diagram manifests and callout coordinates. Diagram files can be uploaded to private S3-compatible storage using the admin-only `/sources/{source_key}/diagram-upload-url` endpoint. The presigned URL expires after five minutes, uses a source-scoped content-addressed key, and requires content type, content length and SHA-256 headers. The importer verifies object existence, MIME type, size and actual file bytes against SHA-256 before accepting them. Callouts must reference an OEM part from the same brand and source. Do not populate the database with scraped or unlicensed TradeSoft catalogue content. The internal database remains empty until a permitted source feed and its licence scope have been reviewed.

AI Manager checks the internal catalogue first when `OEM_CATALOG_API_URL` and `OEM_SERVICE_API_KEY` are configured. Verified VIN identity, diagram/group selection and OEM callout lookup can use the internal API. If the internal catalogue has no verified vehicle or diagram data, SoloCatalog is tried when `SOLOCATALOG_API_KEY` is configured; TradeSoft is the final optional fallback. SoloCatalog is accessed through its documented API only: the backend does not scrape or bulk-copy its records. No customer-facing deployment has been made from this development branch.

## Environment

- `SOLOCATALOG_API_KEY` — optional SoloCatalog API key, stored only in Railway service variables; the documented free trial is 100 total requests and does not renew.
- `TRADESOFT_API_TOKEN` — optional TradeSoft API key, set only in Railway service variables.
- `TRADESOFT_ENABLED=true` — enables the TradeSoft fallback.
- `CATALOG_TIMEOUT_SECONDS=25` — upstream timeout.
- `CORS_ORIGINS` — allowed browser origins.

The Parts-Info key is not read by this backend and is not used for catalogue lookup.

## Verification limits

A successful health check confirms only that the FastAPI process is running. A successful provider request is required to prove the API key, network access, trial entitlement and VIN coverage. OEM fitment must come from the selected provider's returned catalogue data; the LLM is not an authority for compatibility, price, stock or order creation.


## Security configuration

- `ADMIN_USERNAME` / `ADMIN_PASSWORD` — server-side bootstrap credentials for the first platform administrator. The password is hashed before storage.
- `ADMIN_API_TOKEN` — retained only for a legacy helper; the current trace route uses bearer-session authorization.
- `CORS_ORIGINS` — comma-separated exact origins. Set `TENANT_CORS_ENABLED=true` only when tenant widgets must run on external shop domains; tenant-key requests are separately checked against the configured domain allowlist. Wildcard entries are ignored; when unset, the backend uses the published GitHub Pages origin, the Railway origin, and local development origins.
- Diagnostic traces mask VIN values, including VINs embedded in free-text details. Do not add raw customer identifiers to trace messages.
- The browser's diagnostic panel cannot read protected traces without an authenticated admin client. This is intentional; public customer traffic must not receive operator diagnostics.


## Tenant data attribution and public widget identity (v2.4.29)

- Every tenant receives a random public widget key; only its SHA-256 digest is stored.
- Customer widget requests send `X-Tenant-Key`. The API resolves the tenant server-side and verifies that the HTTPS `Origin` host is in that tenant's allowed-domain list.
- Analytics events, request telemetry, VIN decode telemetry and OEM lookup telemetry are written with the resolved tenant ID. The browser cannot choose a tenant ID.
- Store administrators can rotate the public key and update their own store's allowed domains; platform administrators can configure any store.
- The widget accepts `window.AI_MANAGER_TENANT_KEY` before its main script executes. For external store domains, set `TENANT_CORS_ENABLED=true` on the backend; actual requests are still checked against the tenant's configured domain.
- Existing events with `tenant_id='default'` remain in the legacy demo scope; they are not reassigned to a new store.
- This release does not yet contain a durable customer profile/transcript store. Conversation reporting is based on tenant-scoped analytics events only. Do not interpret this as complete CRM history isolation.



## Authentication and authorization

- Bearer sessions are database-backed, opaque, expire after seven days, and are revocable.
- Roles are `super_admin`, `shop_admin`, `manager`, and `observer`.
- Tenant staff are bound to one tenant in the database. Shop administrators can manage staff only in their own shop and cannot create another shop administrator. Managers and observers cannot manage staff or platform tenants.
- Analytics and conversation summaries always query using the server-derived tenant scope for shop users. The super administrator's legacy overview remains scoped to the legacy `default` demo data.

## OEM diagram identity safeguard (v2.4.29)

When a part-name search returns a selected original schema, the adapter verifies that the `parts2` diagram image is the same image. If TradeSoft returns a complete but different diagram, the adapter maps the selected schema image to a VIN-specific `groups2` leaf and accepts only a matching complete `parts2` response. If no exact match exists, the lookup fails closed instead of presenting a different diagram.

## VIN group-tree fallback (v2.4.29)

When the likely category root does not contain the selected schema image, the adapter searches the remaining VIN-specific group roots. Provider `hasParts` metadata is treated as advisory; a candidate is accepted only if its `parts2` response is complete and the returned image exactly matches the selected schema.

## TradeSoft subgroup metadata fallback (v2.4.29)

A missing `hasSubgroups` flag is treated as unknown rather than false. The adapter continues bounded VIN-specific traversal and logs a bounded diagnostic summary when no exact schema image can be mapped. The final acceptance rule remains unchanged: the `parts2` image must match the selected schema and include positions and OE parts.

## Release limitations

- PostgreSQL integration tests run in CI against an ephemeral PostgreSQL 16 service and verify two-tenant event/conversation isolation plus tenant-key/domain binding.
- Production migration rehearsal, backup/restore validation and post-deployment smoke tests have not yet been performed.
- Session rate limiting, lockout, invitation email flow, durable customer profiles and full chat transcripts are not implemented.
- This release isolates existing analytics and request telemetry; it is not a complete CRM/customer-history implementation.
