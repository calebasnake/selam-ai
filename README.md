# Selam AI — Multi-Tenant AI Receptionist & RAG SaaS

A modern, portfolio-grade, trilingual (**Amharic / Afaan Oromoo / English**) AI Receptionist & Booking SaaS built with **Python 3.12**, **FastAPI**, **Google Gemini API (`google-genai`)**, **Supabase (`PostgreSQL + pgvector`)**, and **Telegram Webhooks**.

## Architecture

```
Customer (Telegram Text / Voice Note / Web API)
        │
        ▼
  FastAPI Webhook Server  (/webhook/telegram/{tenant_slug})
        │
        ├── 1. Tenant Context & Guardrails (Supabase)
        ├── 2. RAG Semantic Search (pgvector + Gemini Embeddings)
        ├── 3. Conversation Memory (last 10 turns)
        ├── 4. Gemini 2.5 Flash + Tool Calling:
        │       • check_available_slots(date)
        │       • book_appointment(name, phone, service, date, time)
        │       • search_knowledge_base(query)
        │       • escalate_to_human(reason, customer_summary)
        └── 5. Response + Instant Admin Notification Alert
```

## Key Features
- **Multi-Tenant SaaS**: One deployment serves multiple clinics/businesses (`tenants` table).
- **Real RAG (`pgvector`)**: Semantic vector search over clinic services, pricing, policies, and FAQs.
- **Real Function Calling**: Prevents double-booking by checking real DB slots before saving.
- **Voice Note Support**: Customers can send Amharic/Oromo/English Telegram voice notes; Gemini listens and responds natively.
- **Deterministic Safety Rules**: Never diagnoses medical conditions; escalates complex or urgent cases to a human receptionist.
- **Zero Hardcoded Secrets**: Strictly configured via Pydantic Settings & `.env`.

## Quick Start (Local)

1. Run `sql/001_schema.sql` in your Supabase **SQL Editor**.
2. Copy `.env.example` to `.env` and fill in your keys.
3. Start the server:
   ```cmd
   .venv\Scripts\activate
   uvicorn app.main:app --reload --port 8000
   ```
4. Open interactive API docs at `http://localhost:8000/docs`.

## Seed Knowledge Base (RAG)
Send a POST request to `/api/v1/tenants/smile-dental/knowledge` (via `/docs` or curl) with `{"title": "...", "content": "..."}` to embed and store clinic documents in `pgvector`.
