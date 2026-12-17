"""Misc top-level endpoints (health, and later browse-filesystem etc.)."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    return {
        "status": "ok",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "backend": "ops-native-agents",
    }


# Provider ids the native agents UI can actually open a chat with (mirrors the
# hardcoded set in ProviderSelectionEmptyState.tsx / providers.py _PROVIDER_BIN).
# We intersect the registry catalog with this so the deep-analysis picker never
# offers an agent the chat view can't drive (e.g. kiro).
from app.agents.overview import DRIVEN as _NATIVE_PROVIDERS


@router.get("/catalog")
async def agent_catalog() -> dict:
    """Lightweight agent catalog for external pickers (e.g. the market-research
    "深入分析" panel).

    Replaces the decommissioned agent_hub ``GET /api/agents`` endpoint. Only ready server agents with a chat driver are eligible.
    """
    import asyncio
    from app.services.agent_backends import registry
    detected = await asyncio.to_thread(registry.detect_all)

    agents = [
        {"id": d.id, "display_name": d.label, "default_model": d.model, "enabled": True}
        for d in detected if d.ready and not d.capabilities.local_text and d.id in _NATIVE_PROVIDERS
    ]
    return {"agents": agents}
