import html
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.agent import run_receptionist_agent
from app.config import get_settings
from app.db import (
    cancel_appointment,
    clear_messages,
    get_available_slots,
    get_supabase,
    get_tenant_services,
    list_appointments,
    list_user_appointments,
    save_message,
)
from app.eth_time import format_eth_date_am, format_eth_time_am


def _md_to_tg_html(text: str) -> str:
    """Converts common Gemini Markdown (**bold**, *bullet*, `code`) into clean Telegram HTML."""
    escaped = html.escape(text or "")
    # Convert markdown bullet lines '* item' or '- item' -> '• item'
    escaped = re.sub(r"^[ \t]*[\*\-][ \t]+", "• ", escaped, flags=re.MULTILINE)
    # **bold** -> <b>bold</b>
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped, flags=re.DOTALL)
    # *bold/emphasis* (used in our own templates) -> <b>...</b>
    escaped = re.sub(r"(?<!\w)\*([^\*\n]+?)\*(?!\w)", r"<b>\1</b>", escaped)
    # `code` -> <code>code</code>
    escaped = re.sub(r"`([^`\n]+?)`", r"<code>\1</code>", escaped)
    return escaped


def _strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)


async def _tg_post(bot_token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(url, json=payload)
        return resp.json()


async def _tg_send(
    bot_token: str,
    chat_id: str,
    text: str,
    reply_markup: dict[str, Any] | None = None,
) -> bool:
    html_text = _md_to_tg_html(text)
    payload: dict[str, Any] = {"chat_id": chat_id, "text": html_text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = await _tg_post(bot_token, "sendMessage", payload)
    if res.get("ok"):
        return True
    # Safe plain-text fallback
    payload.pop("parse_mode", None)
    payload["text"] = _strip_tags(html_text)
    res2 = await _tg_post(bot_token, "sendMessage", payload)
    return bool(res2.get("ok"))


async def _tg_answer_callback(bot_token: str, callback_query_id: str, text: str = "") -> None:
    payload: dict[str, Any] = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text
    await _tg_post(bot_token, "answerCallbackQuery", payload)


async def _tg_download_voice(bot_token: str, file_id: str) -> bytes | None:
    meta = await _tg_post(bot_token, "getFile", {"file_id": file_id})
    file_path = (meta.get("result") or {}).get("file_path")
    if not file_path:
        return None
    dl_url = f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
    async with httpx.AsyncClient(timeout=25.0) as client:
        resp = await client.get(dl_url)
        return resp.content if resp.status_code == 200 else None


def _main_menu_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "🦷 አገልግሎት እና ዋጋ", "callback_data": "menu:services"},
                {"text": "📅 ቀጠሮ ያዝ", "callback_data": "menu:book"},
            ],
            [
                {"text": "📋 ቀጠሮዎቼ", "callback_data": "menu:my_appts"},
                {"text": "📍 አድራሻ እና ሰዓት", "callback_data": "menu:location"},
            ],
            [
                {"text": "👩‍⚕️ ሪሰፕሽኒስት አናግር", "callback_data": "menu:human"},
            ],
        ]
    }


def _share_phone_keyboard() -> dict[str, Any]:
    return {
        "keyboard": [[{"text": "📲 ስልክ ቁጥር ላክ / Share Phone", "request_contact": True}]],
        "resize_keyboard": True,
        "one_time_keyboard": True,
    }


async def send_due_reminders(tenant: dict[str, Any], target_date: str | None = None) -> dict[str, Any]:
    """Sends duplicate-safe Telegram reminders for confirmed appointments on target_date (default: tomorrow)."""
    settings = get_settings()
    bot_token = tenant.get("telegram_bot_token") or settings.telegram_bot_token
    if not bot_token:
        return {"ok": False, "error": "Telegram bot token not configured", "sent": 0, "skipped": 0}

    tz = ZoneInfo(tenant.get("timezone") or settings.timezone)
    if not target_date:
        target_date = (datetime.now(tz).date() + timedelta(days=1)).isoformat()

    res = (
        get_supabase()
        .table("appointments")
        .select("id, external_user_id, channel, customer_name, service_name, appointment_date, appointment_time")
        .eq("tenant_id", tenant["id"])
        .eq("appointment_date", target_date)
        .eq("status", "confirmed")
        .execute()
    )
    rows = res.data or []
    try:
        eth_date = format_eth_date_am(datetime.strptime(target_date, "%Y-%m-%d").date())
    except ValueError:
        eth_date = target_date

    sent = 0
    skipped = 0
    for r in rows:
        chat_id = str(r.get("external_user_id") or "")
        if r.get("channel") != "telegram" or not chat_id.isdigit():
            skipped += 1
            continue

        marker = f"[REMINDER_SENT:{r['id']}:{target_date}]"
        dup = (
            get_supabase()
            .table("messages")
            .select("id")
            .eq("tenant_id", tenant["id"])
            .eq("external_user_id", chat_id)
            .eq("content", marker)
            .limit(1)
            .execute()
        )
        if dup.data:
            skipped += 1
            continue

        eth_time = format_eth_time_am(str(r.get("appointment_time", ""))[:5])
        msg = (
            f"🔔 *የቀጠሮ ማስታወሻ — {tenant['name']}*\n\n"
            f"ሰላም *{r.get('customer_name', '')}*፣ ለነገ የተያዘዎትን ቀጠሮ እናስታውስዎታለን፦\n"
            f"• 🦷 *አገልግሎት:* {r.get('service_name')}\n"
            f"• 📅 *ቀን:* {eth_date}\n"
            f"• ⏰ *ሰዓት:* {eth_time}\n\n"
            "እባክዎ በጊዜ ይገኙ — መሰረዝ ከፈለጉ ከታች ያለውን ቁልፍ ይጠቀሙ።"
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "✅ እመጣለሁ (Confirm)", "callback_data": f"rem_ok:{r['id']}"},
                    {"text": "❌ ሰርዝ (Cancel)", "callback_data": f"cancel:{r['id']}"},
                ]
            ]
        }
        ok = await _tg_send(bot_token, chat_id, msg, markup)
        if ok:
            save_message(tenant["id"], "telegram", chat_id, "model", marker)
            sent += 1
        else:
            skipped += 1

    return {"ok": True, "target_date": target_date, "eth_date": eth_date, "sent": sent, "skipped": skipped, "total": len(rows)}


async def _send_welcome(bot_token: str, chat_id: str, tenant: dict[str, Any]) -> None:
    welcome = (
        f"እንኳን ወደ *{tenant['name']}* በደህና መጡ! 🦷✨\n\n"
        "ከታች ያሉትን ቁልፎች በመንካት ወይም በአማርኛ፣ በAfaan Oromoo ወይም በEnglish — "
        "*በጽሑፍም ሆነ በድምጽ (Voice)* መጠየቅ ይችላሉ።\n\n"
        "ምን ልርዳዎ? / Akkamitti isin gargaaru? / How can I help?"
    )
    await _tg_send(bot_token, chat_id, welcome, _main_menu_keyboard())


async def _handle_services_menu(bot_token: str, chat_id: str, tenant: dict[str, Any], start_booking: bool = False) -> None:
    services = get_tenant_services(tenant["id"])
    if not services:
        await _tg_send(bot_token, chat_id, "ለጊዜው አገልግሎቶች አልተዘረዘሩም።", _main_menu_keyboard())
        return

    if start_booking:
        buttons = []
        for idx, s in enumerate(services):
            price = f"{int(float(s['price_etb'])):,}"
            buttons.append([{"text": f"🦷 {s['name']} — {price} ETB", "callback_data": f"book_svc:{idx}"}])
        buttons.append([{"text": "🔙 ዋና ማውጫ", "callback_data": "menu:home"}])
        await _tg_send(
            bot_token,
            chat_id,
            "📅 *የሚፈልጉትን አገልግሎት ይምረጡ፦*",
            {"inline_keyboard": buttons},
        )
        return

    lines = [f"🦷 *{tenant['name']} — አገልግሎቶች እና ዋጋ*", "━━━━━━━━━━━━━━"]
    for s in services:
        price = f"{int(float(s['price_etb'])):,}"
        lines.append(f"• *{s['name']}* — {price} ETB ({s['duration_minutes']} ደቂቃ)\n  {s.get('description', '')}")
    markup = {
        "inline_keyboard": [
            [{"text": "📅 አሁን ቀጠሮ ያዝ", "callback_data": "menu:book"}],
            [{"text": "🔙 ዋና ማውጫ", "callback_data": "menu:home"}],
        ]
    }
    await _tg_send(bot_token, chat_id, "\n".join(lines), markup)


async def _handle_date_picker(bot_token: str, chat_id: str, tenant: dict[str, Any], svc_idx: int) -> None:
    services = get_tenant_services(tenant["id"])
    if svc_idx >= len(services):
        await _handle_services_menu(bot_token, chat_id, tenant, start_booking=True)
        return
    svc = services[svc_idx]
    tz = ZoneInfo(tenant.get("timezone") or get_settings().timezone)
    today = datetime.now(tz).date()

    buttons = []
    labels = ["ዛሬ", "ነገ", "ከነገ ወዲያ", "ከ3 ቀን በኋላ"]
    for offset in range(4):
        d = today + timedelta(days=offset)
        slots = get_available_slots(tenant, d.isoformat())
        if not slots:
            continue
        eth = format_eth_date_am(d)
        buttons.append([
            {
                "text": f"📆 {labels[offset]} — {eth} ({len(slots)} ክፍት)",
                "callback_data": f"book_dt:{svc_idx}:{d.isoformat()}",
            }
        ])

    if not buttons:
        await _tg_send(bot_token, chat_id, "ለሚቀጥሉት 4 ቀናት ክፍት ሰዓት የለም። እባክዎ ሪሰፕሽኒስት ያናግሩ።", _main_menu_keyboard())
        return

    buttons.append([{"text": "🔙 አገልግሎት ቀይር", "callback_data": "menu:book"}])
    await _tg_send(
        bot_token,
        chat_id,
        f"🦷 *{svc['name']}*\n\n📅 *ቀን ይምረጡ፦*",
        {"inline_keyboard": buttons},
    )


async def _handle_time_picker(
    bot_token: str,
    chat_id: str,
    tenant: dict[str, Any],
    svc_idx: int,
    date_str: str,
) -> None:
    services = get_tenant_services(tenant["id"])
    if svc_idx >= len(services):
        await _handle_services_menu(bot_token, chat_id, tenant, start_booking=True)
        return
    svc = services[svc_idx]
    slots = get_available_slots(tenant, date_str)
    if not slots:
        await _tg_send(bot_token, chat_id, "በዚህ ቀን ክፍት ሰዓት አልቀረም። እባክዎ ሌላ ቀን ይምረጡ።", _main_menu_keyboard())
        return

    eth_date = format_eth_date_am(datetime.strptime(date_str, "%Y-%m-%d").date())
    buttons: list[list[dict[str, str]]] = []
    row: list[dict[str, str]] = []
    for t in slots[:12]:
        row.append({"text": f"🕐 {format_eth_time_am(t)}", "callback_data": f"book_tm:{svc_idx}:{date_str}:{t}"})
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([{"text": "🔙 ቀን ቀይር", "callback_data": f"book_svc:{svc_idx}"}])

    await _tg_send(
        bot_token,
        chat_id,
        f"🦷 *{svc['name']}*\n📅 *{eth_date}*\n\n⏰ *የሚመጥንዎትን ሰዓት ይምረጡ፦*",
        {"inline_keyboard": buttons},
    )


async def _handle_time_selected(
    bot_token: str,
    chat_id: str,
    tenant: dict[str, Any],
    svc_idx: int,
    date_str: str,
    time_24h: str,
) -> None:
    services = get_tenant_services(tenant["id"])
    if svc_idx >= len(services):
        await _handle_services_menu(bot_token, chat_id, tenant, start_booking=True)
        return
    svc = services[svc_idx]
    eth_date = format_eth_date_am(datetime.strptime(date_str, "%Y-%m-%d").date())
    eth_time = format_eth_time_am(time_24h)

    save_message(
        tenant["id"],
        "telegram",
        chat_id,
        "user",
        f"I selected service '{svc['name']}', date {date_str} ({eth_date}), time {time_24h} ({eth_time}).",
    )
    save_message(
        tenant["id"],
        "telegram",
        chat_id,
        "model",
        f"Great! You selected {svc['name']} on {eth_date} ({date_str}) at {eth_time}. Asking for your full name and phone number to confirm.",
    )

    msg = (
        f"✅ *የመረጡት ቀጠሮ፦*\n"
        f"• 🦷 *አገልግሎት:* {svc['name']}\n"
        f"• 📅 *ቀን:* {eth_date}\n"
        f"• ⏰ *ሰዓት:* {eth_time}\n\n"
        "ቀጠሮዎን ለማረጋገጥ እባክዎ *ሙሉ ስምዎን* እና *ስልክ ቁጥርዎን* ይጻፉ (ወይም ከታች ያለውን *📲 ስልክ ቁጥር ላክ* ቁልፍ ይንኩ)።"
    )
    await _tg_send(bot_token, chat_id, msg, _share_phone_keyboard())


async def _handle_my_appointments(bot_token: str, chat_id: str, tenant: dict[str, Any]) -> None:
    rows = list_user_appointments(tenant["id"], chat_id, limit=5)
    if not rows:
        await _tg_send(
            bot_token,
            chat_id,
            "📋 *ቀጠሮዎቼ*\n\nለአሁን የተያዘ ቀጠሮ የለዎትም።",
            {
                "inline_keyboard": [
                    [{"text": "📅 አዲስ ቀጠሮ ያዝ", "callback_data": "menu:book"}],
                    [{"text": "🔙 ዋና ማውጫ", "callback_data": "menu:home"}],
                ]
            },
        )
        return

    lines = ["📋 *የሚመጡ ቀጠሮዎቼ*", "━━━━━━━━━━━━━━"]
    buttons = []
    for i, r in enumerate(rows, start=1):
        try:
            eth_d = format_eth_date_am(datetime.strptime(r["appointment_date"], "%Y-%m-%d").date())
        except ValueError:
            eth_d = r["appointment_date"]
        eth_t = format_eth_time_am(str(r["appointment_time"])[:5])
        lines.append(f"{i}. *{r['service_name']}*\n   📅 {eth_d}\n   ⏰ {eth_t}")
        buttons.append([{"text": f"❌ #{i} ሰርዝ ({r['service_name']})", "callback_data": f"cancel:{r['id']}"}])
    buttons.append([{"text": "🔙 ዋና ማውጫ", "callback_data": "menu:home"}])
    await _tg_send(bot_token, chat_id, "\n".join(lines), {"inline_keyboard": buttons})


async def _handle_location(bot_token: str, chat_id: str, tenant: dict[str, Any]) -> None:
    wh = tenant.get("working_hours") or {"start": "08:30", "end": "17:30"}
    start_eth = format_eth_time_am(wh.get("start", "08:30"))
    end_eth = format_eth_time_am(wh.get("end", "17:30"))
    text = (
        f"📍 *{tenant['name']} — አድራሻ እና የሥራ ሰዓት*\n"
        "━━━━━━━━━━━━━━\n"
        f"• *ሰዓት:* {start_eth} – {end_eth}\n"
        f"• *ቀናት:* ሰኞ – ቅዳሜ\n"
        "• *መረጃ:* ዝርዝር አድራሻ ለመጠየቅ ወይም ሪሰፕሽኒስት ለማናገር ከታች ያሉትን ቁልፎች ይጠቀሙ።"
    )
    lat = wh.get("lat")
    lng = wh.get("lng")
    if lat and lng:
        await _tg_post(bot_token, "sendLocation", {"chat_id": chat_id, "latitude": lat, "longitude": lng})
    await _tg_send(
        bot_token,
        chat_id,
        text,
        {
            "inline_keyboard": [
                [{"text": "📅 ቀጠሮ ያዝ", "callback_data": "menu:book"}],
                [{"text": "👩‍⚕️ ሪሰፕሽኒስት አናግር", "callback_data": "menu:human"}],
                [{"text": "🔙 ዋና ማውጫ", "callback_data": "menu:home"}],
            ]
        },
    )


async def handle_telegram_update(tenant: dict[str, Any], update: dict[str, Any]) -> None:
    settings = get_settings()
    bot_token = tenant.get("telegram_bot_token") or settings.telegram_bot_token
    admin_chat_id = str(tenant.get("admin_chat_id") or settings.admin_chat_id or "")

    if not bot_token:
        return

    cb = update.get("callback_query")
    if cb:
        cb_id = cb.get("id", "")
        data = cb.get("data", "")
        cb_msg = cb.get("message") or {}
        chat_id = str((cb_msg.get("chat") or {}).get("id") or "")
        user_info = cb.get("from") or {}
        user_name = " ".join(p for p in [user_info.get("first_name", ""), user_info.get("last_name", "")] if p).strip() or "Customer"

        await _tg_answer_callback(bot_token, cb_id)
        if not chat_id:
            return

        if data == "menu:home":
            await _send_welcome(bot_token, chat_id, tenant)
        elif data == "menu:services":
            await _handle_services_menu(bot_token, chat_id, tenant, start_booking=False)
        elif data == "menu:book":
            await _handle_services_menu(bot_token, chat_id, tenant, start_booking=True)
        elif data == "menu:my_appts":
            await _handle_my_appointments(bot_token, chat_id, tenant)
        elif data == "menu:location":
            await _handle_location(bot_token, chat_id, tenant)
        elif data == "menu:human":
            await _tg_send(
                bot_token,
                chat_id,
                "👩‍⚕️ መልዕክትዎን ለሪሰፕሽኒስታችን አስተላልፈናል — በቅርቡ ያናግሩዎታል።",
                _main_menu_keyboard(),
            )
            if admin_chat_id:
                await _tg_send(
                    bot_token,
                    admin_chat_id,
                    f"📞 *Human Handoff Request — {tenant['name']}*\n"
                    f"👤 *Customer:* {user_name}\n"
                    f"💬 *Telegram Chat ID:* `{chat_id}`",
                )
        elif data.startswith("rem_ok:"):
            await _tg_send(bot_token, chat_id, "✅ እናመሰግናለን! በቀጠሮዎ ሰዓት በጉጉት እንጠብቃለን።", _main_menu_keyboard())
            if admin_chat_id:
                await _tg_send(bot_token, admin_chat_id, f"✅ *Patient Confirmed Attendance*\n👤 {user_name} (`{chat_id}`)")
        elif data.startswith("book_svc:"):
            svc_idx = int(data.split(":")[1])
            await _handle_date_picker(bot_token, chat_id, tenant, svc_idx)
        elif data.startswith("book_dt:"):
            _, svc_idx_s, date_str = data.split(":")
            await _handle_time_picker(bot_token, chat_id, tenant, int(svc_idx_s), date_str)
        elif data.startswith("book_tm:"):
            _, svc_idx_s, date_str, time_24h = data.split(":", 3)
            await _handle_time_selected(bot_token, chat_id, tenant, int(svc_idx_s), date_str, time_24h)
        elif data.startswith("cancel:"):
            appt_id = data.split(":", 1)[1]
            cancelled = cancel_appointment(tenant["id"], appt_id, chat_id)
            if cancelled:
                await _tg_send(bot_token, chat_id, "✅ ቀጠሮዎ ተሰርዟል።", _main_menu_keyboard())
                if admin_chat_id:
                    await _tg_send(
                        bot_token,
                        admin_chat_id,
                        f"❌ *Appointment Cancelled — {tenant['name']}*\n"
                        f"👤 {cancelled.get('customer_name')} — {cancelled.get('service_name')}\n"
                        f"📅 {cancelled.get('appointment_date')} ⏰ {format_eth_time_am(str(cancelled.get('appointment_time', ''))[:5])}",
                    )
            else:
                await _tg_send(bot_token, chat_id, "ቀጠሮው ቀድሞ ተሰርዟል ወይም አልተገኘም።", _main_menu_keyboard())
        return

    msg = update.get("message")
    if not msg:
        return

    chat_id = str((msg.get("chat") or {}).get("id") or "")
    if not chat_id:
        return

    text = (msg.get("text") or "").strip()
    contact = msg.get("contact")
    voice = msg.get("voice")

    if contact and contact.get("phone_number"):
        name = " ".join(p for p in [contact.get("first_name", ""), contact.get("last_name", "")] if p).strip()
        text = f"My phone number is {contact['phone_number']}" + (f" and my name is {name}." if name else ".")

    if text == "/start" or text == "/menu":
        clear_messages(tenant["id"], chat_id)
        await _send_welcome(bot_token, chat_id, tenant)
        return

    if text == "/reset":
        clear_messages(tenant["id"], chat_id)
        await _tg_send(bot_token, chat_id, "ውይይቱ ታድሷል! / Conversation reset.", _main_menu_keyboard())
        return

    if admin_chat_id and chat_id == admin_chat_id:
        if text == "/today":
            tz = ZoneInfo(tenant.get("timezone") or settings.timezone)
            today_dt = datetime.now(tz).date()
            rows = list_appointments(tenant["id"], date_str=today_dt.isoformat(), limit=30)
            await _tg_send(
                bot_token,
                chat_id,
                _format_appointments(f"የዛሬ ቀጠሮዎች ({format_eth_date_am(today_dt)})", rows),
            )
            return
        if text == "/all":
            rows = list_appointments(tenant["id"], limit=10)
            await _tg_send(bot_token, chat_id, _format_appointments("Latest 10 Appointments", rows))
            return

    await _tg_post(bot_token, "sendChatAction", {"chat_id": chat_id, "action": "typing"})

    audio_bytes: bytes | None = None
    if voice and voice.get("file_id"):
        audio_bytes = await _tg_download_voice(bot_token, voice["file_id"])

    if not text and not audio_bytes:
        await _tg_send(bot_token, chat_id, "Please send a text or voice message. / እባክዎ ጽሑፍ ወይም ድምጽ ይላኩ።", _main_menu_keyboard())
        return

    result = run_receptionist_agent(
        tenant=tenant,
        channel="telegram",
        external_user_id=chat_id,
        user_text=text or None,
        audio_bytes=audio_bytes,
        audio_mime_type=voice.get("mime_type", "audio/ogg") if voice else "audio/ogg",
    )

    await _tg_send(bot_token, chat_id, result.reply)

    if admin_chat_id:
        for alert in result.admin_alerts:
            await _tg_send(bot_token, admin_chat_id, alert)


def _format_appointments(title: str, rows: list[dict[str, Any]]) -> str:
    if not rows:
        return f"*{title}*\n\nለአሁን የተያዘ ቀጠሮ የለም።"
    lines = [f"*{title}*", "━━━━━━━━━━━━━━"]
    for i, r in enumerate(rows, start=1):
        try:
            eth_d = format_eth_date_am(datetime.strptime(r["appointment_date"], "%Y-%m-%d").date())
        except ValueError:
            eth_d = r["appointment_date"]
        eth_t = format_eth_time_am(str(r["appointment_time"])[:5])
        lines.append(
            f"{i}. *{r['customer_name']}* — {r['service_name']}\n"
            f"   📅 {eth_d}\n"
            f"   ⏰ {eth_t} | 📞 {r['phone_number']}"
        )
    return "\n".join(lines)
