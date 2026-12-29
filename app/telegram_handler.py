from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from app.agent import run_receptionist_agent
from app.config import get_settings
from app.db import clear_messages, list_appointments


async def _tg_post(bot_token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(url, json=payload)
        return resp.json()


async def _tg_send(bot_token: str, chat_id: str, text: str, reply_markup: dict[str, Any] | None = None) -> None:
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = await _tg_post(bot_token, "sendMessage", payload)
    if not res.get("ok"):
        payload.pop("parse_mode", None)
        await _tg_post(bot_token, "sendMessage", payload)


async def _tg_download_voice(bot_token: str, file_id: str) -> bytes | None:
    meta = await _tg_post(bot_token, "getFile", {"file_id": file_id})
    file_path = (meta.get("result") or {}).get("file_path")
    if not file_path:
        return None
    dl_url = f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
    async with httpx.AsyncClient(timeout=25.0) as client:
        resp = await client.get(dl_url)
        return resp.content if resp.status_code == 200 else None


async def handle_telegram_update(tenant: dict[str, Any], update: dict[str, Any]) -> None:
    settings = get_settings()
    bot_token = tenant.get("telegram_bot_token") or settings.telegram_bot_token
    admin_chat_id = str(tenant.get("admin_chat_id") or settings.admin_chat_id or "")

    if not bot_token:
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

    # Handle shared contact button
    if contact and contact.get("phone_number"):
        name = " ".join(p for p in [contact.get("first_name", ""), contact.get("last_name", "")] if p).strip()
        text = f"My phone number is {contact['phone_number']}" + (f" and my name is {name}." if name else ".")

    # Commands
    if text == "/start":
        clear_messages(tenant["id"], chat_id)
        welcome = (
            f"እንኳን ወደ *{tenant['name']}* በደህና መጡ! 🦷✨\n\n"
            "በአማርኛ፣ በAfaan Oromoo ወይም በEnglish — *በጽሑፍም ሆነ በድምጽ (Voice)* መጠየቅ ይችላሉ፦\n"
            "• ዋጋዎችና አገልግሎቶች\n"
            "• ክፍት የቀጠሮ ሰዓቶችን ማየትና መያዝ\n"
            "• አድራሻና የሥራ ሰዓት\n\n"
            "ምን ልርዳዎ? / Akkamitti isin gargaaru? / How can I help you?"
        )
        keyboard = {
            "keyboard": [[{"text": "📲 Share Phone / ስልክ ቁጥር ላክ", "request_contact": True}]],
            "resize_keyboard": True,
            "one_time_keyboard": True,
        }
        await _tg_send(bot_token, chat_id, welcome, keyboard)
        return

    if text == "/reset":
        clear_messages(tenant["id"], chat_id)
        await _tg_send(bot_token, chat_id, "ውይይቱ ታድሷል! / Conversation reset.")
        return

    # Admin-only schedule commands
    if admin_chat_id and chat_id == admin_chat_id:
        if text == "/today":
            tz = ZoneInfo(tenant.get("timezone") or settings.timezone)
            today = datetime.now(tz).strftime("%Y-%m-%d")
            rows = list_appointments(tenant["id"], date_str=today, limit=30)
            await _tg_send(bot_token, chat_id, _format_appointments(f"Today's Appointments ({today})", rows))
            return
        if text == "/all":
            rows = list_appointments(tenant["id"], limit=10)
            await _tg_send(bot_token, chat_id, _format_appointments("Latest 10 Appointments", rows))
            return

    # Show typing indicator
    await _tg_post(bot_token, "sendChatAction", {"chat_id": chat_id, "action": "typing"})

    audio_bytes: bytes | None = None
    if voice and voice.get("file_id"):
        audio_bytes = await _tg_download_voice(bot_token, voice["file_id"])

    if not text and not audio_bytes:
        await _tg_send(bot_token, chat_id, "Please send a text or voice message. / እባክዎ ጽሑፍ ወይም ድምጽ ይላኩ።")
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
        return f"*{title}*\n\nNo appointments found."
    lines = [f"*{title}*", "━━━━━━━━━━━━━━"]
    for i, r in enumerate(rows, start=1):
        lines.append(
            f"{i}. *{r['customer_name']}* — {r['service_name']}\n"
            f"   📅 {r['appointment_date']}  ⏰ {r['appointment_time']} | 📞 {r['phone_number']}"
        )
    return "\n".join(lines)
