from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.agent import run_receptionist_agent
from app.config import get_settings
from app.db import (
    create_service,
    delete_knowledge_doc,
    delete_service,
    get_tenant_by_slug,
    get_tenant_services,
    list_all_appointments_admin,
    list_knowledge_docs,
    update_appointment_status,
    update_service,
)
from app.eth_time import format_eth_date_am, format_eth_time_am
from app.rag import ingest_document
from app.telegram_handler import handle_telegram_update

app = FastAPI(
    title="Selam AI — Receptionist & RAG SaaS",
    description="Multi-tenant trilingual (Amharic, Afaan Oromoo, English) AI receptionist powered by FastAPI, Gemini Function Calling, and Supabase pgvector.",
    version="1.1.0",
)

ADMIN_UI_PATH = Path(__file__).parent / "admin_ui.html"


class ChatRequest(BaseModel):
    user_id: str
    message: str


class KnowledgeRequest(BaseModel):
    title: str
    content: str


class AppointmentStatusRequest(BaseModel):
    status: str


class ServiceCreateRequest(BaseModel):
    name: str
    price_etb: float
    duration_minutes: int = 30
    description: str = ""


class ServiceUpdateRequest(BaseModel):
    name: str | None = None
    price_etb: float | None = None
    duration_minutes: int | None = None
    description: str | None = None
    is_active: bool | None = None


def _verify_admin_key(x_admin_key: str) -> None:
    settings = get_settings()
    if settings.admin_api_key and x_admin_key != settings.admin_api_key:
        raise HTTPException(status_code=401, detail="Invalid admin API key")


def _enrich_appointment(row: dict[str, Any]) -> dict[str, Any]:
    d_str = str(row.get("appointment_date", ""))
    t_str = str(row.get("appointment_time", ""))[:5]
    try:
        eth_date = format_eth_date_am(datetime.strptime(d_str, "%Y-%m-%d").date())
    except ValueError:
        eth_date = d_str
    return {
        **row,
        "appointment_time": t_str,
        "eth_date": eth_date,
        "eth_time": format_eth_time_am(t_str),
    }


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "selam-ai"}


@app.get("/admin", response_class=HTMLResponse)
async def admin_dashboard() -> HTMLResponse:
    """Modern responsive Clinic Admin Dashboard served directly from FastAPI."""
    if not ADMIN_UI_PATH.exists():
        raise HTTPException(status_code=404, detail="Admin UI missing")
    return HTMLResponse(content=ADMIN_UI_PATH.read_text(encoding="utf-8"))


@app.post("/webhook/telegram/{tenant_slug}")
async def telegram_webhook(tenant_slug: str, request: Request) -> dict[str, bool]:
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    update = await request.json()
    await handle_telegram_update(tenant, update)
    return {"ok": True}


@app.post("/api/v1/tenants/{tenant_slug}/chat")
async def web_chat(tenant_slug: str, body: ChatRequest) -> dict[str, str]:
    """Channel-agnostic REST endpoint (ready for Web Widget or Mobile App)."""
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    result = run_receptionist_agent(
        tenant=tenant,
        channel="web",
        external_user_id=body.user_id,
        user_text=body.message,
    )
    return {"reply": result.reply}


@app.post("/api/v1/tenants/{tenant_slug}/knowledge")
async def add_knowledge(
    tenant_slug: str,
    body: KnowledgeRequest,
    x_admin_key: str = Header(default=""),
) -> dict[str, int | str]:
    """Embed and store a new FAQ/policy document into pgvector for a tenant."""
    _verify_admin_key(x_admin_key)
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    count = ingest_document(tenant["id"], body.title, body.content)
    return {"status": "ingested", "chunks_stored": count}


# ---------------- Admin Dashboard APIs ----------------

@app.get("/api/v1/admin/{tenant_slug}/overview")
async def admin_overview(
    tenant_slug: str,
    x_admin_key: str = Header(default=""),
) -> dict[str, Any]:
    _verify_admin_key(x_admin_key)
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    tz = ZoneInfo(tenant.get("timezone") or get_settings().timezone)
    today_dt = datetime.now(tz).date()
    today_iso = today_dt.isoformat()

    appointments = [_enrich_appointment(r) for r in list_all_appointments_admin(tenant["id"], limit=60)]
    services = get_tenant_services(tenant["id"])
    docs = list_knowledge_docs(tenant["id"], limit=40)

    confirmed_count = sum(1 for a in appointments if a.get("status") == "confirmed")
    completed_count = sum(1 for a in appointments if a.get("status") == "completed")
    today_count = sum(
        1 for a in appointments if a.get("appointment_date") == today_iso and a.get("status") != "cancelled"
    )

    return {
        "tenant": {
            "name": tenant["name"],
            "slug": tenant["slug"],
            "industry": tenant.get("industry", ""),
        },
        "today_iso": today_iso,
        "today_eth": format_eth_date_am(today_dt),
        "stats": {
            "today_appointments": today_count,
            "confirmed_appointments": confirmed_count,
            "completed_appointments": completed_count,
            "services_count": len(services),
            "knowledge_count": len(docs),
        },
        "appointments": appointments,
        "services": services,
        "knowledge": docs,
    }


@app.patch("/api/v1/admin/{tenant_slug}/appointments/{appointment_id}")
async def admin_update_appointment(
    tenant_slug: str,
    appointment_id: str,
    body: AppointmentStatusRequest,
    x_admin_key: str = Header(default=""),
) -> dict[str, Any]:
    _verify_admin_key(x_admin_key)
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    updated = update_appointment_status(tenant["id"], appointment_id, body.status)
    if not updated:
        raise HTTPException(status_code=400, detail="Invalid status or appointment not found")
    return {"ok": True, "appointment": _enrich_appointment(updated)}


@app.post("/api/v1/admin/{tenant_slug}/services")
async def admin_create_service(
    tenant_slug: str,
    body: ServiceCreateRequest,
    x_admin_key: str = Header(default=""),
) -> dict[str, Any]:
    _verify_admin_key(x_admin_key)
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    created = create_service(
        tenant["id"],
        name=body.name,
        price_etb=body.price_etb,
        duration_minutes=body.duration_minutes,
        description=body.description,
    )
    return {"ok": True, "service": created}


@app.patch("/api/v1/admin/{tenant_slug}/services/{service_id}")
async def admin_update_service(
    tenant_slug: str,
    service_id: str,
    body: ServiceUpdateRequest,
    x_admin_key: str = Header(default=""),
) -> dict[str, Any]:
    _verify_admin_key(x_admin_key)
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    updated = update_service(tenant["id"], service_id, body.model_dump(exclude_none=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Service not found")
    return {"ok": True, "service": updated}


@app.delete("/api/v1/admin/{tenant_slug}/services/{service_id}")
async def admin_delete_service(
    tenant_slug: str,
    service_id: str,
    x_admin_key: str = Header(default=""),
) -> dict[str, bool]:
    _verify_admin_key(x_admin_key)
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    ok = delete_service(tenant["id"], service_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Service not found")
    return {"ok": True}


@app.delete("/api/v1/admin/{tenant_slug}/knowledge/{doc_id}")
async def admin_delete_knowledge(
    tenant_slug: str,
    doc_id: str,
    x_admin_key: str = Header(default=""),
) -> dict[str, bool]:
    _verify_admin_key(x_admin_key)
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    ok = delete_knowledge_doc(tenant["id"], doc_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Knowledge document not found")
    return {"ok": True}
