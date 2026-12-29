-- Selam AI: Multi-Tenant PostgreSQL + pgvector RAG Schema
-- Run once in Supabase SQL Editor (https://supabase.com/dashboard)

CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Tenants (Each clinic / business is a tenant)
CREATE TABLE IF NOT EXISTS public.tenants (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    industry TEXT NOT NULL DEFAULT 'dental_clinic',
    timezone TEXT NOT NULL DEFAULT 'Africa/Addis_Ababa',
    working_hours JSONB NOT NULL DEFAULT '{"days": [1,2,3,4,5,6], "start": "08:30", "end": "17:30", "slot_minutes": 30}'::jsonb,
    system_prompt TEXT NOT NULL DEFAULT '',
    telegram_bot_token TEXT,
    admin_chat_id TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Services & Pricing
CREATE TABLE IF NOT EXISTS public.services (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    price_etb NUMERIC(10,2),
    duration_minutes INT NOT NULL DEFAULT 30,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

-- 3. Appointments (prevents double-booking with unique partial index)
CREATE TABLE IF NOT EXISTS public.appointments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    channel TEXT NOT NULL DEFAULT 'telegram',
    external_user_id TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    phone_number TEXT NOT NULL,
    service_name TEXT NOT NULL,
    appointment_date DATE NOT NULL,
    appointment_time TEXT NOT NULL, -- "HH:MM" 24-hour
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'cancelled', 'completed')),
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uniq_active_slot
    ON public.appointments (tenant_id, appointment_date, appointment_time)
    WHERE status = 'confirmed';

-- 4. Conversation Memory
CREATE TABLE IF NOT EXISTS public.messages (
    id BIGSERIAL PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    channel TEXT NOT NULL DEFAULT 'telegram',
    external_user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'model')),
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_messages_lookup
    ON public.messages (tenant_id, external_user_id, id DESC);

-- 5. RAG Knowledge Chunks (768-dim for Gemini text-embedding-004)
CREATE TABLE IF NOT EXISTS public.knowledge_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id UUID NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding vector(768),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_knowledge_tenant
    ON public.knowledge_chunks (tenant_id);

-- Semantic similarity search function called by FastAPI RAG service
CREATE OR REPLACE FUNCTION public.match_knowledge_chunks(
    p_tenant_id UUID,
    p_query_embedding vector(768),
    p_match_count INT DEFAULT 4,
    p_match_threshold FLOAT DEFAULT 0.35
)
RETURNS TABLE (
    id UUID,
    title TEXT,
    content TEXT,
    similarity FLOAT
)
LANGUAGE plpgsql
AS $$
BEGIN
    RETURN QUERY
    SELECT
        kc.id,
        kc.title,
        kc.content,
        1 - (kc.embedding <=> p_query_embedding) AS similarity
    FROM public.knowledge_chunks kc
    WHERE kc.tenant_id = p_tenant_id
      AND kc.embedding IS NOT NULL
      AND (1 - (kc.embedding <=> p_query_embedding)) >= p_match_threshold
    ORDER BY kc.embedding <=> p_query_embedding
    LIMIT p_match_count;
END;
$$;

-- 6. Seed Default Demo Tenant: Smile Dental Clinic
INSERT INTO public.tenants (slug, name, industry, system_prompt)
VALUES (
    'smile-dental',
    'Smile Dental Clinic',
    'dental_clinic',
    'Location: Bole Road, Addis Ababa, Ethiopia (Demo Clinic). Working Hours: Monday to Saturday, 8:30 AM - 6:00 PM EAT (closed Sunday). Always be warm, concise, and helpful.'
)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO public.services (tenant_id, name, description, price_etb, duration_minutes)
SELECT t.id, s.name, s.description, s.price_etb, s.duration_minutes
FROM public.tenants t
CROSS JOIN (VALUES
    ('General Checkup & Consultation', 'Full oral examination and treatment plan', 500, 30),
    ('Teeth Cleaning (Scaling & Polishing)', 'Ultrasonic plaque removal and polishing', 1500, 45),
    ('Composite Tooth Filling', 'Tooth-colored cavity restoration', 2000, 45),
    ('Simple Tooth Extraction', 'Safe painless extraction with local anesthesia', 1200, 30),
    ('Teeth Whitening', 'In-clinic brightening session', 6000, 60),
    ('Braces Consultation', 'Orthodontic evaluation and cost breakdown', 1000, 30)
) AS s(name, description, price_etb, duration_minutes)
WHERE t.slug = 'smile-dental'
  AND NOT EXISTS (SELECT 1 FROM public.services WHERE tenant_id = t.id);
