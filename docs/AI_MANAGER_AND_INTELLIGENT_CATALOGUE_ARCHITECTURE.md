# AI Manager + Intelligent Catalogue — Unified Platform Architecture

Status: product and domain architecture baseline. This document defines boundaries; it does not claim that the catalogue is populated or that the public API is implemented.

## 1. One platform, one automotive intelligence core, two product surfaces

AI Manager and the Intelligent Catalogue are not two unrelated systems and must not maintain duplicate automotive knowledge bases.

They share one automotive intelligence domain:
- vehicle identity resolution (VIN, chassis/frame, manufacturer serial and equipment identifiers);
- normalized manufacturers, models, generations, variants and configurations;
- source-backed OEM parts, supersessions and applicability;
- factory diagrams, callouts and their relationships to parts;
- provenance, verification, licence and redistribution policy;
- deterministic search and matching rules.

The same domain services and canonical data are used by both products. They are exposed through a versioned API and are independent of any particular chat UI or shop CRM.

## 2. Product A — Intelligent Catalogue

The Intelligent Catalogue is the standalone data-and-selection product/API.

It provides:
- vehicle identification and normalized vehicle configuration;
- navigation/search of assemblies and original diagrams;
- diagram callouts linked to verified OEM part records;
- OEM number lookup and documented supersessions;
- verified fitment/applicability with source provenance;
- source/coverage status and API operations.

It does not own a shop's customer conversations, retail prices, stock, aftermarket offers, payment or orders. A third-party CRM can consume the catalogue API and keep its existing sales workflow.

The catalogue may use AI-assisted natural-language query interpretation, synonym mapping, multilingual descriptions and search ranking. AI may help interpret intent, but it must call deterministic catalogue services for identity, fitment, OEM facts and diagram positions. It must never generate missing catalogue facts.

## 3. Product B — AI Manager

AI Manager is the sales and customer-service product built on the same automotive intelligence core. It is not a second automotive catalogue.

It adds:
- customer conversations across web chat and messaging channels;
- language detection, intent understanding and dialogue orchestration;
- VIN capture and vehicle confirmation UX;
- conversational navigation of the catalogue and presentation of exact diagrams/callouts;
- CRM adapters for a shop's prices, stock, analogues and availability;
- quote construction, order creation/handoff and escalation to a human;
- shop tenant settings, staff workflows, analytics and subscription controls.

AI Manager calls the catalogue through its internal API using the same contracts available to external catalogue customers. It must not bypass catalogue rules or maintain a shadow copy of OEM truth.

## 4. Product relationship and deployment boundaries

Logical structure:

```
                 SHARED AUTOMOTIVE INTELLIGENCE CORE
       identity | vehicle graph | OEM | fitment | diagrams
                  provenance | licence | search
                              |
                     Versioned Catalogue API
                       /                 \
                      /                   \
        INTELLIGENT CATALOGUE          AI MANAGER
        standalone API product        sales application
        external CRM clients          chat + AI orchestration
        developer integrations        shop CRM adapters
                                      offers + orders
                      \                   /
                       \                 /
                       Third-party shop CRM
                       (catalogue API only)
```

Implementation can initially live in the existing repository and deployment, but code boundaries must be explicit:
- `automotive_domain` / catalogue application services own automotive facts and deterministic matching;
- `catalogue_api` owns versioned internal and external API contracts, auth scopes and quotas;
- `ai_manager` owns dialogue, tool orchestration and customer-facing workflow;
- `crm_integrations` own shop-specific pricing, stock, analogue and order adapters;
- `platform` owns tenants, subscriptions, metering, audit and administration.

Do not split into microservices merely for appearance. Start as modular services/modules with strict interfaces; split deployment when load, isolation, commercial API demand or team ownership justifies it. The catalogue database and object storage remain logically independent from shop CRM data.

## 5. Data ownership and trust boundaries

| Data | System of record |
|---|---|
| Vehicle identity mappings and normalized configurations | Intelligent Catalogue |
| Verified OEM numbers, supersessions and applicability | Intelligent Catalogue |
| Licensed diagrams and callout positions | Intelligent Catalogue |
| Source provenance, licence and verification state | Intelligent Catalogue |
| Customer profile, conversation and consent | AI Manager / shop CRM as agreed |
| Retail price, stock, aftermarket analogue offers | Shop CRM / inventory provider |
| Quote, cart, order and payment state | Shop CRM / commerce platform |
| API key, tenant entitlement, quota and usage meter | Platform API control plane |

The catalogue must not absorb a shop's private pricing or customer data. AI Manager must not represent a CRM price/stock result as catalogue truth.

## 6. AI safety and deterministic domain rules

AI responsibilities:
- understand free-form customer language and multilingual automotive terminology;
- resolve intent and ask for missing details;
- choose which catalogue/CRM operation to call;
- explain verified results in customer-friendly language;
- guide the customer through exact diagram callouts.

Deterministic service responsibilities:
- validate VIN/frame/serial formats;
- resolve identity only from trusted sources;
- return ambiguity/not-found/source-unavailable explicitly;
- establish vehicle-to-diagram-to-callout-to-part relationships;
- enforce source licence and verification eligibility;
- return OEM number and fitment evidence;
- retrieve price/stock/order state from the relevant CRM.

AI output alone is never evidence of compatibility, a factory diagram, an OEM number, availability or a completed order.

## 7. Commercial model

Two independent subscriptions:
1. Intelligent Catalogue API: plan limits, API keys, scopes, rate limits, usage metering and licensed-data entitlements.
2. AI Manager: shop/seat/channel/workflow tiers, CRM integrations and AI usage controls.

AI Manager consumes catalogue capability internally under a platform entitlement. External catalogue customers can buy API access without buying AI Manager. Shared data does not imply shared customer accounts, CRM records or product billing.

External API sale is gated on source redistribution/commercial rights, tenant isolation, key lifecycle, metering, abuse controls, audit logs, support/SLA and legal review.

## 8. Delivery sequence

1. Preserve and document the shared automotive domain as the single source of automotive truth.
2. Audit and harden the existing OEM database module, source policy, VIN privacy and admin routes.
3. Implement versioned catalogue API and private service-to-service access for AI Manager.
4. Implement catalogue search/selection flow and validate real source-backed VIN -> vehicle -> group -> diagram -> callout -> OEM path.
5. Connect AI Manager dialogue to those same API contracts; add CRM pricing/stock/order adapters separately.
6. Add external API credentials, scopes, quotas, usage metering, billing and tenant isolation.
7. Expand legal data coverage by manufacturer and vehicle class. VAG is the first ingestion priority, Mercedes-Benz follows; the schema remains universal.

## 9. Acceptance criteria

- There is one canonical automotive data model and one set of matching rules.
- AI Manager and external customers call the same catalogue contracts.
- AI Manager has no shadow OEM/fitment/diagram database.
- Catalogue-only customers can use the API without AI Manager or a specific CRM.
- AI Manager can work with different shop CRMs without changing catalogue internals.
- AI interpretation cannot override deterministic catalogue outcomes.
- Unverified or unlicensed data is not exposed.
- Customer, CRM, price, stock and order data are isolated from catalogue records.
- API and product entitlements are independently configurable and auditable.
