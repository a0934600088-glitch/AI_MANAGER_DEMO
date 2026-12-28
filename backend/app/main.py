import asyncio
import os
import re
import secrets
from collections import deque
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials, HTTPAuthorizationCredentials, HTTPBearer
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.language import translate_texts, language_catalog
from app.providers.tradesoft_parts_catalogs import TradesoftPartsCatalogsAdapter, TradesoftError
from app.providers.solocatalog import SoloCatalogAdapter, SoloCatalogError
from app import auth, finance, oem_catalog, oem_client
from app.oem_api import router as oem_api_router

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
WEB_ROOT = os.path.abspath(os.path.join(ROOT, ".."))
with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as version_file:
    APP_VERSION = version_file.read().strip()
if not APP_VERSION:
    raise RuntimeError("backend/VERSION must contain the release version")
TIMEOUT_SECONDS = float(os.getenv("CATALOG_TIMEOUT_SECONDS", "25"))
TRADESOFT_API_TOKEN = os.getenv("TRADESOFT_API_TOKEN", "").strip()
TRADESOFT_ENABLED = os.getenv("TRADESOFT_ENABLED", "false").strip().lower() == "true" and bool(TRADESOFT_API_TOKEN)
ADMIN_API_TOKEN = os.getenv("ADMIN_API_TOKEN", "").strip()
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
admin_auth = HTTPBasic(auto_error=False)
bearer_auth = HTTPBearer(auto_error=False)
TRADESOFT_ADAPTER = TradesoftPartsCatalogsAdapter(TRADESOFT_API_TOKEN, timeout_seconds=TIMEOUT_SECONDS) if TRADESOFT_ENABLED else None
SOLOCATALOG_ADAPTER = SoloCatalogAdapter.from_environment()
app = FastAPI(
    title="AI Manager Catalog API",
    version=APP_VERSION,
    description="OEM catalogue search through TradeSoft Parts.Catalogs.",
)
app.include_router(oem_api_router)

_configured_origins = os.getenv("CORS_ORIGINS", "")
allowed_origins = [
    item.strip().rstrip("/")
    for item in _configured_origins.split(",")
    if item.strip() and item.strip() != "*"
]
if not allowed_origins:
    allowed_origins = [
        "https://a0934600088-glitch.github.io",
        "https://ai-manager-api-production.up.railway.app",
        "http://localhost:5500",
        "http://127.0.0.1:5500",
    ]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Request-ID", "X-Admin-Token", "Authorization", "X-Conversation-ID", "X-Tenant-Key"],
    allow_origin_regex=r"https://[A-Za-z0-9.-]+" if os.getenv("TENANT_CORS_ENABLED", "false").lower() == "true" else None,
)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=256)

class FinanceTransactionRequest(BaseModel):
    kind: Literal["income", "expense"]
    category: str = Field(min_length=1, max_length=80)
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    currency: Literal["UAH", "USD", "EUR"] = "UAH"
    occurred_on: date
    description: str = Field(default="", max_length=500)
    counterparty: str = Field(default="", max_length=160)
    payment_method: str = Field(default="", max_length=80)
    is_recurring: bool = False
    recurrence: Literal["none", "monthly", "annually"] = "none"


class FinanceBudgetRequest(BaseModel):
    month: date
    category: str = Field(min_length=1, max_length=80)
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    currency: Literal["UAH", "USD", "EUR"] = "UAH"


class TenantCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=2, max_length=80, pattern="^[a-z0-9][a-z0-9-]*$")
    domains: list[str] = Field(min_length=1, max_length=10)


class TenantPublicConfigRequest(BaseModel):
    domains: list[str] = Field(min_length=1, max_length=10)

class TenantUserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=120)
    display_name: str = Field(default="", max_length=160)
    password: str = Field(min_length=12, max_length=256)
    role: Literal["shop_admin", "manager", "observer"] = "manager"

async def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(bearer_auth)):
    token = credentials.credentials if credentials else None
    return await asyncio.to_thread(auth.authenticate, token)

class DecodeRequest(BaseModel):
    vin: str = Field(min_length=5, max_length=40)
    lang: Literal["en", "uk", "az", "ru"] = "ru"


class LookupRequest(BaseModel):
    mode: Literal["parts", "diagrams", "diagram", "groups", "models"] = "parts"
    vin: str | None = Field(default=None, min_length=5, max_length=40)
    brand: str | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=200)
    diagram: str | None = Field(default=None, max_length=200)
    q: str | None = Field(default=None, max_length=600)
    group_id: str | int | None = None
    lang: Literal["en", "uk", "az", "ru"] = "ru"


class AnalyticsEventRequest(BaseModel):
    event_type: str = Field(min_length=2, max_length=80)
    conversation_id: str | None = Field(default=None, max_length=100)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ConversationMessageRequest(BaseModel):
    conversation_id: str | None = Field(default=None, max_length=100)
    role: Literal["user", "assistant", "system"]
    content: str = Field(min_length=1, max_length=12000)


class TranslationRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=30)
    source: str = Field(default="auto", min_length=2, max_length=8)
    target: str = Field(min_length=2, max_length=8)
    domain: Literal["general", "automotive"] = "general"


from app import analytics

@app.middleware("http")
async def analytics_request_middleware(request, call_next):
    started = asyncio.get_running_loop().time()
    request.state.tenant_id = "default"
    tenant_key = request.headers.get("X-Tenant-Key")
    if tenant_key:
        try:
            request.state.tenant_id = await asyncio.to_thread(
                auth.resolve_public_tenant, tenant_key, request.headers.get("Origin")
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/") and not path.startswith("/api/admin/") and path != "/api/analytics/events":
        duration_ms = (asyncio.get_running_loop().time() - started) * 1000
        event_type = "vin_decode" if path.endswith("/vehicles/decode") else ("parts_lookup" if path.endswith("/lookup") else "http_request")
        provider = "tradesoft_parts_catalogs" if path.startswith("/api/catalog/") else "backend"
        try:
            await asyncio.to_thread(
                analytics.record_event, event_type,
                tenant_id=getattr(request.state, "tenant_id", "default"),
                conversation_id=request.headers.get("X-Conversation-ID"),
                route=path, method=request.method, status_code=response.status_code,
                duration_ms=duration_ms, metadata={"provider": provider},
            )
        except Exception:
            # Analytics must never take down the customer chat.
            pass
    return response


TRACE_EVENTS = deque(maxlen=250)
_VIN_PATTERN = re.compile(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])", re.IGNORECASE)


def _mask_trace_value(value: Any) -> Any:
    """Remove complete VINs from diagnostics while retaining the final four characters."""
    if isinstance(value, dict):
        masked = {}
        for key, item in value.items():
            if str(key).lower() in {"vin", "identifier"} and isinstance(item, str) and len(item.strip()) == 17:
                normalized = item.strip()
                masked[key] = "*" * 13 + normalized[-4:]
            else:
                masked[key] = _mask_trace_value(item)
        return masked
    if isinstance(value, (list, tuple)):
        return [_mask_trace_value(item) for item in value]
    if isinstance(value, str):
        return _VIN_PATTERN.sub(lambda match: "*" * 13 + match.group(0)[-4:], value)
    return value


def trace(stage: str, provider: str, status: str, message: str, details: Any = None):
    TRACE_EVENTS.appendleft({
        "time": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "provider": provider,
        "status": status,
        "message": _mask_trace_value(message),
        "details": _mask_trace_value(details),
    })


def _provider_result(provider: str, status: str, data: Any = None, error: str | None = None):
    result = {"provider": provider, "status": status}
    if data is not None:
        result["data"] = data
    if error:
        result["error"] = error
    return result


def _require_tradesoft():
    if not TRADESOFT_ADAPTER:
        raise HTTPException(status_code=503, detail={
            "provider": "tradesoft_parts_catalogs",
            "status": "not_configured",
            "message": "OEM Parts.Catalogs is not enabled. Configure TRADESOFT_API_TOKEN and TRADESOFT_ENABLED=true on the backend.",
        })
    return TRADESOFT_ADAPTER


@app.get("/")
async def home():
    index = os.path.join(WEB_ROOT, "index.html")
    if os.path.exists(index):
        return FileResponse(index)
    return {"name": "AI Manager Catalog API", "version": APP_VERSION, "docs": "/docs"}

@app.get("/admin.html")
async def admin_page():
    page = os.path.join(WEB_ROOT, "admin.html")
    if not os.path.isfile(page):
        raise HTTPException(status_code=404, detail="Administrator interface is not installed")
    return FileResponse(page)


@app.get("/ui-language.js")
async def ui_language_script():
    return FileResponse(os.path.join(WEB_ROOT, "ui-language.js"), media_type="application/javascript")


@app.get("/automotive-language.js")
async def automotive_language_script():
    return FileResponse(os.path.join(WEB_ROOT, "automotive-language.js"), media_type="application/javascript")


@app.get("/runtime-config.js")
async def runtime_config_script():
    return FileResponse(os.path.join(WEB_ROOT, "runtime-config.js"), media_type="application/javascript")


@app.on_event("startup")
async def verify_analytics_database_on_startup():
    result = await asyncio.to_thread(analytics.database_health)
    # Emit only the status and exception class; never log DATABASE_URL or connection details.
    print(f"AI_MANAGER_ANALYTICS_DATABASE={result.get('status')} ERROR_TYPE={result.get('error_type', 'none')}")


@app.get("/health")
async def health():
    database = await asyncio.to_thread(analytics.database_health)
    return {
        "status": "ok",
        "version": APP_VERSION,
        "analytics_database": database,
        "providers": [
            {"id": "solocatalog", "type": "oem_parts_catalog", "enabled": SOLOCATALOG_ADAPTER is not None},
            {"id": "tradesoft_parts_catalogs", "type": "oem_parts_catalog", "enabled": TRADESOFT_ENABLED},
        ],
    }

@app.get("/api/admin/oem/health")
async def admin_oem_health(user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    database = await asyncio.to_thread(oem_catalog.database_health)
    return {
        "database": database,
        "diagram_storage_configured": oem_catalog.diagram_storage_configured(),
        "source_policy": "explicit licence approval required",
    }


@app.get("/api/admin/oem/summary")
async def admin_oem_summary(user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    health = await asyncio.to_thread(oem_catalog.database_health)
    if health.get("status") != "connected":
        raise HTTPException(status_code=503, detail="Independent OEM database is not configured or unavailable.")
    return await asyncio.to_thread(oem_catalog.summary)


@app.get("/api/admin/oem/diagrams/{diagram_id}/download-url")
async def admin_oem_diagram_download_url(diagram_id: int, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    try:
        url = await asyncio.to_thread(oem_catalog.diagram_download_url, diagram_id)
        return {"url": url, "expires_in_seconds": 300}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Private diagram storage is unavailable.") from exc


@app.get("/api/admin/oem/manufacturers")
async def admin_oem_manufacturers(user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    health = await asyncio.to_thread(oem_catalog.database_health)
    if health.get("status") != "connected":
        raise HTTPException(status_code=503, detail="Independent OEM database is not configured or unavailable.")
    return {"manufacturers": await asyncio.to_thread(oem_catalog.manufacturer_coverage)}


@app.post("/api/auth/login")
async def auth_login(payload: LoginRequest):
    return await asyncio.to_thread(auth.login, payload.username, payload.password)

@app.get("/api/auth/me")
async def auth_me(user: dict = Depends(current_user)):
    return {"user": user}

@app.post("/api/auth/logout")
async def auth_logout(credentials: HTTPAuthorizationCredentials | None = Depends(bearer_auth)):
    token = credentials.credentials if credentials else None
    await asyncio.to_thread(auth.revoke, token)
    return {"status": "signed_out"}

@app.get("/api/admin/tenants")
async def admin_list_tenants(user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    tenants = await asyncio.to_thread(auth.list_tenants)
    return {"tenants": tenants}

@app.get("/api/admin/tenants/{tenant_id}/users")
async def admin_list_tenant_users(tenant_id: int, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin", "shop_admin")
    if user["role"] == "shop_admin" and user["tenant_id"] != tenant_id:
        raise HTTPException(status_code=403, detail="Нет доступа к сотрудникам другого магазина")
    users = await asyncio.to_thread(auth.list_users, tenant_id)
    return {"users": users}

@app.post("/api/admin/tenants")
async def admin_create_tenant(payload: TenantCreateRequest, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    try:
        tenant = await asyncio.to_thread(auth.create_tenant, payload.name, payload.slug, payload.domains)
        return {"tenant": tenant}
    except Exception as exc:
        if "unique" in str(exc).lower():
            raise HTTPException(status_code=409, detail="Магазин с таким идентификатором уже существует") from exc
        raise

@app.post("/api/admin/tenants/{tenant_id}/public-config")
async def admin_update_tenant_public_config(tenant_id: int, payload: TenantPublicConfigRequest, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin", "shop_admin")
    if user["role"] == "shop_admin" and user["tenant_id"] != tenant_id:
        raise HTTPException(status_code=403, detail="Нельзя менять настройки другого магазина")
    result = await asyncio.to_thread(auth.update_tenant_public_config, tenant_id, payload.domains, True)
    return {"tenant": result, "key_notice": "Сохраните public_key: он показывается только при создании или ротации."}


@app.post("/api/admin/tenants/{tenant_id}/users")
async def admin_create_tenant_user(tenant_id: int, payload: TenantUserCreateRequest, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin", "shop_admin")
    if user["role"] == "shop_admin" and user["tenant_id"] != tenant_id:
        raise HTTPException(status_code=403, detail="Нельзя управлять сотрудниками другого магазина")
    if user["role"] == "shop_admin" and payload.role == "shop_admin":
        raise HTTPException(status_code=403, detail="Администратор магазина не может создавать других администраторов магазина")
    created = await asyncio.to_thread(auth.create_user, tenant_id, payload.username, payload.display_name, payload.password, payload.role)
    return {"user": created}

@app.get("/api/language/v1/languages")
async def language_languages():
    return await asyncio.to_thread(language_catalog)


@app.post("/api/language/v1/translate")
async def language_translate(payload: TranslationRequest):
    try:
        translations = await asyncio.to_thread(
            translate_texts, payload.texts, payload.source.lower(),
            payload.target.lower(), payload.domain
        )
        return {
            "status": "success", "engine": "argos_translate",
            "domain": payload.domain, "source": payload.source.lower(),
            "target": payload.target.lower(), "translations": translations,
            "note": "Open-source general translation with protected automotive terminology and identifiers."
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        trace("Language translation", "argos_translate", "unavailable", str(exc)[:300],
              {"target": payload.target, "domain": payload.domain})
        raise HTTPException(status_code=503, detail={
            "provider": "argos_translate", "status": "unavailable",
            "message": "Translation model is not available yet. Retry after model initialization."
        }) from exc


def _authorize_admin(credentials: HTTPBasicCredentials | None = None, x_admin_token: str | None = None):
    if ADMIN_USERNAME and ADMIN_PASSWORD:
        valid = bool(credentials and secrets.compare_digest(credentials.username, ADMIN_USERNAME)
                     and secrets.compare_digest(credentials.password, ADMIN_PASSWORD))
    elif ADMIN_API_TOKEN:
        # Backward-compatible fallback: existing token remains valid as X-Admin-Token
        # or as the password for the fixed username "admin".
        valid = bool(
            (x_admin_token and secrets.compare_digest(x_admin_token, ADMIN_API_TOKEN))
            or (credentials and credentials.username == "admin"
                and secrets.compare_digest(credentials.password, ADMIN_API_TOKEN))
        )
    else:
        raise HTTPException(status_code=503, detail="Admin access is not configured.")
    if not valid:
        raise HTTPException(status_code=401, detail="Administrator login required.",
                            headers={"WWW-Authenticate": "Basic"})


@app.get("/api/admin/traces")
async def admin_traces(user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    return {
        "events": list(TRACE_EVENTS),
        "retained": len(TRACE_EVENTS),
        "retention": "in-memory; cleared on process restart",
    }


@app.post("/api/analytics/events")
async def analytics_event(
    payload: AnalyticsEventRequest,
    request: Request,
    x_conversation_id: str | None = Header(default=None, alias="X-Conversation-ID"),
):
    allowed = {"chat_message", "conversation_started", "conversation_ended", "vehicle_confirmed",
               "parts_selection_incomplete", "parts_lookup_failed"}
    if payload.event_type not in allowed:
        raise HTTPException(status_code=422, detail="Unsupported client analytics event type.")
    conversation_id = payload.conversation_id or x_conversation_id
    try:
        await asyncio.to_thread(
            analytics.record_event, payload.event_type,
            tenant_id=getattr(request.state, "tenant_id", "default"),
            conversation_id=conversation_id, metadata=payload.metadata,
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Analytics storage is unavailable.") from exc
    return {"status": "recorded"}


@app.post("/api/analytics/conversations/messages")
async def analytics_conversation_message(
    payload: ConversationMessageRequest,
    request: Request,
    x_conversation_id: str | None = Header(default=None, alias="X-Conversation-ID"),
):
    conversation_id = payload.conversation_id or x_conversation_id
    if not conversation_id or not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", conversation_id):
        raise HTTPException(status_code=422, detail="A valid conversation id is required.")
    try:
        await asyncio.to_thread(
            analytics.store_conversation_message,
            getattr(request.state, "tenant_id", "default"),
            conversation_id, payload.role, payload.content,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Conversation storage is unavailable.") from exc
    return {"status": "recorded"}


@app.post("/api/admin/analytics/reset")
async def admin_reset_analytics(user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin")
    # Reset the demo/default tenant only. Tenant customer data, finance, users,
    # OEM catalogue records, API credentials and CRM records are deliberately preserved.
    try:
        deleted_events = await asyncio.to_thread(analytics.clear_events, "default")
        cleared_traces = len(TRACE_EVENTS)
        TRACE_EVENTS.clear()
        return {
            "status": "reset",
            "tenant_id": "default",
            "deleted_analytics_events": deleted_events,
            "cleared_runtime_traces": cleared_traces,
            "preserved": ["tenant_analytics", "finance", "users", "tenants", "oem_catalogue", "credentials", "crm"],
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Analytics reset failed; no other application data was changed.") from exc


@app.get("/api/admin/analytics")
async def admin_analytics(days: int = 30, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin", "shop_admin", "manager", "observer")
    if days not in {7, 30, 90}:
        raise HTTPException(status_code=422, detail="days must be 7, 30 or 90")
    tenant_id = "default" if user["role"] == "super_admin" else str(user["tenant_id"])
    try:
        return await asyncio.to_thread(analytics.dashboard_summary, days, tenant_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Analytics database is unavailable or not configured.") from exc


@app.get("/api/admin/conversations")
async def admin_conversations(days: int = 30, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin", "shop_admin", "manager", "observer")
    if days not in {7, 30, 90}:
        raise HTTPException(status_code=422, detail="days must be 7, 30 or 90")
    tenant_id = "default" if user["role"] == "super_admin" else str(user["tenant_id"])
    try:
        rows = await asyncio.to_thread(analytics.conversation_summary, days, tenant_id)
        return {"conversations": rows, "scope": "tenant:" + tenant_id}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Analytics database is unavailable or not configured.") from exc


@app.get("/api/admin/conversations/{conversation_id}")
async def admin_conversation_detail(conversation_id: str, user: dict = Depends(current_user)):
    auth.require_role(user, "super_admin", "shop_admin", "manager", "observer")
    tenant_id = "default" if user["role"] == "super_admin" else str(user["tenant_id"])
    try:
        return await asyncio.to_thread(analytics.conversation_detail, conversation_id, tenant_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid conversation id.") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Conversation history is unavailable.") from exc



def _finance_super_admin(user: dict) -> None:
    auth.require_role(user, "super_admin")


@app.get("/api/admin/finance/summary")
async def admin_finance_summary(start: date | None = None, end: date | None = None,
                                user: dict = Depends(current_user)):
    _finance_super_admin(user)
    if start and end and start > end:
        raise HTTPException(status_code=422, detail="Дата начала позже даты окончания")
    try:
        return await asyncio.to_thread(finance.summary, start, end)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Финансовая база данных недоступна.") from exc


@app.get("/api/admin/finance/transactions")
async def admin_finance_transactions(start: date | None = None, end: date | None = None,
                                     kind: Literal["income", "expense"] | None = None,
                                     category: str | None = None,
                                     user: dict = Depends(current_user)):
    _finance_super_admin(user)
    if start and end and start > end:
        raise HTTPException(status_code=422, detail="Дата начала позже даты окончания")
    try:
        rows = await asyncio.to_thread(finance.list_transactions, start, end, kind, category)
        return {"transactions": rows}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Финансовая база данных недоступна.") from exc


@app.post("/api/admin/finance/transactions")
async def admin_finance_create(payload: FinanceTransactionRequest, user: dict = Depends(current_user)):
    _finance_super_admin(user)
    try:
        row = await asyncio.to_thread(finance.create_transaction, payload.model_dump(), user["id"])
        return {"transaction": row}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Не удалось сохранить финансовую операцию.") from exc


@app.put("/api/admin/finance/transactions/{transaction_id}")
async def admin_finance_update(transaction_id: int, payload: FinanceTransactionRequest,
                               user: dict = Depends(current_user)):
    _finance_super_admin(user)
    try:
        row = await asyncio.to_thread(finance.update_transaction, transaction_id, payload.model_dump(), user["id"])
        return {"transaction": row}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Не удалось обновить финансовую операцию.") from exc


@app.delete("/api/admin/finance/transactions/{transaction_id}")
async def admin_finance_delete(transaction_id: int, user: dict = Depends(current_user)):
    _finance_super_admin(user)
    try:
        await asyncio.to_thread(finance.delete_transaction, transaction_id, user["id"])
        return {"status": "deleted", "id": transaction_id}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Не удалось удалить финансовую операцию.") from exc


@app.get("/api/admin/finance/audit")
async def admin_finance_audit(user: dict = Depends(current_user)):
    _finance_super_admin(user)
    try:
        return {"history": await asyncio.to_thread(finance.audit_history)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="История финансовых операций недоступна.") from exc


@app.get("/api/admin/finance/budgets")
async def admin_finance_budgets(month: date | None = None, user: dict = Depends(current_user)):
    _finance_super_admin(user)
    try:
        return {"budgets": await asyncio.to_thread(finance.list_budgets, month)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Бюджеты недоступны.") from exc


@app.put("/api/admin/finance/budgets")
async def admin_finance_upsert_budget(payload: FinanceBudgetRequest, user: dict = Depends(current_user)):
    _finance_super_admin(user)
    try:
        budget = await asyncio.to_thread(finance.upsert_budget, payload.month, payload.category,
                                         payload.amount, payload.currency, user["id"])
        return {"budget": budget}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Не удалось сохранить бюджет.") from exc


@app.get("/api/admin/finance/export.csv")
async def admin_finance_export(start: date | None = None, end: date | None = None,
                               user: dict = Depends(current_user)):
    _finance_super_admin(user)
    if start and end and start > end:
        raise HTTPException(status_code=422, detail="Дата начала позже даты окончания")
    try:
        content = await asyncio.to_thread(finance.export_csv, start, end)
        return StreamingResponse(iter([content]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": 'attachment; filename="ai-manager-finance.csv"'})
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Не удалось сформировать финансовый отчёт.") from exc


@app.get("/api/catalog/v1/providers")
async def providers():
    internal_enabled = bool(
        os.getenv("OEM_CATALOG_API_URL", "").strip()
        and len(os.getenv("OEM_SERVICE_API_KEY", "").strip()) >= 32
    )
    solocatalog_enabled = SOLOCATALOG_ADAPTER is not None
    providers_list = []
    if internal_enabled:
        providers_list.append({
            "id": "intelligent_catalogue", "name": "Intelligent Catalogue",
            "kind": "internal_oem_catalogue", "enabled": True,
            "capabilities": ["vin_decode", "vehicle_catalogue", "group_navigation", "schemas", "oem_parts", "diagram_callouts"],
            "authentication": "Private backend service key",
        })
    providers_list.append({
        "id": "solocatalog", "name": "SoloCatalog OEM API",
        "kind": "oem_parts_catalog", "enabled": solocatalog_enabled,
        "capabilities": ["vin_decode", "vehicle_catalogue", "group_navigation", "schemas", "oem_parts", "diagram_callouts"],
        "authentication": "Server-side API key; 100 free trial requests",
    })
    providers_list.append({
        "id": "tradesoft_parts_catalogs", "name": "TradeSoft OEM Parts.Catalogs",
        "kind": "oem_parts_catalog", "enabled": TRADESOFT_ENABLED,
        "capabilities": ["vin_decode", "frame_decode", "vehicle_catalogue", "group_navigation", "schemas", "oem_parts", "diagram_callouts"],
        "authentication": "Server-side API key",
    })
    primary = ("intelligent_catalogue" if internal_enabled else
               "solocatalog" if solocatalog_enabled else
               "tradesoft_parts_catalogs" if TRADESOFT_ENABLED else None)
    return {
        "limit": 3,
        "configured": int(internal_enabled or solocatalog_enabled or TRADESOFT_ENABLED),
        "primary_provider": primary,
        "providers": providers_list,
    }


def _first_vehicle_text(record: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()
    return None


def _vehicle_attribute_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    key = "".join(char for char in value.strip().lower() if char.isalnum())
    aliases = {
        "brand":"make","make":"make","manufacturer":"make","manufacturername":"make","производитель":"make","марка":"make","виробник":"make",
        "model":"model","modelname":"model","title":"model","модель":"model",
        "generation":"generation","series":"generation","platform":"generation","поколение":"generation",
        "type":"type","vehicletype":"type","vehiclecategory":"vehicleCategory","category":"vehicleCategory","modification":"type","trim":"trim","комплектация":"trim","тип":"type",
        "year":"modelYear","modelyear":"modelYear","productionyear":"modelYear","manufactured":"modelYear","yearofmanufacture":"modelYear","yearofconstruction":"modelYear","manufactureyear":"modelYear","годвыпуска":"modelYear","годпроизводства":"modelYear","ріквиробництва":"modelYear","ріквипуску":"modelYear",
        "productiondate":"productionDate","date":"productionDate","датапроизводства":"productionDate",
        "productionrange":"productionRange","prodrange":"productionRange","периодпроизводства":"productionRange",
        "engine":"engine","engineinfo":"engineInfo","enginedescription":"engineInfo","двигатель":"engineInfo","двигун":"engineInfo",
        "enginetype":"engineType","motortype":"engineType","engineconfiguration":"engineType","типдвигателя":"engineType","типдвигуна":"engineType",
        "enginecode":"engineCode","engineid":"engineCode","коддвигателя":"engineCode","коддвигуна":"engineCode",
        "enginedisplacement":"engineDisplacement","displacement":"engineDisplacement","capacity":"engineDisplacement","enginecapacity":"engineDisplacement","cubiccapacity":"engineDisplacement","cylinderdisplacement":"engineDisplacement","cc":"engineDisplacement","объемдвигателя":"engineDisplacement","обємдвигуна":"engineDisplacement",
        "power":"power","enginepower":"power","horsepower":"powerHp","powerhp":"powerHp","powerinhp":"powerHp","hp":"powerHp","ps":"powerHp","лс":"powerHp","потужність":"powerHp",
        "powerkw":"powerKw","kw":"powerKw","powerinkw":"powerKw","потужністьквт":"powerKw",
        "fuel":"fuelType","fueltype":"fuelType","fueltypename":"fuelType","типтоплива":"fuelType","топливо":"fuelType","типпалива":"fuelType","паливо":"fuelType",
        "cylindersvalves":"cylindersValves","cylinders":"cylinders","cylindercount":"cylinders","numberofcylinders":"cylinders","цилиндры":"cylinders","циліндри":"cylinders",
        "valves":"valves","valvecount":"valves","numberofvalves":"valves","клапаны":"valves","клапани":"valves",
        "body":"body","bodytype":"bodyType","bodystyle":"bodyType","кузов":"body","типкузова":"bodyType",
        "fuelsystem":"fuelSystem","injectiontype":"fuelSystem","fuelinjection":"fuelSystem","топливнаясистема":"fuelSystem","паливнасистема":"fuelSystem",
        "drivetype":"driveType","drivetrain":"driveType","drive":"driveType","wheel_drive":"driveType","типпривода":"driveType","типприводу":"driveType",
        "transmission":"transmission","gearbox":"transmission","transmissiontype":"transmission","коробкапередач":"transmission","трансмиссия":"transmission","трансмісія":"transmission",
        "gearboxmodel":"gearboxModel","gearboxcode":"gearboxCode","transmissioncode":"gearboxCode","кодкпп":"gearboxCode",
        "region":"region","регион":"region","регіон":"region","market":"market","рынок":"market","ринок":"market",
        "tecdoc":"tecdocId","tecdocid":"tecdocId","tecdocidentifier":"tecdocId","идентификаторtecdoc":"tecdocId","идентифікаторtecdoc":"tecdocId",
        "doors":"doors","doorcount":"doors","количестводверей":"doors",
        "seats":"seats","seatcount":"seats","количествомест":"seats",
        "emissions":"emissions","emissionstandard":"emissions","экологическийкласс":"emissions",
        "wheelbase":"wheelbase","длинаколеснойбазы":"wheelbase",
    }
    return aliases.get(key)


def _parameter_pairs(value: Any):
    """Yield named technical parameters from provider arrays and nested objects."""
    if isinstance(value, list):
        for item in value:
            yield from _parameter_pairs(item)
    elif isinstance(value, dict):
        label = next((value.get(k) for k in
                      ("name", "title", "label", "parameterName", "parameter_name", "key", "caption")
                      if isinstance(value.get(k), str) and value.get(k).strip()), None)
        field_value = next((value.get(k) for k in
                            ("value", "valueName", "value_name", "displayValue", "display_value",
                             "valueText", "value_text", "text", "content")
                            if value.get(k) not in (None, "")), None)
        if label is not None and field_value is not None and not isinstance(field_value, (dict, list)):
            yield label, str(field_value).strip()
        else:
            # Some providers return a simple {parameter: value} dictionary.
            for key, item in value.items():
                if isinstance(item, (str, int, float)) and str(item).strip():
                    yield str(key), str(item).strip()
        for key in ("parameters", "carParameters", "vehicleParameters", "characteristics",
                    "specifications", "attributes", "criteria", "details", "items", "values", "data"):
            if key in value and isinstance(value[key], (dict, list)):
                yield from _parameter_pairs(value[key])

def _description_vehicle_attributes(description: Any) -> dict[str, str]:
    """Extract only explicit structured facts embedded in TradeSoft descriptions."""
    if not isinstance(description, str) or not description.strip():
        return {}
    text = re.sub(r"\s+", " ", description).strip()
    found: dict[str, str] = {}
    def put(key: str, value: str | None) -> None:
        if value and value.strip():
            found.setdefault(key, value.strip().rstrip(" .;,"))
    region = re.search(r"Regions?\s*:\s*(.*?)(?=,\s*\d+[- ]SPEED|$)", text, re.I)
    if region: put("region", region.group(1))
    body = re.match(r"\s*([A-Z0-9 ]*?\b(?:COUPE|SEDAN|ESTATE|WAGON|CABRIOLET|HATCHBACK))\s*[.,]", text, re.I)
    if body: put("bodyType", body.group(1))
    trans = re.search(r"(\d+[- ]SPEED\s+(?:AUTOMATIC|MANUAL)\s+TRANSMISSION)\s+([A-Z0-9-]+)", text, re.I)
    if trans:
        put("transmission", trans.group(1)); put("gearboxModel", trans.group(2))
        gearbox_tail = re.search(r"\(([^)]*)\)", text[trans.end():])
        codes = re.findall(r"\b\d{3}\.\d{3}\b", gearbox_tail.group(1)) if gearbox_tail else []
        if codes: put("gearboxCode", codes[-1])
    engine = re.search(r"\b(R\d+)\s+(GASOLINE|PETROL|DIESEL)\s+ENGINE\s+([A-Z0-9. ]+?)(?=\s*\(|,|$)", text, re.I)
    if engine:
        put("cylinders", engine.group(1)[1:])
        put("fuelType", "Petrol" if engine.group(2).upper() in {"GASOLINE","PETROL"} else "Diesel")
        put("engineInfo", f"{engine.group(1)} {engine.group(2).upper()} ENGINE")
        put("engineCode", engine.group(3))
        codes = re.findall(r"\b\d{3}\.\d{3}\b", text[engine.end():])
        if codes: put("engineCode", codes[0])
    if re.search(r"\b4MATIC\b", text, re.I): put("driveType", "4MATIC")
    return found


def _normalize_tradesoft_vehicle(record: dict[str, Any]) -> dict[str, Any]:
    """Preserve provider vehicle facts and normalize all available technical parameters."""
    normalized = dict(record)
    brand = _first_vehicle_text(record, "brand", "make", "manufacturer", "manufacturerName")
    model = _first_vehicle_text(record, "model", "modelName", "model_name", "modelDescription",
                                "model_description", "vehicleName", "vehicle_name", "title")
    if brand:
        normalized["brand"] = brand
        normalized["make"] = brand
    if model:
        normalized["model"] = model
        normalized["model_description"] = model

    attributes: dict[str, str] = {}
    def walk(obj: Any):
        if isinstance(obj, dict):
            for key, value in obj.items():
                canonical = _vehicle_attribute_key(key)
                if canonical and not isinstance(value, (dict, list)) and value not in (None, ""):
                    attributes.setdefault(canonical, str(value).strip())
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)
    walk(record)

    # Car2 may wrap its parameter collection inside car/vehicle/data/result.
    # Walk the complete response tree instead of checking only the top-level object.
    parameter_containers = {
        "parameters", "carparameters", "vehicleparameters", "characteristics",
        "specifications", "attributes", "criteria", "details", "technicaldata",
        "technicalparameters", "carparameterinfo", "vehicleparameterinfo",
    }
    pending: list[Any] = [record]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if not isinstance(current, (dict, list)) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, dict):
            for key, value in current.items():
                normalized_key = "".join(ch for ch in str(key).lower() if ch.isalnum())
                if normalized_key in parameter_containers and isinstance(value, (dict, list)):
                    for label, field_value in _parameter_pairs(value):
                        canonical = _vehicle_attribute_key(label)
                        if canonical and field_value:
                            attributes.setdefault(canonical, field_value)
                if isinstance(value, (dict, list)):
                    pending.append(value)
        else:
            pending.extend(current)

    for key, value in _description_vehicle_attributes(record.get("description")).items():
        attributes.setdefault(key, value)

    if attributes:
        normalized["vehicle_attributes"] = attributes
    return normalized

def _has_nested_vehicle_field(record: Any, aliases: set[str]) -> bool:
    pending = [record]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if not isinstance(current, (dict, list)) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, dict):
            for key, value in current.items():
                if str(key).replace("_", "").lower() in aliases and isinstance(value, (str, int, float)) and str(value).strip():
                    return True
                if isinstance(value, (dict, list)):
                    pending.append(value)
        else:
            pending.extend(current)
    return False


def _vehicle_completeness(vehicle: dict[str, Any]) -> dict[str, Any]:
    identity_complete = bool(vehicle.get("brand") and vehicle.get("model"))
    required = [
        ("production_year", {"year", "modelyear", "productionyear", "manufactured", "date", "productiondate"}),
        ("engine_type", {"engine", "engineinfo", "enginetype", "motortype", "enginevariant"}),
        ("engine_code", {"enginecode", "engineid"}),
        ("engine_displacement", {"enginedisplacement", "displacement", "capacity", "cubiccapacity", "cc"}),
        ("power", {"power", "enginepower", "horsepower", "powerhp", "powerkw", "hp", "kw", "ps"}),
        ("fuel_type", {"fuel", "fueltype", "fueltypename"}),
        ("cylinders", {"cylinders", "cylindercount", "numberofcylinders", "cylindersvalves"}),
        ("valves", {"valves", "valvecount", "numberofvalves", "cylindersvalves"}),
        ("fuel_system", {"fuelsystem", "injectiontype", "fuelinjection"}),
        ("transmission", {"transmission", "gearbox", "transmissiontype", "gearboxmodel"}),
        ("body_type", {"body", "bodytype", "bodystyle"}),
        ("drive_type", {"drivetype", "drivetrain", "drive"}),
    ]
    missing = []
    if not identity_complete:
        missing.append("brand_or_model")
    missing.extend(
        field for field, aliases in required
        if not _has_nested_vehicle_field(vehicle, aliases)
    )
    return {
        "identity_complete": identity_complete,
        "details_complete": identity_complete and not missing,
        "missing_fields": missing,
    }

async def _catalog_event(provider: str, route: str, mode: str, status_code: int,
                        duration_ms: float, conversation_id: str | None = None,
                        tenant_id: str = "default"):
    try:
        await asyncio.to_thread(
            analytics.record_event, "catalog_request", tenant_id=tenant_id, conversation_id=conversation_id,
            route=route, method="POST", status_code=status_code, duration_ms=duration_ms,
            metadata={"provider": provider, "mode": mode},
        )
    except Exception:
        pass


def _normalize_solocatalog_vehicle(record: dict[str, Any]) -> dict[str, Any]:
    mapped = {
        "brand": record.get("manufacturer") or record.get("make") or "",
        "model": record.get("model") or "",
        "title": record.get("model") or "",
        "productionDate": record.get("productionDate") or "",
        "engineCode": record.get("engine") or "",
        "region": record.get("catalogueRegion") or "",
        "catalogueGroupCode": record.get("catalogueGroupCode") or "",
        "figuresUrl": record.get("figuresUrl") or "",
        "source": "solocatalog",
    }
    if record.get("year"):
        mapped["modelYear"] = record["year"]
    normalized = _normalize_tradesoft_vehicle(mapped)
    normalized["catalogueRegion"] = mapped["region"]
    normalized["catalogueGroupCode"] = mapped["catalogueGroupCode"]
    normalized["figuresUrl"] = mapped["figuresUrl"]
    normalized["provider"] = "solocatalog"
    normalized["catalogId"] = mapped["region"]
    normalized["carId"] = mapped["catalogueGroupCode"]
    return normalized


def _solo_rows(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        for key in ("schemas", "diagrams", "figures", "items", "results", "data", "list", "parts"):
            candidate = value.get(key)
            if isinstance(candidate, list):
                return [row for row in candidate if isinstance(row, dict)]
            if isinstance(candidate, dict):
                rows = _solo_rows(candidate)
                if rows:
                    return rows
        for candidate in value.values():
            if isinstance(candidate, (dict, list)):
                rows = _solo_rows(candidate)
                if rows:
                    return rows
    return []


def _first_solocatalog_image(value: Any) -> str | None:
    """Find the actual image asset even when the provider nests it under figure/diagram."""
    image_keys = {
        "imageurl", "image_url", "image", "img", "figureimage", "figure_image",
        "figureimageurl", "figure_image_url", "diagramimageurl", "diagram_image_url",
        "imagepath", "image_path",
    }
    url_keys = ("url", "src", "href", "path", "imageUrl", "image_url")
    seen: set[int] = set()

    def walk(node: Any) -> str | None:
        if not isinstance(node, (dict, list)) or id(node) in seen:
            return None
        seen.add(id(node))
        if isinstance(node, dict):
            for key, item in node.items():
                if str(key).lower() in image_keys:
                    if isinstance(item, str) and item.strip():
                        return item.strip()
                    if isinstance(item, dict):
                        for url_key in url_keys:
                            candidate = item.get(url_key)
                            if isinstance(candidate, str) and candidate.strip():
                                return candidate.strip()
                        nested = walk(item)
                        if nested:
                            return nested
                    if isinstance(item, list):
                        nested = walk(item)
                        if nested:
                            return nested
            for item in node.values():
                nested = walk(item)
                if nested:
                    return nested
        else:
            for item in node:
                nested = walk(item)
                if nested:
                    return nested
        return None

    return walk(value)


def _unique_position_key(position: dict[str, Any]) -> tuple[str, str]:
    number = str(position.get("number") or "")
    coordinates = position.get("coordinates")
    if isinstance(coordinates, (list, tuple)):
        location = ",".join(str(item) for item in coordinates)
    else:
        location = f"{position.get('x', '')},{position.get('y', '')}"
    return number, location


def _normalize_solocatalog_lookup(record: dict[str, Any], mode: str) -> dict[str, Any]:
    rows = _solo_rows(record)
    if mode in {"groups", "diagrams", "diagram"}:
        schemas = []
        for row in rows:
            identifier = _first_vehicle_text(row, "id", "figureNumber", "figure_number", "diagramId", "diagram_id", "groupId", "group_id")
            title = _first_vehicle_text(row, "title", "name", "description", "figureName", "figure_name") or "Original catalogue diagram"
            image = _first_solocatalog_image(row)
            path = row.get("catalogPath") or row.get("path") or []
            schema = {**row, "groupId": identifier, "name": title, "title": title, "catalogPath": path}
            if image:
                schema["img"] = "/api/catalog/v1/solocatalog/image?path=" + quote(image, safe="")
            if identifier:
                schemas.append(schema)
        if mode == "groups":
            return {"groups": {"items": [
                {"groupId": item["groupId"], "name": item["name"], "hasParts": True, "hasSubgroups": False}
                for item in schemas
            ]}}
        return {"schemas": {"list": schemas}, "provider": "solocatalog"}
    if mode == "parts":
        parts: list[dict[str, Any]] = []
        parts_by_number: dict[str, dict[str, Any]] = {}
        positions: list[dict[str, Any]] = []
        position_keys: set[tuple[str, str]] = set()

        def add_position(position: dict[str, Any]) -> None:
            key = _unique_position_key(position)
            if key not in position_keys:
                position_keys.add(key)
                positions.append(position)

        for row in rows:
            number = _first_vehicle_text(row, "oemNumber", "oem_number", "partNumber", "part_number", "oeNumber", "number", "article")
            callout = _first_vehicle_text(row, "callout", "position", "positionNumber", "position_number", "figureItemNumber", "itemNumber")
            description = _first_vehicle_text(row, "description", "name", "title", "partName", "part_name") or ""
            normalized_number = re.sub(r"[^A-Z0-9]", "", (number or "").upper())
            part = parts_by_number.get(normalized_number) if normalized_number else None
            if part is None:
                part = {**row, "oeNumber": number or "", "callout": callout or "", "callouts": [], "description": description}
                parts.append(part)
                if normalized_number:
                    parts_by_number[normalized_number] = part
            elif not part.get("description") and description:
                part["description"] = description
            if callout and callout not in part["callouts"]:
                part["callouts"].append(callout)
            if not part.get("callout") and callout:
                part["callout"] = callout

            x = row.get("x_percent", row.get("xPercent", row.get("x")))
            y = row.get("y_percent", row.get("yPercent", row.get("y")))
            coordinates = row.get("coordinates") or row.get("coords")
            if callout and isinstance(coordinates, (list, tuple)) and len(coordinates) >= 2:
                add_position({"number": callout, "coordinates": list(coordinates)})
            elif callout and x is not None and y is not None:
                try:
                    xf, yf = float(x), float(y)
                    if xf > 1: xf /= 100.0
                    if yf > 1: yf /= 100.0
                    if 0 <= xf <= 1 and 0 <= yf <= 1:
                        add_position({"number": callout, "x": xf, "y": yf})
                except (TypeError, ValueError):
                    pass

        callouts = record.get("callouts") or record.get("positions")
        if isinstance(callouts, list):
            for row in callouts:
                if not isinstance(row, dict):
                    continue
                callout = _first_vehicle_text(row, "callout", "position", "positionNumber", "position_number", "itemNumber", "number")
                coordinates = row.get("coordinates") or row.get("coords")
                x = row.get("x_percent", row.get("xPercent", row.get("x")))
                y = row.get("y_percent", row.get("yPercent", row.get("y")))
                if not callout:
                    continue
                if isinstance(coordinates, (list, tuple)) and len(coordinates) >= 2:
                    add_position({"number": callout, "coordinates": list(coordinates)})
                elif x is not None and y is not None:
                    try:
                        xf, yf = float(x), float(y)
                        if xf > 1: xf /= 100.0
                        if yf > 1: yf /= 100.0
                        if 0 <= xf <= 1 and 0 <= yf <= 1:
                            add_position({"number": callout, "x": xf, "y": yf})
                    except (TypeError, ValueError):
                        pass
        image = _first_solocatalog_image(record)
        result = {"partGroups": [{"parts": parts}], "positions": positions, "provider": "solocatalog"}
        if image:
            result["img"] = "/api/catalog/v1/solocatalog/image?path=" + quote(image, safe="")
        return {"parts": result}
    return record


def _normalize_internal_catalog_vehicle(record: dict[str, Any]) -> dict[str, Any]:
    # Keep every verified attribute available in the internal catalogue record.
    normalized = _normalize_tradesoft_vehicle(record)
    manufacturer = record.get("manufacturer") or record.get("make") or ""
    model = record.get("model") or ""
    engine_code = record.get("engine_code") or record.get("engineCode") or ""
    engine_description = record.get("engine_description") or record.get("engineInfo") or ""
    transmission_code = record.get("transmission_code") or record.get("gearboxCode") or ""
    vehicle = {
        **normalized,
        "brand": manufacturer,
        "make": manufacturer,
        "model": model,
        "model_description": model,
        "generation": record.get("generation") or "",
        "year_from": record.get("year_from"),
        "year_to": record.get("year_to"),
        "model_year": (
            f"{record.get('year_from')}–{record.get('year_to')}"
            if record.get("year_from") and record.get("year_to")
            else record.get("year_from") or record.get("year_to")
        ),
        "engineCode": engine_code,
        "engineInfo": engine_description,
        "transmissionCode": transmission_code,
        "market": record.get("market") or "",
        "source": record.get("source") or "intelligent_catalogue",
        "vehicle_attributes": {
            **(normalized.get("vehicle_attributes") or {}),
            **{key: value for key, value in {
                "generation": record.get("generation") or "",
                "engineCode": engine_code,
                "engineInfo": engine_description,
                "gearboxCode": transmission_code,
                "market": record.get("market") or "",
            }.items() if value},
        },
    }
    return vehicle

@app.get("/api/catalog/v1/solocatalog/image", include_in_schema=False)
async def solocatalog_image(path: str = Query(min_length=1, max_length=1800)):
    if SOLOCATALOG_ADAPTER is None:
        raise HTTPException(status_code=503, detail="SoloCatalog provider is not configured.")
    try:
        content, mime_type = await SOLOCATALOG_ADAPTER.fetch_catalogue_image(path)
        return Response(content=content, media_type=mime_type, headers={"Cache-Control": "private, max-age=60"})
    except SoloCatalogError as exc:
        status = exc.status_code if exc.status_code and 400 <= exc.status_code < 500 else 502
        raise HTTPException(status_code=status, detail={"provider": "solocatalog", "status": exc.code}) from exc


@app.post("/api/catalog/v1/vehicles/decode")
async def decode_vehicle(payload: DecodeRequest, request: Request):
    vin = payload.vin.strip().upper()
    if not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin):
        raise HTTPException(status_code=422, detail="VIN must contain 17 valid characters.")

    started = asyncio.get_running_loop().time()
    last_provider = "intelligent_catalogue"
    try:
        try:
            internal_record = await oem_client.identify_vehicle(vin)
            if internal_record:
                vehicle = _normalize_internal_catalog_vehicle(internal_record)
                elapsed = (asyncio.get_running_loop().time() - started) * 1000
                completeness = _vehicle_completeness(vehicle)
                await _catalog_event("intelligent_catalogue", "/api/catalog/v1/vehicles/decode", "vin_decode", 200, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
                trace("VIN decode", "intelligent_catalogue", "success", "Verified internal catalogue VIN lookup completed", {
                    "catalog_verified": True,
                    "vehicle_data_complete": completeness["details_complete"],
                })
                return {
                    "vin": vin, "status": "success", "vehicle": vehicle,
                    "vehicle_identity_complete": completeness["identity_complete"],
                    "vehicle_data_complete": completeness["details_complete"],
                    "vehicle_missing_fields": completeness["missing_fields"],
                    "providers": [{"provider": "intelligent_catalogue", "status": "success", "elapsed_ms": elapsed}],
                    "is_oem_catalog_verified": True, "source": "intelligent_catalogue",
                }
        except Exception as internal_exc:
            trace("VIN decode", "intelligent_catalogue", "fallback", type(internal_exc).__name__)
        if SOLOCATALOG_ADAPTER is not None:
            last_provider = "solocatalog"
            try:
                solo_record = await SOLOCATALOG_ADAPTER.decode(vin, payload.lang)
                vehicle = _normalize_solocatalog_vehicle(solo_record)
                if vehicle.get("catalogueGroupCode"):
                    elapsed = (asyncio.get_running_loop().time() - started) * 1000
                    completeness = _vehicle_completeness(vehicle)
                    await _catalog_event("solocatalog", "/api/catalog/v1/vehicles/decode", "vin_decode", 200, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
                    trace("VIN decode", "solocatalog", "success", "SoloCatalog VIN decode completed", {
                        "catalogue_group_available": True, "vehicle_data_complete": completeness["details_complete"],
                    })
                    return {
                        "vin": vin, "status": "success", "vehicle": vehicle,
                        "vehicle_identity_complete": completeness["identity_complete"],
                        "vehicle_data_complete": completeness["details_complete"],
                        "vehicle_missing_fields": completeness["missing_fields"],
                        "providers": [{"provider": "solocatalog", "status": "success", "elapsed_ms": elapsed}],
                        "is_oem_catalog_verified": True, "source": "solocatalog",
                    }
                trace("VIN decode", "solocatalog", "not_found", "SoloCatalog did not return a catalogue group for this VIN")
            except SoloCatalogError as solo_exc:
                trace("VIN decode", "solocatalog", "fallback", solo_exc.code)
        last_provider = "tradesoft_parts_catalogs"
        adapter = _require_tradesoft()
        rows = await adapter.decode(vin, "vin", payload.lang)
        elapsed = (asyncio.get_running_loop().time() - started) * 1000
        if len(rows) != 1:
            await _catalog_event("tradesoft_parts_catalogs", "/api/catalog/v1/vehicles/decode", "vin_decode", 200, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
            return {
                "vin": vin, "status": "ambiguous", "vehicle": None,
                "vehicle_data_complete": False, "vehicle_missing_fields": ["vehicle_variant"],
                "providers": [{"provider": "tradesoft_parts_catalogs", "status": "ambiguous", "elapsed_ms": elapsed}],
                "is_oem_catalog_verified": False, "source": "tradesoft_parts_catalogs",
            }
        vehicle = _normalize_tradesoft_vehicle(rows[0])
        if vehicle.get("catalogId") is None or vehicle.get("carId") is None:
            await _catalog_event("tradesoft_parts_catalogs", "/api/catalog/v1/vehicles/decode", "vin_decode", 502, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
            raise HTTPException(status_code=502, detail="TradeSoft VIN response has no OEM catalogue identity.")
        await _catalog_event("tradesoft_parts_catalogs", "/api/catalog/v1/vehicles/decode", "vin_decode", 200, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
        completeness = _vehicle_completeness(vehicle)
        trace("VIN decode", "tradesoft_parts_catalogs", "success", "TradeSoft OEM catalogue VIN lookup completed", {
            "catalog_verified": True,
            "vehicle_data_complete": completeness["details_complete"],
        })
        return {
            "vin": vin, "status": "success", "vehicle": vehicle,
            "vehicle_identity_complete": completeness["identity_complete"],
            "vehicle_data_complete": completeness["details_complete"],
            "vehicle_missing_fields": completeness["missing_fields"],
            "providers": [{"provider": "tradesoft_parts_catalogs", "status": "success", "elapsed_ms": elapsed}],
            "is_oem_catalog_verified": True, "source": "tradesoft_parts_catalogs",
        }
    except HTTPException:
        raise
    except Exception as exc:
        elapsed = (asyncio.get_running_loop().time() - started) * 1000
        status = getattr(exc, "status_code", None) or (503 if getattr(exc, "code", "") == "not_configured" else 502)
        await _catalog_event(last_provider, "/api/catalog/v1/vehicles/decode", "vin_decode", status, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
        trace("VIN decode", last_provider, "error", str(exc)[:240])
        raise HTTPException(status_code=status, detail={
            "provider": last_provider,
            "status": getattr(exc, "code", "unavailable"),
            "message": str(exc)[:240],
        }) from exc



@app.get("/api/catalog/v1/tradesoft/image", include_in_schema=False)
async def tradesoft_catalogue_image(url: str = Query(min_length=1, max_length=1800)):
    adapter = _require_tradesoft()
    try:
        content, mime_type = await adapter.fetch_image(url)
        return Response(content=content, media_type=mime_type, headers={"Cache-Control": "private, max-age=60"})
    except TradesoftError as exc:
        status = exc.status_code if exc.status_code and 400 <= exc.status_code < 500 else 502
        raise HTTPException(status_code=status, detail={"provider": "tradesoft_parts_catalogs", "status": exc.code}) from exc


@app.post("/api/catalog/v1/lookup")
async def catalogue_lookup(payload: LookupRequest, request: Request):
    if payload.mode != "models" and not payload.vin:
        raise HTTPException(status_code=422, detail="A VIN is required for OEM catalogue lookup.")
    if payload.mode == "parts" and not payload.q and not payload.group_id:
        raise HTTPException(status_code=422, detail="A part name or selected group_id is required.")
    vin = payload.vin.strip().upper() if payload.vin else None
    if vin and not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin):
        raise HTTPException(status_code=422, detail="VIN must contain 17 valid characters.")

    started = asyncio.get_running_loop().time()
    try:
        try:
            internal_result = await oem_client.lookup(
                vin or "", payload.mode, payload.q, payload.lang, payload.group_id
            )
            if internal_result is not None:
                elapsed = (asyncio.get_running_loop().time() - started) * 1000
                internal_status = (
                    internal_result.get("status")
                    if isinstance(internal_result, dict)
                    and internal_result.get("status") in {"ambiguous", "not_found"}
                    else "success"
                )
                await _catalog_event("intelligent_catalogue", "/api/catalog/v1/lookup", payload.mode, 200, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
                trace("OEM catalogue lookup", "intelligent_catalogue", internal_status, "Internal catalogue lookup completed", {
                    "mode": payload.mode, "catalog_verified": internal_status == "success",
                    "query": payload.q[:600] if payload.q else None,
                })
                return {
                    "status": internal_status, "mode": payload.mode, "vin": vin,
                    "source": "intelligent_catalogue", "result": internal_result,
                    "catalog_results": [{
                        "provider": "intelligent_catalogue",
                        "status": internal_status, "result": internal_result,
                        "elapsed_ms": elapsed,
                    }],
                    "providers": [{
                        "provider": "intelligent_catalogue",
                        "status": internal_status, "elapsed_ms": elapsed,
                    }],
                    "is_demo_data": False,
                }
        except Exception as internal_exc:
            trace("OEM catalogue lookup", "intelligent_catalogue", "fallback", type(internal_exc).__name__, {
                "mode": payload.mode,
            })
        if SOLOCATALOG_ADAPTER is not None:
            try:
                solo_mode = "diagrams" if payload.mode == "groups" else payload.mode
                solo_result = await SOLOCATALOG_ADAPTER.lookup(
                    vin or "", solo_mode, payload.q,
                    str(payload.group_id) if payload.group_id is not None else None,
                    payload.lang,
                )
                result = _normalize_solocatalog_lookup(solo_result, payload.mode)
                # A parts list without its matching VIN-specific diagram is not a
                # completed OEM result. Try the second licensed provider instead.
                solo_parts = result.get("parts") if isinstance(result, dict) else None
                if payload.mode == "parts" and (
                    not isinstance(solo_parts, dict) or not solo_parts.get("img")
                ):
                    trace("OEM catalogue lookup", "solocatalog", "fallback",
                          "parts_without_vin_diagram", {"mode": payload.mode})
                else:
                    elapsed = (asyncio.get_running_loop().time() - started) * 1000
                    await _catalog_event("solocatalog", "/api/catalog/v1/lookup", payload.mode, 200, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
                    trace("OEM catalogue lookup", "solocatalog", "success", "SoloCatalog OEM lookup completed", {
                        "mode": payload.mode, "rows": len(_solo_rows(solo_result)),
                    })
                    return {
                        "status": "success", "mode": payload.mode, "vin": vin,
                        "source": "solocatalog", "result": result,
                        "catalog_results": [{"provider": "solocatalog", "status": "success", "result": result, "elapsed_ms": elapsed}],
                        "providers": [{"provider": "solocatalog", "status": "success", "elapsed_ms": elapsed}],
                        "is_demo_data": False,
                    }
            except SoloCatalogError as solo_exc:
                trace("OEM catalogue lookup", "solocatalog", "fallback", solo_exc.code, {"mode": payload.mode})
        adapter = _require_tradesoft()
        result = await adapter.lookup(vin or "", payload.mode, payload.q, payload.lang, payload.group_id)
        elapsed = (asyncio.get_running_loop().time() - started) * 1000
        status = "ambiguous" if isinstance(result, dict) and result.get("status") == "ambiguous" else "success"
        await _catalog_event("tradesoft_parts_catalogs", "/api/catalog/v1/lookup", payload.mode, 200, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
        trace("OEM catalogue lookup", "tradesoft_parts_catalogs", status, "TradeSoft OEM catalogue lookup completed", {
            "mode": payload.mode, "catalog_verified": True,
            "query": payload.q[:600] if payload.q else None,
        })
        catalog_result = {
            "provider": "tradesoft_parts_catalogs",
            "status": status,
            "result": result,
            "elapsed_ms": elapsed,
        }
        return {
            "status": status, "mode": payload.mode, "vin": vin,
            "source": "tradesoft_parts_catalogs", "result": result,
            "catalog_results": [catalog_result],
            "providers": [{"provider": "tradesoft_parts_catalogs", "status": status, "elapsed_ms": elapsed}],
            "is_demo_data": False,
        }
    except HTTPException:
        raise
    except Exception as exc:
        elapsed = (asyncio.get_running_loop().time() - started) * 1000
        status_code = getattr(exc, "status_code", None) or (503 if getattr(exc, "code", "") == "not_configured" else 502)
        await _catalog_event("tradesoft_parts_catalogs", "/api/catalog/v1/lookup", payload.mode, status_code, elapsed, request.headers.get("X-Conversation-ID"), getattr(request.state, "tenant_id", "default"))
        trace("OEM catalogue lookup", "tradesoft_parts_catalogs", "error", str(exc)[:240], {
            "mode": payload.mode, "query": payload.q[:600] if payload.q else None,
        })
        raise HTTPException(status_code=status_code, detail={
            "provider": "tradesoft_parts_catalogs",
            "status": getattr(exc, "code", "unavailable"),
            "message": str(exc)[:240],
        }) from exc


# Static assets are served by this same application in local and single-host deployments.
_assets_dir = os.path.join(WEB_ROOT, "assets")
if os.path.isdir(_assets_dir):
    app.mount("/assets", StaticFiles(directory=_assets_dir), name="assets")
