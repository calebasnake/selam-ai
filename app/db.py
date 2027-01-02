from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from supabase import Client, create_client

from app.config import get_settings

_client: Client | None = None


def get_supabase() -> Client:
    global _client
    if _client is None:
        settings = get_settings()
        _client = create_client(settings.supabase_url, settings.supabase_service_role_key)
    return _client


def get_tenant_by_slug(slug: str) -> dict[str, Any] | None:
    res = (
        get_supabase()
        .table("tenants")
        .select("*")
        .eq("slug", slug)
        .eq("is_active", True)
        .limit(1)
        .execute()
    )
    return res.data[0] if res.data else None


def get_tenant_services(tenant_id: str) -> list[dict[str, Any]]:
    res = (
        get_supabase()
        .table("services")
        .select("id, name, description, price_etb, duration_minutes, is_active")
        .eq("tenant_id", tenant_id)
        .eq("is_active", True)
        .order("name")
        .execute()
    )
    return res.data or []


def create_service(
    tenant_id: str,
    name: str,
    price_etb: float,
    duration_minutes: int = 30,
    description: str = "",
) -> dict[str, Any]:
    res = (
        get_supabase()
        .table("services")
        .insert(
            {
                "tenant_id": tenant_id,
                "name": name.strip(),
                "price_etb": price_etb,
                "duration_minutes": duration_minutes,
                "description": description.strip(),
                "is_active": True,
            }
        )
        .execute()
    )
    return res.data[0] if res.data else {}


def update_service(
    tenant_id: str,
    service_id: str,
    fields: dict[str, Any],
) -> dict[str, Any] | None:
    allowed = {"name", "price_etb", "duration_minutes", "description", "is_active"}
    clean = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not clean:
        return None
    res = (
        get_supabase()
        .table("services")
        .update(clean)
        .eq("id", service_id)
        .eq("tenant_id", tenant_id)
        .execute()
    )
    return res.data[0] if res.data else None


def delete_service(tenant_id: str, service_id: str) -> bool:
    res = (
        get_supabase()
        .table("services")
        .delete()
        .eq("id", service_id)
        .eq("tenant_id", tenant_id)
        .execute()
    )
    return bool(res.data)


def get_recent_messages(tenant_id: str, external_user_id: str, limit: int = 10) -> list[dict[str, Any]]:
    res = (
        get_supabase()
        .table("messages")
        .select("role, content")
        .eq("tenant_id", tenant_id)
        .eq("external_user_id", external_user_id)
        .order("id", desc=True)
        .limit(limit)
        .execute()
    )
    rows = res.data or []
    rows.reverse()
    return rows


def save_message(tenant_id: str, channel: str, external_user_id: str, role: str, content: str) -> None:
    get_supabase().table("messages").insert(
        {
            "tenant_id": tenant_id,
            "channel": channel,
            "external_user_id": external_user_id,
            "role": role,
            "content": content,
        }
    ).execute()


def clear_messages(tenant_id: str, external_user_id: str) -> None:
    get_supabase().table("messages").delete().eq("tenant_id", tenant_id).eq(
        "external_user_id", external_user_id
    ).execute()


def get_available_slots(tenant: dict[str, Any], date_str: str) -> list[str]:
    """Computes real open slots from tenant working_hours minus confirmed bookings."""
    try:
        target = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return []

    wh = tenant.get("working_hours") or {"days": [1, 2, 3, 4, 5, 6], "start": "08:30", "end": "17:30", "slot_minutes": 30}
    allowed_days = wh.get("days", [1, 2, 3, 4, 5, 6])
    if target.isoweekday() not in allowed_days:
        return []

    slot_minutes = int(wh.get("slot_minutes", 30))
    start_dt = datetime.strptime(f"{date_str} {wh.get('start', '08:30')}", "%Y-%m-%d %H:%M")
    end_dt = datetime.strptime(f"{date_str} {wh.get('end', '17:30')}", "%Y-%m-%d %H:%M")

    res = (
        get_supabase()
        .table("appointments")
        .select("appointment_time")
        .eq("tenant_id", tenant["id"])
        .eq("appointment_date", date_str)
        .eq("status", "confirmed")
        .execute()
    )
    booked = {str(r["appointment_time"])[:5] for r in (res.data or [])}

    tz = ZoneInfo(tenant.get("timezone") or get_settings().timezone)
    now_local = datetime.now(tz).replace(tzinfo=None)

    slots: list[str] = []
    cur = start_dt
    while cur < end_dt:
        t_str = cur.strftime("%H:%M")
        if t_str not in booked and cur > now_local:
            slots.append(t_str)
        cur += timedelta(minutes=slot_minutes)
    return slots


def create_appointment(
    tenant_id: str,
    channel: str,
    external_user_id: str,
    customer_name: str,
    phone_number: str,
    service_name: str,
    appointment_date: str,
    appointment_time: str,
    notes: str = "",
) -> dict[str, Any]:
    res = (
        get_supabase()
        .table("appointments")
        .insert(
            {
                "tenant_id": tenant_id,
                "channel": channel,
                "external_user_id": external_user_id,
                "customer_name": customer_name,
                "phone_number": phone_number,
                "service_name": service_name,
                "appointment_date": appointment_date,
                "appointment_time": appointment_time,
                "status": "confirmed",
                "notes": notes,
            }
        )
        .execute()
    )
    return res.data[0] if res.data else {}


def list_appointments(tenant_id: str, date_str: str | None = None, limit: int = 15) -> list[dict[str, Any]]:
    q = (
        get_supabase()
        .table("appointments")
        .select("id, customer_name, phone_number, service_name, appointment_date, appointment_time, status, channel")
        .eq("tenant_id", tenant_id)
        .eq("status", "confirmed")
    )
    if date_str:
        q = q.eq("appointment_date", date_str).order("appointment_time")
    else:
        q = q.order("created_at", desc=True)
    res = q.limit(limit).execute()
    return res.data or []


def list_all_appointments_admin(tenant_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """Lists recent appointments across all statuses for the Clinic Admin Dashboard."""
    res = (
        get_supabase()
        .table("appointments")
        .select("id, customer_name, phone_number, service_name, appointment_date, appointment_time, status, channel, created_at")
        .eq("tenant_id", tenant_id)
        .order("appointment_date", desc=True)
        .order("appointment_time", desc=True)
        .limit(limit)
        .execute()
    )
    return res.data or []


def update_appointment_status(tenant_id: str, appointment_id: str, status: str) -> dict[str, Any] | None:
    if status not in {"confirmed", "completed", "cancelled"}:
        return None
    res = (
        get_supabase()
        .table("appointments")
        .update({"status": status})
        .eq("id", appointment_id)
        .eq("tenant_id", tenant_id)
        .execute()
    )
    return res.data[0] if res.data else None


def list_user_appointments(tenant_id: str, external_user_id: str, limit: int = 5) -> list[dict[str, Any]]:
    """Lists a specific customer's upcoming confirmed appointments."""
    today = datetime.now(ZoneInfo(get_settings().timezone)).strftime("%Y-%m-%d")
    res = (
        get_supabase()
        .table("appointments")
        .select("id, customer_name, phone_number, service_name, appointment_date, appointment_time, status")
        .eq("tenant_id", tenant_id)
        .eq("external_user_id", external_user_id)
        .eq("status", "confirmed")
        .gte("appointment_date", today)
        .order("appointment_date")
        .order("appointment_time")
        .limit(limit)
        .execute()
    )
    return res.data or []


def cancel_appointment(tenant_id: str, appointment_id: str, external_user_id: str) -> dict[str, Any] | None:
    """Cancels a customer's own confirmed appointment."""
    res = (
        get_supabase()
        .table("appointments")
        .update({"status": "cancelled"})
        .eq("id", appointment_id)
        .eq("tenant_id", tenant_id)
        .eq("external_user_id", external_user_id)
        .eq("status", "confirmed")
        .execute()
    )
    return res.data[0] if res.data else None


def list_knowledge_docs(tenant_id: str, limit: int = 40) -> list[dict[str, Any]]:
    res = (
        get_supabase()
        .table("knowledge_chunks")
        .select("id, title, content, created_at")
        .eq("tenant_id", tenant_id)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return res.data or []


def delete_knowledge_doc(tenant_id: str, doc_id: str) -> bool:
    res = (
        get_supabase()
        .table("knowledge_chunks")
        .delete()
        .eq("id", doc_id)
        .eq("tenant_id", tenant_id)
        .execute()
    )
    return bool(res.data)


DEFAULT_SERVICES_BY_INDUSTRY: dict[str, list[dict[str, Any]]] = {
    "dental_clinic": [
        {"name": "General Checkup", "description": "Full oral examination & treatment plan", "price_etb": 500, "duration_minutes": 30},
        {"name": "Teeth Cleaning (Scaling & Polishing)", "description": "Professional plaque & tartar removal", "price_etb": 1500, "duration_minutes": 45},
        {"name": "Composite Filling", "description": "Tooth-colored cavity restoration", "price_etb": 2000, "duration_minutes": 45},
        {"name": "Simple Extraction", "description": "Safe painless tooth extraction", "price_etb": 1200, "duration_minutes": 30},
        {"name": "Braces Consultation", "description": "Orthodontic evaluation & plan", "price_etb": 1000, "duration_minutes": 30},
    ],
    "eye_clinic": [
        {"name": "Comprehensive Eye Exam", "description": "Vision check, pressure test & consultation", "price_etb": 600, "duration_minutes": 30},
        {"name": "Prescription Glasses Fitting", "description": "Lens power measurement & frame guidance", "price_etb": 500, "duration_minutes": 30},
        {"name": "Cataract Consultation", "description": "Specialist screening & surgery options", "price_etb": 1000, "duration_minutes": 40},
        {"name": "Pediatric Eye Check", "description": "Gentle vision screening for children", "price_etb": 600, "duration_minutes": 30},
    ],
    "dermatology_clinic": [
        {"name": "Skin Consultation", "description": "Specialist evaluation for acne, rashes, or eczema", "price_etb": 800, "duration_minutes": 30},
        {"name": "Medical Facial / Peel", "description": "Clinical deep cleansing & skin renewal", "price_etb": 2500, "duration_minutes": 45},
        {"name": "Mole & Spot Check", "description": "Dermatoscopy screening for skin changes", "price_etb": 1000, "duration_minutes": 30},
        {"name": "Hair Loss Consultation", "description": "Scalp assessment & treatment plan", "price_etb": 1000, "duration_minutes": 30},
    ],
    "general_clinic": [
        {"name": "General Consultation", "description": "Doctor visit & initial health assessment", "price_etb": 500, "duration_minutes": 30},
        {"name": "Follow-up Visit", "description": "Review lab results & ongoing care", "price_etb": 300, "duration_minutes": 20},
        {"name": "Basic Lab Screening", "description": "Essential blood pressure & routine checks", "price_etb": 800, "duration_minutes": 30},
    ],
}


def list_tenants_admin(limit: int = 50) -> list[dict[str, Any]]:
    """Lists all active clinics (never exposing bot tokens) for the admin dashboard."""
    res = (
        get_supabase()
        .table("tenants")
        .select("id, slug, name, industry, working_hours, is_active, created_at")
        .eq("is_active", True)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return res.data or []


def create_tenant_with_defaults(
    slug: str,
    name: str,
    industry: str = "dental_clinic",
    system_prompt: str = "",
    working_hours: dict[str, Any] | None = None,
    telegram_bot_token: str | None = None,
    admin_chat_id: str | None = None,
    seed_default_services: bool = True,
) -> dict[str, Any]:
    """Creates a new clinic tenant and optionally seeds starter ETB services."""
    wh = working_hours or {"days": [1, 2, 3, 4, 5, 6], "start": "08:30", "end": "17:30", "slot_minutes": 30}
    payload: dict[str, Any] = {
        "slug": slug,
        "name": name.strip(),
        "industry": industry,
        "timezone": "Africa/Addis_Ababa",
        "working_hours": wh,
        "system_prompt": system_prompt.strip(),
        "is_active": True,
    }
    if telegram_bot_token and telegram_bot_token.strip():
        payload["telegram_bot_token"] = telegram_bot_token.strip()
    if admin_chat_id and admin_chat_id.strip():
        payload["admin_chat_id"] = admin_chat_id.strip()

    res = get_supabase().table("tenants").insert(payload).execute()
    tenant = res.data[0] if res.data else {}
    services_created = 0
    if tenant and seed_default_services:
        starters = DEFAULT_SERVICES_BY_INDUSTRY.get(industry, DEFAULT_SERVICES_BY_INDUSTRY["general_clinic"])
        svc_rows = [{**s, "tenant_id": tenant["id"], "is_active": True} for s in starters]
        get_supabase().table("services").insert(svc_rows).execute()
        services_created = len(svc_rows)

    return {
        "id": tenant.get("id"),
        "slug": tenant.get("slug"),
        "name": tenant.get("name"),
        "industry": tenant.get("industry"),
        "working_hours": tenant.get("working_hours"),
        "services_seeded": services_created,
    }
