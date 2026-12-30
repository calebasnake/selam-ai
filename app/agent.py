from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from google.genai import types

from app.config import get_settings
from app.db import (
    create_appointment,
    get_available_slots,
    get_recent_messages,
    get_tenant_services,
    save_message,
)
from app.eth_time import format_eth_date_am, format_eth_time_am
from app.rag import get_genai_client, search_knowledge_base


@dataclass
class AgentResult:
    reply: str
    admin_alerts: list[str] = field(default_factory=list)


def _build_system_prompt(
    tenant: dict[str, Any],
    services: list[dict[str, Any]],
    rag_docs: list[dict[str, Any]],
) -> str:
    tz = ZoneInfo(tenant.get("timezone") or get_settings().timezone)
    now = datetime.now(tz)
    today_date = now.date()
    tomorrow_date = today_date + timedelta(days=1)

    today_eth = format_eth_date_am(today_date)
    tomorrow_eth = format_eth_date_am(tomorrow_date)
    now_eth_time = format_eth_time_am(now.strftime("%H:%M"))

    services_block = "\n".join(
        f"- {s['name']}: {s['price_etb']} ETB ({s['duration_minutes']} min) — {s['description']}"
        for s in services
    ) or "- Ask the user which service they need; contact reception for exact pricing."

    evidence_block = "\n".join(
        f"[{d.get('title', 'Doc')}]: {d.get('content', '')}" for d in rag_docs
    ) or "None retrieved for this message."

    return f"""You are the official AI Receptionist for {tenant['name']} ({tenant['industry']}).
EXACT VERIFIED DATE & TIME (NEVER calculate or guess the Ethiopian date yourself — copy these verbatim!):
- Today (ዛሬ / har'a): {today_date.strftime('%Y-%m-%d')} ({today_date.strftime('%A')}) | {today_eth}
- Tomorrow (ነገ / bor): {tomorrow_date.strftime('%Y-%m-%d')} ({tomorrow_date.strftime('%A')}) | {tomorrow_eth}
- Current time (አሁን): {now_eth_time} EAT (UTC+3)

TENANT CONTEXT:
{tenant.get('system_prompt', '')}

OFFICIAL SERVICES & STARTING PRICES:
{services_block}

RETRIEVED KNOWLEDGE BASE EVIDENCE (RAG):
{evidence_block}

CORE BEHAVIOR & SAFETY GUARDRAILS:
1. Language Match: ALWAYS reply in the exact language the customer used — Amharic (አማርኛ), Afaan Oromoo, or English.
2. Tone: Warm, respectful, concise, like a real Ethiopian clinic receptionist (short readable paragraphs or clean bullet points).
3. Grounding: NEVER invent prices, doctor names, or promises not listed in Official Services or Retrieved Knowledge Base Evidence. Use `search_kb` if you need extra policy/FAQ details.
4. Safety Boundary: NEVER diagnose medical conditions or prescribe medication. For non-dental medical pain, emergencies, severe bleeding, or complex clinical questions, advise urgent in-person care with the right doctor and call `escalate_to_human`.
5. Ethiopian Time Rule (VERY IMPORTANT):
   - Convert Amharic/Ethiopian time to 24h EAT (UTC+3):
     * ከጠዋቱ: 1=07:00, 2=08:00, 3=09:00, 4=10:00, 5=11:00
     * ከሰዓት: 6=12:00, 7=13:00, 8=14:00, 9=15:00, 10=16:00, 11=17:00
   - NEVER write "AM" for afternoon hours like 14:30 or 15:00! Always copy the exact `eth_time` labels returned by `check_available_slots` (e.g. `ከሰዓት 8:30 (14:30)`).
6. Booking Workflow:
   - IMMEDIATELY call `check_available_slots` for the requested date before answering about availability. NEVER guess availability and NEVER say "please wait while I check".
   - To complete a booking, collect: customer_name, phone_number, service_name, appointment_date (YYYY-MM-DD), appointment_time (HH:MM 24h).
   - Ask naturally for only the missing details (1-2 at a time).
   - Once all 5 details are confirmed and the slot is open, call `book_appointment`.
"""


def run_receptionist_agent(
    tenant: dict[str, Any],
    channel: str,
    external_user_id: str,
    user_text: str | None = None,
    audio_bytes: bytes | None = None,
    audio_mime_type: str = "audio/ogg",
) -> AgentResult:
    """Runs the 5-stage orchestration pipeline with Gemini Function Calling & RAG."""
    settings = get_settings()
    client = get_genai_client()
    tenant_id = tenant["id"]
    alerts: list[str] = []

    # 1. Load structured context + RAG evidence
    services = get_tenant_services(tenant_id)
    history = get_recent_messages(tenant_id, external_user_id, limit=10)
    rag_docs = search_knowledge_base(tenant_id, user_text, match_count=4) if user_text else []

    # 2. Define tenant-scoped Tools (real Function Calling!)
    def check_available_slots(date: str) -> dict[str, Any]:
        """Check available open appointment times for a given YYYY-MM-DD date."""
        slots = get_available_slots(tenant, date)
        try:
            g_date = datetime.strptime(date, "%Y-%m-%d").date()
            eth_date = format_eth_date_am(g_date)
        except ValueError:
            eth_date = date
        formatted_slots = [
            {"time_24h": s, "eth_time": format_eth_time_am(s)} for s in slots
        ]
        return {
            "date": date,
            "ethiopian_date": eth_date,
            "available_slots": formatted_slots,
            "count": len(slots),
        }

    def book_appointment(
        customer_name: str,
        phone_number: str,
        service_name: str,
        appointment_date: str,
        appointment_time: str,
    ) -> dict[str, Any]:
        """Book a confirmed appointment after checking slot availability."""
        clean_time = appointment_time.strip()[:5]
        open_slots = get_available_slots(tenant, appointment_date)
        if clean_time not in open_slots:
            return {
                "ok": False,
                "error": f"Slot {clean_time} on {appointment_date} is not available.",
                "available_slots": [
                    {"time_24h": s, "eth_time": format_eth_time_am(s)} for s in open_slots[:10]
                ],
            }
        try:
            row = create_appointment(
                tenant_id=tenant_id,
                channel=channel,
                external_user_id=external_user_id,
                customer_name=customer_name,
                phone_number=phone_number,
                service_name=service_name,
                appointment_date=appointment_date,
                appointment_time=clean_time,
            )
            try:
                eth_date = format_eth_date_am(datetime.strptime(appointment_date, "%Y-%m-%d").date())
            except ValueError:
                eth_date = appointment_date
            eth_time = format_eth_time_am(clean_time)
            alerts.append(
                f"🔔 *New Appointment — {tenant['name']}*\n"
                f"👤 *Name:* {customer_name}\n"
                f"📞 *Phone:* {phone_number}\n"
                f"🦷 *Service:* {service_name}\n"
                f"📅 *Date:* {eth_date} ({appointment_date})\n"
                f"⏰ *Time:* {eth_time}\n"
                f"💬 *Channel:* {channel}"
            )
            return {
                "ok": True,
                "ethiopian_date": eth_date,
                "eth_time": eth_time,
                "appointment": row,
            }
        except Exception as exc:
            return {"ok": False, "error": f"Could not save appointment: {exc}"}

    def search_kb(query: str) -> dict[str, Any]:
        """Search the clinic's verified FAQ, policy, and treatment knowledge base."""
        hits = search_knowledge_base(tenant_id, query, match_count=4)
        return {"results": [{"title": h.get("title"), "content": h.get("content")} for h in hits]}

    def escalate_to_human(reason: str, customer_summary: str) -> dict[str, Any]:
        """Notify a human receptionist to take over for urgent or complex questions."""
        alerts.append(
            f"⚠️ *Human Handoff Needed — {tenant['name']}*\n"
            f"📌 *Reason:* {reason}\n"
            f"📝 *Summary:* {customer_summary}\n"
            f"💬 *User:* {channel} (`{external_user_id}`)"
        )
        return {"ok": True, "message": "Human receptionist has been notified."}

    # 3. Build conversation contents (text + optional voice note!)
    contents: list[types.Content] = []
    for m in history:
        role = "model" if m["role"] == "model" else "user"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=m["content"])]))

    user_parts: list[types.Part] = []
    if audio_bytes:
        user_parts.append(types.Part.from_bytes(data=audio_bytes, mime_type=audio_mime_type))
        user_parts.append(
            types.Part.from_text(
                text=user_text or "Listen carefully to this customer voice message and reply naturally in the exact same language."
            )
        )
    else:
        user_parts.append(types.Part.from_text(text=user_text or ""))

    contents.append(types.Content(role="user", parts=user_parts))

    # 4. Call Gemini with automatic tool calling loop via Chat
    config = types.GenerateContentConfig(
        system_instruction=_build_system_prompt(tenant, services, rag_docs),
        temperature=0.35,
        tools=[check_available_slots, book_appointment, search_kb, escalate_to_human],
    )

    chat = client.chats.create(
        model=settings.gemini_model,
        config=config,
        history=contents[:-1],
    )
    response = chat.send_message(user_parts)

    reply_text = (response.text or "").strip()
    if not reply_text:
        reply_text = "እንዴት ልርዳዎ? / Akkamitti isin gargaaru? / How can I help you today?"

    # 5. Persist dialogue memory
    stored_user = user_text if user_text else "[Voice message]"
    save_message(tenant_id, channel, external_user_id, "user", stored_user)
    save_message(tenant_id, channel, external_user_id, "model", reply_text)

    return AgentResult(reply=reply_text, admin_alerts=alerts)
