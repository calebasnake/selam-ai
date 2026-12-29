from typing import Any

from google import genai
from google.genai import types

from app.config import get_settings
from app.db import get_supabase

_genai_client: genai.Client | None = None


def get_genai_client() -> genai.Client:
    global _genai_client
    if _genai_client is None:
        _genai_client = genai.Client(api_key=get_settings().gemini_api_key)
    return _genai_client


def embed_text(text: str, task_type: str = "RETRIEVAL_DOCUMENT") -> list[float]:
    settings = get_settings()
    client = get_genai_client()
    response = client.models.embed_content(
        model=settings.gemini_embed_model,
        contents=text,
        config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=768),
    )
    return list(response.embeddings[0].values)


def chunk_text(text: str, chunk_size: int = 700, overlap: int = 120) -> list[str]:
    clean = " ".join(text.split())
    if len(clean) <= chunk_size:
        return [clean] if clean else []

    chunks: list[str] = []
    start = 0
    while start < len(clean):
        end = start + chunk_size
        chunks.append(clean[start:end].strip())
        if end >= len(clean):
            break
        start = end - overlap
    return [c for c in chunks if c]


def ingest_document(tenant_id: str, title: str, content: str) -> int:
    """Chunks, embeds via Gemini, and stores knowledge in Supabase pgvector."""
    chunks = chunk_text(content)
    rows: list[dict[str, Any]] = []
    for idx, ch in enumerate(chunks, start=1):
        vec = embed_text(f"{title}\n{ch}", task_type="RETRIEVAL_DOCUMENT")
        chunk_title = title if len(chunks) == 1 else f"{title} (part {idx})"
        rows.append(
            {
                "tenant_id": tenant_id,
                "title": chunk_title,
                "content": ch,
                "embedding": vec,
            }
        )
    if rows:
        get_supabase().table("knowledge_chunks").insert(rows).execute()
    return len(rows)


def search_knowledge_base(tenant_id: str, query: str, match_count: int = 4) -> list[dict[str, Any]]:
    """Performs semantic similarity search via Supabase pgvector RPC."""
    try:
        query_vec = embed_text(query, task_type="RETRIEVAL_QUERY")
        res = (
            get_supabase()
            .rpc(
                "match_knowledge_chunks",
                {
                    "p_tenant_id": tenant_id,
                    "p_query_embedding": query_vec,
                    "p_match_count": match_count,
                    "p_match_threshold": 0.35,
                },
            )
            .execute()
        )
        return res.data or []
    except Exception:
        return []
