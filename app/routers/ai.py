"""
Router de API para el Agente de IA con Google Gemini, ahorro de tokens y
telemetría de consumo / facturación estimada en vivo.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models.entities import User
from app.routers.auth import get_current_user_optional
from app.services.ai_agent import (
    clear_ai_cache,
    get_ai_status,
    get_ai_usage_stats,
    run_gemini_agent_chat,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/ai", tags=["ai-agent"])


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class ChatTurn(BaseModel):
    role: str
    content: str


class AIChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    history: list[ChatTurn] = Field(default_factory=list)
    contract_overrides: dict[str, Any] | None = None
    eco_mode: bool = True
    use_cache: bool = True


@router.get("/status")
def ai_status(current_user: User | None = Depends(get_current_user_optional)):
    """Retorna si el Agente IA Gemini está configurado y el modelo activo."""
    return get_ai_status()


@router.get("/usage")
def ai_usage(
    days: int = Query(default=30, ge=1, le=365),
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Retorna métricas en vivo de tokens usados, ahorro y facturación estimada USD."""
    try:
        return get_ai_usage_stats(db, days=days)
    except Exception as e:
        logger.exception("Error en /api/ai/usage")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/cache/clear")
def ai_clear_cache(current_user: User | None = Depends(get_current_user_optional)):
    """Limpia la caché en memoria de respuestas del agente."""
    cleared = clear_ai_cache()
    return {"status": "ok", "cleared_entries": cleared}


@router.post("/chat")
def ai_chat(
    payload: AIChatRequest,
    current_user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
):
    """Envía un mensaje al Agente IA Gemini con acceso a datos reales del Helpdesk."""
    try:
        user_name = None
        if current_user:
            user_name = current_user.full_name or current_user.username
        return run_gemini_agent_chat(
            db=db,
            message=payload.message,
            history=[h.model_dump() for h in payload.history],
            contract_overrides=payload.contract_overrides,
            user_name=user_name,
            eco_mode=payload.eco_mode,
            use_cache=payload.use_cache,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception("Error en /api/ai/chat")
        raise HTTPException(status_code=500, detail=f"Error al consultar Gemini: {str(e)}")
