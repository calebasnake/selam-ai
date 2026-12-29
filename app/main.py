from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel

from app.agent import run_receptionist_agent
from app.config import get_settings
from app.db import get_tenant_by_slug
from app.rag import ingest_document
from app.telegram_handler import handle_telegram_update

app = FastAPI(
    title="Selam AI — Receptionist & RAG SaaS",
    description="Multi-tenant trilingual (Amharic, Afaan Oromoo, English) AI receptionist powered by FastAPI, Gemini Function Calling, and Supabase pgvector.",
    version="1.0.0",
)


class ChatRequest(BaseModel):
    user_id: str
    message: str


class KnowledgeRequest(BaseModel):
    title: str
    content: str


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "selam-ai"}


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
    settings = get_settings()
    if settings.admin_api_key and x_admin_key != settings.admin_api_key:
        raise HTTPException(status_code=401, detail="Invalid admin API key")
    tenant = get_tenant_by_slug(tenant_slug)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    count = ingest_document(tenant["id"], body.title, body.content)
    return {"status": "ingested", "chunks_stored": count}
