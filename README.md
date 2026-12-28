# AI_MANAGER_DEMO — AI Manager 2.4.45

Live test release: FastAPI serves the customer messenger and exposes the OEM catalogue integration. The separate `admin.html` page provides a protected administrator analytics console.

## Administrator console
- Open `/admin.html` on the published site.
- The page uses server-verified HTTP Basic credentials; it does not store the password in browser storage.
- Configure `ADMIN_USERNAME` and `ADMIN_PASSWORD` as server environment variables. Do not commit real credentials or send passwords in chat.
- Legacy fallback remains available when those variables are not set: username `admin` and the existing server-side `ADMIN_API_TOKEN` as password.
- The console separates overview, client sessions, VIN activity, parts demand, CRM/store analytics, sales, AI performance and integrations.
- CRM sales metrics remain explicitly unavailable until a real CRM/e-commerce connector sends verified events. No sales figures are fabricated.

## Tenant-aware customer widget

Each shop is provisioned with its own public tenant key and HTTPS domain allowlist. Set `window.AI_MANAGER_TENANT_KEY = '...'` before the widget application script loads. Customer analytics and catalogue request telemetry are assigned to the tenant on the server. The public key is an identifier for public event attribution, not an authentication credential for private APIs. Set `TENANT_CORS_ENABLED=true` on the API service when the widget is embedded on external HTTPS shop domains.

## Catalogue integration
- **SoloCatalog OEM API** — configured VIN-specific provider for vehicle identification, factory diagrams, OE numbers and callout positions. It is enabled only when SOLOCATALOG_ENABLED=true and a valid server-side SOLOCATALOG_API_KEY is present in the backend environment.
- **TradeSoft OEM Parts.Catalogs** — optional secondary provider, enabled only when TRADESOFT_ENABLED=true and a valid server-side TRADESOFT_API_TOKEN is present in the backend environment.
- Provider configuration is exposed to the administrator console through `/api/catalog/v1/providers`; an enabled flag means configured, not that a live catalogue request has succeeded.
- **Parts-Info** — its key is not used by this backend; store assortment, prices and stock remain a separate CRM responsibility.

## Vehicle identification
1. VIN is resolved by TradeSoft /car/info.
2. For one unambiguous vehicle, the backend requests the detailed vehicle record from /catalogs/{catalogId}/cars2/{carId} with the returned criteria.
3. The original parameter payload is preserved and normalized into the stable customer vehicle-card fields.
4. Missing parameters remain missing; the application does not infer engine, power, body or fitment.

## Run and deploy
The backend serves the messenger at / and API docs at /docs. Provider and administrator credentials must be stored as server environment variables and must never be committed to Git or placed in browser code.

## Brake-system catalogue selection (2.4.35)
- A generic brake-pad request first returns a list of brake-system choices, not an automatically opened diagram.
- TradeSoft schema labels and the selected VIN catalogue ancestry are used to classify front disc brakes, rear disc brakes, drum brakes and parking-brake shoes separately.
- Parking-brake classification has precedence over generic drum/rear labels so drum-in-hat handbrake shoes are not merged into rear service-brake shoes.
- The customer chooses one listed schema; only then does the backend request the corresponding VIN-specific parts2 payload and original diagram. OE numbers and callout positions remain sourced from TradeSoft.
- Unknown or ambiguous categories are withheld rather than guessed. No CRM stock, price or fitment is fabricated.

## Simple brake diagram cards (2.4.36)
- Brake search displays at most one customer-facing card per confirmed brake category.
- Internal TradeSoft subgroup labels and numbered schema variants are not exposed.
- Each card shows the original VIN-specific diagram thumbnail, a plain-language title and a short explanation.
- Clicking anywhere on the card opens the selected original diagram and its OE callout positions.
- When TradeSoft returns several technical subgroups for one category, the UI chooses one candidate using query relevance and available part-name detail, with deterministic provider ordering as tie-breaker.


## Universal part-name search (2.4.37)
- Customer part names are normalized and expanded through a multilingual automotive terminology glossary (Russian, Ukrainian and English), including colloquial names, word-order variants and common spelling forms.
- Search alternatives are sent independently to TradeSoft `groups-suggest` and `schemas`; the original customer wording is retained as the first query.
- Engine, transmission, suspension, steering and other non-brake diagrams are never forced into front/rear brake classification.
- When TradeSoft returns multiple VIN-specific non-brake diagrams, the customer sees the provider-confirmed node labels, catalogue paths and original thumbnails and chooses the relevant diagram. No arbitrary first-result selection is made.
- Brake-only front/rear/drum/parking classification remains isolated to brake searches.
- The terminology engine distinguishes engine pistons, piston rings, brake-caliper pistons and parking-brake shoes; it does not treat these as interchangeable parts.
- Expanded query length is bounded and the backend trace records the bounded part query for troubleshooting. Compatibility, OE numbers, stock and prices continue to come only from authoritative catalogue/CRM sources.


## AI Manager 2.4.45 — administrator and mobile catalogue controls
- The administrator integrations view reports the configured OEM providers from the live provider endpoint, including SoloCatalog.
- The customer messenger exposes a compact OEM shortcut in the mobile header; it requires a confirmed VIN and then focuses the part request input.
- Super administrators can reset the `default` demo tenant's persisted analytics events and in-memory backend traces. Finance, users, tenants, OEM catalogue records, credentials and other tenant analytics are preserved.


## Local-first development

The supported development environment is now Docker Compose: FastAPI, the customer messenger, administrator panel, two PostgreSQL databases and local S3-compatible diagram storage run on the developer's computer. Railway is not required. See [LOCAL_DEVELOPMENT.md](LOCAL_DEVELOPMENT.md) for setup, start/stop commands and provider-neutral deployment configuration.
