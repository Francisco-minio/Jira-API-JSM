"""
Agente de IA impulsado por Google Gemini con Function Calling en tiempo real
sobre la base de datos local de Jira Helpdesk (Salud del Servicio, Horas,
Backlog, Tickets, Agentes y Visitas).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import time
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models import AIUsageLog, Agent, JiraIssue, JiraWorklog
from app.services.calendar import to_tz_aware
from app.services.reports import (
    _issue_client_label,
    _issue_service_level_label,
    _normalize_text,
    build_agent_report,
    build_hours_consumption_report,
    build_ticket_client_options,
    build_visits_report,
    get_distinct_issue_statuses,
)
from app.services.service_health import (
    _is_cancelled_issue,
    _is_done_issue,
    calculate_service_health,
)

logger = logging.getLogger(__name__)


DEPRECATED_MODELS = {
    "gemini-2.0-flash",
    "gemini-2.0-flash-exp",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
}
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
]

# Tarifas estimadas USD por 1.000.000 de tokens (referencia Google AI Studio)
MODEL_PRICING_TIERS: dict[str, dict[str, float]] = {
    "flash-lite": {"input": 0.10, "output": 0.40, "cached": 0.025},
    "flash": {"input": 0.30, "output": 2.50, "cached": 0.075},
    "pro": {"input": 1.25, "output": 10.00, "cached": 0.3125},
}

# Caché en memoria (TTL 5 minutos) para evitar re-consumo en preguntas repetidas
CACHE_TTL_SECONDS = 300
_RESPONSE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def get_model_pricing(model: str) -> dict[str, float]:
    m = (model or "").lower()
    if "lite" in m:
        return MODEL_PRICING_TIERS["flash-lite"]
    if "pro" in m or "gemini-4" in m:
        return MODEL_PRICING_TIERS["pro"]
    return MODEL_PRICING_TIERS["flash"]


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
) -> float:
    rates = get_model_pricing(model)
    non_cached_in = max(0, prompt_tokens - cached_tokens)
    cost = (
        (non_cached_in / 1_000_000.0) * rates["input"]
        + (cached_tokens / 1_000_000.0) * rates["cached"]
        + (output_tokens / 1_000_000.0) * rates["output"]
    )
    return round(cost, 6)


def clear_ai_cache() -> int:
    count = len(_RESPONSE_CACHE)
    _RESPONSE_CACHE.clear()
    return count


def _slim_for_eco(obj: Any, max_str: int = 95, max_list: int = 10) -> Any:
    """Compacta recursivamente el JSON de herramientas para reducir tokens de entrada en Modo Ahorro."""
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if v is None or v == "" or v == []:
                continue
            cleaned[k] = _slim_for_eco(v, max_str=max_str, max_list=max_list)
        return cleaned
    if isinstance(obj, list):
        return [_slim_for_eco(item, max_str=max_str, max_list=max_list) for item in obj[:max_list]]
    if isinstance(obj, str) and len(obj) > max_str:
        return obj[:max_str] + "…"
    return obj


def _generate_with_fallback(client, preferred_model: str, contents, config=None):
    """
    Ejecuta generate_content intentando primero el modelo configurado y haciendo
    fallback automático ante errores transitorios (503/504/429) o modelos retirados (404).
    """
    candidates = [preferred_model] + [m for m in FALLBACK_MODELS if m != preferred_model]
    last_exc = None
    for idx, candidate in enumerate(candidates):
        try:
            kwargs = {"model": candidate, "contents": contents}
            if config is not None:
                kwargs["config"] = config
            resp = client.models.generate_content(**kwargs)
            return resp, candidate
        except Exception as exc:
            last_exc = exc
            err_txt = str(exc)
            retryable = any(
                code in err_txt
                for code in ("503", "UNAVAILABLE", "504", "DEADLINE_EXCEEDED", "429", "RESOURCE_EXHAUSTED", "404", "NOT_FOUND")
            )
            if retryable and idx < len(candidates) - 1:
                logger.warning("Modelo %s no disponible (%s). Probando fallback %s...", candidate, err_txt[:120], candidates[idx + 1])
                continue
            raise
    raise last_exc


def _read_gemini_config() -> tuple[str, str]:
    """Obtiene la API Key y el modelo de Gemini, leyendo la configuración vigente."""
    settings = get_settings()
    api_key = (settings.gemini_api_key or os.getenv("GEMINI_API_KEY") or "").strip()
    model = (settings.gemini_model or os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    if model in DEPRECATED_MODELS:
        model = DEFAULT_GEMINI_MODEL
    return api_key, model


def get_ai_status() -> dict[str, Any]:
    """Indica si el agente Gemini está configurado y listo para usarse."""
    api_key, model = _read_gemini_config()
    sdk_available = True
    try:
        from google import genai  # noqa: F401
    except Exception:
        sdk_available = False

    return {
        "configured": bool(api_key) and sdk_available,
        "has_api_key": bool(api_key),
        "sdk_available": sdk_available,
        "model": model,
    }


def test_gemini_connection(api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> dict[str, Any]:
    """Prueba la conectividad con Google Gemini API usando las credenciales indicadas."""
    key = (api_key or "").strip()
    if not key:
        raise ValueError("Debes ingresar una Gemini API Key para realizar la prueba.")

    chosen_model = (model or DEFAULT_GEMINI_MODEL).strip()
    if chosen_model in DEPRECATED_MODELS:
        chosen_model = DEFAULT_GEMINI_MODEL

    from google import genai

    client = genai.Client(api_key=key)
    resp, actual_model = _generate_with_fallback(
        client,
        chosen_model,
        contents="Responde únicamente con: Conexión operativa con Gemini.",
    )
    reply = (resp.text or "").strip() or "Conexión exitosa."
    return {"model": actual_model, "reply": reply}


def _parse_date(val: str | None, fallback: date) -> date:
    if not val:
        return fallback
    try:
        return date.fromisoformat(str(val).strip()[:10])
    except Exception:
        return fallback


def _resolve_agent_id(db: Session, agent_name: str | None) -> int | None:
    if not agent_name or not agent_name.strip():
        return None
    target = _normalize_text(agent_name) or ""
    agents = db.scalars(select(Agent)).all()
    for a in agents:
        norm = _normalize_text(a.name) or ""
        if norm == target or target in norm:
            return a.id
    return None


def _execute_tool(
    db: Session,
    name: str,
    args: dict[str, Any],
    contract_overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """Ejecuta una herramienta local y retorna (resultado_json_serializable, resumen_corto)."""
    today = date.today()
    default_start = today.replace(day=1)

    if name == "get_service_health":
        start_d = _parse_date(args.get("start_date"), default_start)
        end_d = _parse_date(args.get("end_date"), today)
        client_name = args.get("client_name") or None
        data = calculate_service_health(
            db,
            start_date=start_d,
            end_date=end_d,
            client_text=client_name,
            contract_overrides=contract_overrides or {},
        )
        # Compactar drilldowns para no saturar el contexto del LLM
        compact = {
            "global_score": data["global_score"],
            "health_status": data["health_status"],
            "period": data["period"],
            "exclusions": data.get("exclusions"),
            "dimensions": data["dimensions"],
            "recommendations": data["recommendations"],
            "top_open_sla_at_risk": (data["drilldowns"].get("open_sla_at_risk") or [])[:12],
            "top_stalled_tickets": (data["drilldowns"].get("stalled_tickets") or [])[:12],
            "agent_breakdown": data["drilldowns"].get("agent_breakdown") or [],
            "contracts_at_risk": (data["drilldowns"].get("contracts_at_risk") or [])[:15],
        }
        summary = f"Score {data['global_score']}/100 ({data['health_status']}) del {start_d} al {end_d}"
        return compact, summary

    if name == "get_hours_consumption":
        start_d = _parse_date(args.get("start_date"), default_start)
        end_d = _parse_date(args.get("end_date"), today)
        client_name = args.get("client_name") or None
        agent_id = _resolve_agent_id(db, args.get("agent_name"))
        service_level = args.get("service_level") or None

        report = build_hours_consumption_report(
            db,
            start_date=start_d,
            end_date=end_d,
            client_text=client_name,
            agent_id=agent_id,
            service_level=service_level,
        )
        kpis = report.get("kpis") or {}
        compact = {
            "period": f"{start_d} a {end_d}",
            "kpis": kpis,
            "top_clients": (report.get("clients") or [])[:25],
            "by_agent": report.get("agents") or [],
            "by_service_level": report.get("service_levels") or [],
            "by_status": report.get("statuses") or [],
            "top_tickets": [
                {
                    "jira_key": t.get("jira_key"),
                    "summary": t.get("summary"),
                    "client": t.get("client_name"),
                    "agent": t.get("agent_name"),
                    "reporter": t.get("reporter_name"),
                    "issue_type": t.get("issue_type"),
                    "comment": (t.get("comment") or "")[:160],
                    "hours_logged": t.get("hours_logged"),
                    "service_level": t.get("service_level"),
                }
                for t in (report.get("tickets") or [])[:20]
            ],
        }
        summary = f"{kpis.get('total_hours', 0)}h en {kpis.get('total_tickets', 0)} tickets ({start_d} a {end_d})"
        return compact, summary

    if name == "search_tickets":
        client_name = args.get("client_name") or None
        status_filter = args.get("status") or None
        agent_name = args.get("agent_name") or None
        only_open = bool(args.get("only_open", False))
        search_text = (args.get("search_text") or "").strip().lower()
        start_d = _parse_date(args.get("start_date"), date(2020, 1, 1)) if args.get("start_date") else None
        end_d = _parse_date(args.get("end_date"), today) if args.get("end_date") else None
        limit = min(max(int(args.get("limit") or 20), 1), 40)

        query = (
            select(JiraIssue)
            .options(
                selectinload(JiraIssue.assignee_agent),
                selectinload(JiraIssue.reporter_client),
                selectinload(JiraIssue.worklogs),
                selectinload(JiraIssue.organizations),
            )
            .order_by(desc(JiraIssue.updated_at_jira))
        )
        if only_open:
            query = query.filter(JiraIssue.resolved_at_jira.is_(None))

        issues = db.scalars(query).all()
        now = datetime.now(timezone.utc)
        norm_client = _normalize_text(client_name) if client_name else None
        norm_status = _normalize_text(status_filter) if status_filter else None
        norm_agent = _normalize_text(agent_name) if agent_name else None

        matched = []
        for iss in issues:
            if only_open and (_is_cancelled_issue(iss) or _is_done_issue(iss)):
                continue
            c_label = _issue_client_label(iss)
            if norm_client and norm_client not in (_normalize_text(c_label) or ""):
                continue
            if norm_status and norm_status not in (_normalize_text(iss.status) or ""):
                continue
            a_name = iss.assignee_agent.name if iss.assignee_agent else "Sin asignar"
            if norm_agent and norm_agent not in (_normalize_text(a_name) or ""):
                continue
            if start_d and iss.created_at_jira and iss.created_at_jira.date() < start_d:
                continue
            if end_d and iss.created_at_jira and iss.created_at_jira.date() > end_d:
                continue
            if search_text:
                hay = f"{iss.jira_key} {iss.summary} {c_label} {a_name}".lower()
                if search_text not in hay:
                    continue

            age_days = round((now - iss.created_at_jira).total_seconds() / 86400.0, 1) if iss.created_at_jira else 0.0
            inact_ref = iss.updated_at_jira or iss.created_at_jira or now
            inact_days = round((now - inact_ref).total_seconds() / 86400.0, 1)
            hrs = round(sum(w.time_spent_seconds for w in iss.worklogs) / 3600.0, 2)

            matched.append({
                "jira_key": iss.jira_key,
                "summary": iss.summary,
                "client": c_label,
                "status": iss.status,
                "issue_type": iss.issue_type,
                "priority": iss.priority,
                "assignee": a_name,
                "reporter": iss.reporter_client.name if iss.reporter_client else "Sin informador",
                "service_level": _issue_service_level_label(iss),
                "created_at": iss.created_at_jira.strftime("%Y-%m-%d") if iss.created_at_jira else None,
                "updated_at": iss.updated_at_jira.strftime("%Y-%m-%d") if iss.updated_at_jira else None,
                "age_days": age_days,
                "inactivity_days": inact_days,
                "hours_logged": hrs,
            })

        total_matched = len(matched)
        # Si busca abiertos, ordenar por más inactivos primero si pide backlog/estancados
        if only_open:
            matched.sort(key=lambda x: x["inactivity_days"], reverse=True)

        result = {
            "total_matched": total_matched,
            "showing": min(total_matched, limit),
            "tickets": matched[:limit],
        }
        summary = f"{total_matched} tickets encontrados (mostrando {min(total_matched, limit)})"
        return result, summary

    if name == "get_ticket_detail":
        key = str(args.get("jira_key") or "").strip().upper()
        iss = db.scalars(
            select(JiraIssue)
            .options(
                selectinload(JiraIssue.assignee_agent),
                selectinload(JiraIssue.reporter_client),
                selectinload(JiraIssue.organizations),
                selectinload(JiraIssue.worklogs).selectinload(JiraWorklog.author_agent),
            )
            .filter(JiraIssue.jira_key == key)
        ).first()
        if not iss:
            return {"found": False, "error": f"No se encontró el ticket {key} en la base de datos local."}, f"Ticket {key} no encontrado"

        raw_fields = (iss.raw_payload or {}).get("fields") or {}
        total_hours = round(sum(w.time_spent_seconds for w in iss.worklogs) / 3600.0, 2)
        wl_list = [
            {
                "author": w.author_agent.name if w.author_agent else "Desconocido",
                "started_at": w.started_at.strftime("%Y-%m-%d %H:%M") if w.started_at else None,
                "hours": round(w.time_spent_seconds / 3600.0, 2),
                "comment": (w.comment or "")[:300],
            }
            for w in sorted(iss.worklogs, key=lambda x: x.started_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)[:15]
        ]
        detail = {
            "found": True,
            "jira_key": iss.jira_key,
            "summary": iss.summary,
            "status": iss.status,
            "issue_type": iss.issue_type,
            "priority": iss.priority,
            "client": _issue_client_label(iss),
            "organizations": [o.name for o in iss.organizations],
            "service_level": _issue_service_level_label(iss),
            "assignee": iss.assignee_agent.name if iss.assignee_agent else "Sin asignar",
            "reporter": iss.reporter_client.name if iss.reporter_client else "Sin informador",
            "created_at": iss.created_at_jira.strftime("%Y-%m-%d %H:%M") if iss.created_at_jira else None,
            "updated_at": iss.updated_at_jira.strftime("%Y-%m-%d %H:%M") if iss.updated_at_jira else None,
            "resolved_at": iss.resolved_at_jira.strftime("%Y-%m-%d %H:%M") if iss.resolved_at_jira else None,
            "due_date": raw_fields.get("duedate"),
            "labels": raw_fields.get("labels") or [],
            "total_hours": total_hours,
            "worklogs_count": len(iss.worklogs),
            "worklogs": wl_list,
        }
        return detail, f"Detalle de {key} ({iss.status}, {total_hours}h)"

    if name == "get_agents_workload":
        start_d = _parse_date(args.get("start_date"), default_start)
        end_d = _parse_date(args.get("end_date"), today)
        rows = build_agent_report(db, start_d, end_d)
        return {"period": f"{start_d} a {end_d}", "agents": rows}, f"Carga de {len(rows)} agentes ({start_d} a {end_d})"

    if name == "get_visits_report":
        start_d = _parse_date(args.get("start_date"), default_start)
        end_d = _parse_date(args.get("end_date"), today)
        client_name = args.get("client_name") or None
        visit_type = args.get("visit_type") or None
        report = build_visits_report(
            db,
            start_date=start_d,
            end_date=end_d,
            client_text=client_name,
            visit_type=visit_type,
        )
        kpis = report.get("kpis") or {}
        compact = {
            "period": f"{start_d} a {end_d}",
            "kpis": kpis,
            "by_type": report.get("types") or [],
            "by_client": (report.get("clients") or [])[:25],
            "by_agent": report.get("agents") or [],
            "visits": (report.get("tickets") or [])[:20],
        }
        return compact, f"{kpis.get('total_visits', 0)} visitas ({kpis.get('total_hours', 0)}h) ({start_d} a {end_d})"

    if name == "list_catalog":
        year_start = date(today.year, 1, 1)
        clients_opts = build_ticket_client_options(db, year_start, today)
        agents = db.scalars(select(Agent).where(Agent.active.is_(True)).order_by(Agent.name)).all()
        statuses = get_distinct_issue_statuses(db)
        return {
            "clients": [c.get("client_text") for c in clients_opts if c.get("client_text")][:100],
            "agents": [{"id": a.id, "name": a.name} for a in agents],
            "statuses": statuses,
        }, f"{len(clients_opts)} clientes, {len(agents)} agentes, {len(statuses)} estados"

    return {"error": f"Herramienta desconocida: {name}"}, f"Error: {name}"


def _build_gemini_tools():
    """Construye las declaraciones de herramientas (Function Calling) para google-genai."""
    from google.genai import types

    decls = [
        types.FunctionDeclaration(
            name="get_service_health",
            description=(
                "Calcula el Índice de Salud del Servicio (0 a 100) y sus 4 dimensiones ponderadas: "
                "Cumplimiento SLA (40%), Backlog y envejecimiento (25%), Capacidad del equipo (20%) "
                "y Consumo contractual (15%), excluyendo tickets cancelados. Incluye recomendaciones."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "start_date": types.Schema(type=types.Type.STRING, description="Fecha inicio YYYY-MM-DD (por defecto inicio del mes actual)"),
                    "end_date": types.Schema(type=types.Type.STRING, description="Fecha término YYYY-MM-DD (por defecto hoy)"),
                    "client_name": types.Schema(type=types.Type.STRING, description="Nombre del cliente para filtrar (opcional)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_hours_consumption",
            description=(
                "Obtiene el reporte de consumo de horas trabajadas (worklogs) por cliente, por agente, "
                "por nivel de servicio y listado de los tickets con mayor consumo."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "start_date": types.Schema(type=types.Type.STRING, description="Fecha inicio YYYY-MM-DD"),
                    "end_date": types.Schema(type=types.Type.STRING, description="Fecha término YYYY-MM-DD"),
                    "client_name": types.Schema(type=types.Type.STRING, description="Nombre del cliente (opcional)"),
                    "agent_name": types.Schema(type=types.Type.STRING, description="Nombre del técnico o agente (opcional)"),
                    "service_level": types.Schema(type=types.Type.STRING, description="Nivel de servicio ej. L1/L2, L3, PROYECTO (opcional)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="search_tickets",
            description=(
                "Busca y filtra tickets en la base de datos de Jira por cliente, estado, agente, "
                "palabras clave o backlog abierto (excluyendo cancelados/cerrados si only_open=true). "
                "Útil para encontrar tickets estancados, antiguos o específicos."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "client_name": types.Schema(type=types.Type.STRING, description="Nombre del cliente (campo Cliente customfield_10495)"),
                    "status": types.Schema(type=types.Type.STRING, description="Estado del ticket, ej: Pendiente, En Progreso, En Espera de Información, Cerrado"),
                    "agent_name": types.Schema(type=types.Type.STRING, description="Nombre del agente asignado"),
                    "only_open": types.Schema(type=types.Type.BOOLEAN, description="Si es true, retorna solo tickets activos abiertos (excluye Cerrado, Cancelado, Terminado)"),
                    "search_text": types.Schema(type=types.Type.STRING, description="Texto o clave a buscar en resumen/clave"),
                    "start_date": types.Schema(type=types.Type.STRING, description="Fecha mínima de creación YYYY-MM-DD"),
                    "end_date": types.Schema(type=types.Type.STRING, description="Fecha máxima de creación YYYY-MM-DD"),
                    "limit": types.Schema(type=types.Type.INTEGER, description="Máximo de tickets a retornar (1-40, defecto 20)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_ticket_detail",
            description="Obtiene el detalle completo de un ticket específico por su clave de Jira (ej. MABC-5337), incluyendo worklogs y comentarios.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "jira_key": types.Schema(type=types.Type.STRING, description="Clave del ticket, ej. MABC-5337"),
                },
                required=["jira_key"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_agents_workload",
            description="Obtiene el reporte de carga laboral, horas registradas, utilización % y tickets atendidos por cada agente del equipo.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "start_date": types.Schema(type=types.Type.STRING, description="Fecha inicio YYYY-MM-DD"),
                    "end_date": types.Schema(type=types.Type.STRING, description="Fecha término YYYY-MM-DD"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="get_visits_report",
            description="Obtiene el reporte de visitas presenciales a clientes (programadas y no programadas) y horas asociadas.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "start_date": types.Schema(type=types.Type.STRING, description="Fecha inicio YYYY-MM-DD"),
                    "end_date": types.Schema(type=types.Type.STRING, description="Fecha término YYYY-MM-DD"),
                    "client_name": types.Schema(type=types.Type.STRING, description="Nombre del cliente (opcional)"),
                    "visit_type": types.Schema(type=types.Type.STRING, description="'Visita Programada' o 'Visita No Programada' (opcional)"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="list_catalog",
            description="Lista los clientes, agentes activos y estados de ticket disponibles en el sistema para confirmar nombres exactos.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
    ]
    return types.Tool(function_declarations=decls)


def run_gemini_agent_chat(
    db: Session,
    message: str,
    history: list[dict[str, str]] | None = None,
    contract_overrides: dict[str, Any] | None = None,
    user_name: str | None = None,
    eco_mode: bool = True,
    use_cache: bool = True,
) -> dict[str, Any]:
    """
    Ejecuta una conversación multi-turno con el Agente IA de Gemini con soporte
    de herramientas en tiempo real, Modo Ahorro de tokens, caché TTL y registro
    persistente de consumo/facturación en PostgreSQL.
    """
    api_key, model_name = _read_gemini_config()
    if not api_key:
        raise ValueError(
            "No hay una Gemini API Key configurada. Agrégala en Configuración → Agente de IA (Google Gemini)."
        )

    clean_msg = message.strip()
    today = date.today()
    month_start = today.replace(day=1)

    # 1. Verificar caché de respuestas (solo para consultas sin historial previo para máxima precisión)
    cache_key = None
    if use_cache and not (history or []):
        raw_key = json.dumps(
            {
                "m": _normalize_text(clean_msg) or clean_msg.lower(),
                "eco": eco_mode,
                "model": model_name,
                "day": today.isoformat(),
                "ovr": contract_overrides or {},
            },
            sort_keys=True,
            default=str,
        )
        cache_key = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        cached_entry = _RESPONSE_CACHE.get(cache_key)
        if cached_entry:
            ts_saved, cached_payload = cached_entry
            if (time.time() - ts_saved) <= CACHE_TTL_SECONDS:
                orig_tokens = int((cached_payload.get("usage") or {}).get("total_tokens") or 1200)
                try:
                    log_row = AIUsageLog(
                        username=user_name or "Administrador",
                        model=cached_payload.get("model") or model_name,
                        prompt_tokens=0,
                        output_tokens=0,
                        cached_tokens=0,
                        total_tokens=0,
                        saved_tokens=orig_tokens,
                        estimated_cost_usd=0.0,
                        eco_mode=eco_mode,
                        cache_hit=True,
                        tools_count=len(cached_payload.get("tools_used") or []),
                        prompt_preview=clean_msg[:190],
                    )
                    db.add(log_row)
                    db.commit()
                except Exception:
                    db.rollback()

                return {
                    **cached_payload,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "usage": {
                        "prompt_tokens": 0,
                        "output_tokens": 0,
                        "cached_tokens": 0,
                        "total_tokens": 0,
                        "saved_tokens": orig_tokens,
                        "estimated_cost_usd": 0.0,
                        "eco_mode": eco_mode,
                        "cache_hit": True,
                    },
                }
            else:
                _RESPONSE_CACHE.pop(cache_key, None)

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)

    eco_rule = (
        "\n- MODO AHORRO ACTIVO: Sé directo y conciso (máx. 8-12 líneas o tabla corta), evita introducciones largas."
        if eco_mode
        else ""
    )

    system_instruction = (
        f"Eres analista IA de Helpdesk/Jira JSM. Hoy: {today.isoformat()} (inicio mes: {month_start.isoformat()}). "
        f"Usuario: {user_name or 'Admin'}.\n"
        f"- Responde en español ejecutivo y accionable.\n"
        f"- Usa SIEMPRE tus herramientas para datos reales; nunca inventes cifras ni claves.\n"
        f"- Si faltan fechas usa {month_start.isoformat()} a {today.isoformat()}.\n"
        f"- Cliente principal: campo Cliente (customfield_10495). Tickets Cancelados excluidos del backlog/salud.\n"
        f"- Cita claves reales (ej. MABC-5337) y usa Markdown breve.{eco_rule}"
    )

    # Ventana deslizante de historial (más corta en Modo Ahorro)
    max_history = 4 if eco_mode else 10
    max_turn_chars = 380 if eco_mode else 1500
    contents: list[types.Content] = []
    for turn in (history or [])[-max_history:]:
        role = "model" if turn.get("role") in ("model", "assistant") else "user"
        text = str(turn.get("content") or "").strip()
        if text:
            if len(text) > max_turn_chars:
                text = text[:max_turn_chars] + "…"
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))

    contents.append(types.Content(role="user", parts=[types.Part.from_text(text=clean_msg)]))

    tools_config = _build_gemini_tools()
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=[tools_config],
        temperature=0.2,
        max_output_tokens=750 if eco_mode else 2048,
    )

    tools_used: list[dict[str, Any]] = []
    max_rounds = 5 if eco_mode else 6
    final_text = ""
    active_model = model_name

    total_prompt_tokens = 0
    total_output_tokens = 0
    total_cached_tokens = 0
    total_all_tokens = 0
    raw_tool_chars = 0
    slim_tool_chars = 0

    for _ in range(max_rounds):
        response, active_model = _generate_with_fallback(
            client,
            active_model,
            contents=contents,
            config=config,
        )

        # Acumular tokens exactos reportados por Gemini
        um = getattr(response, "usage_metadata", None)
        if um is not None:
            p_tok = int(getattr(um, "prompt_token_count", 0) or 0)
            c_tok = int(getattr(um, "candidates_token_count", 0) or 0)
            th_tok = int(getattr(um, "thoughts_token_count", 0) or 0)
            ca_tok = int(getattr(um, "cached_content_token_count", 0) or 0)
            t_tok = int(getattr(um, "total_token_count", 0) or (p_tok + c_tok + th_tok))
            total_prompt_tokens += p_tok
            total_output_tokens += c_tok + th_tok
            total_cached_tokens += ca_tok
            total_all_tokens += t_tok

        # Verificar si Gemini solicitó ejecutar herramientas
        fn_calls = getattr(response, "function_calls", None)
        if not fn_calls:
            final_text = (response.text or "").strip()
            break

        if response.candidates and response.candidates[0].content:
            contents.append(response.candidates[0].content)

        response_parts = []
        for call in fn_calls:
            fn_name = call.name
            fn_args = dict(call.args or {})
            try:
                tool_res, tool_summary = _execute_tool(
                    db, fn_name, fn_args, contract_overrides=contract_overrides
                )
            except Exception as exc:
                logger.exception("Error ejecutando tool %s", fn_name)
                tool_res = {"error": str(exc)}
                tool_summary = f"Error: {exc}"

            tools_used.append({
                "name": fn_name,
                "args": fn_args,
                "summary": tool_summary,
            })

            raw_json = json.dumps(tool_res, default=str, ensure_ascii=False)
            raw_tool_chars += len(raw_json)
            if eco_mode:
                slim_obj = _slim_for_eco(json.loads(raw_json), max_str=95, max_list=10)
                slim_json = json.dumps(slim_obj, ensure_ascii=False)
                slim_tool_chars += len(slim_json)
                safe_res = slim_obj
            else:
                slim_tool_chars += len(raw_json)
                safe_res = json.loads(raw_json)

            response_parts.append(
                types.Part.from_function_response(
                    name=fn_name,
                    response={"result": safe_res},
                )
            )

        contents.append(types.Content(role="user", parts=response_parts))
    else:
        final_text = "Se alcanzó el límite de consultas automáticas. Por favor reformula tu pregunta de forma más específica."

    # Estimar tokens ahorrados por compresión eco (~4 chars/token) + caché de contexto
    eco_saved_tokens = max(0, (raw_tool_chars - slim_tool_chars) // 4) + total_cached_tokens
    est_cost = estimate_cost_usd(
        active_model,
        prompt_tokens=total_prompt_tokens,
        output_tokens=total_output_tokens,
        cached_tokens=total_cached_tokens,
    )

    usage_info = {
        "prompt_tokens": total_prompt_tokens,
        "output_tokens": total_output_tokens,
        "cached_tokens": total_cached_tokens,
        "total_tokens": total_all_tokens,
        "saved_tokens": eco_saved_tokens,
        "estimated_cost_usd": est_cost,
        "eco_mode": eco_mode,
        "cache_hit": False,
    }

    # Guardar registro persistente en PostgreSQL
    try:
        log_row = AIUsageLog(
            username=user_name or "Administrador",
            model=active_model,
            prompt_tokens=total_prompt_tokens,
            output_tokens=total_output_tokens,
            cached_tokens=total_cached_tokens,
            total_tokens=total_all_tokens,
            saved_tokens=eco_saved_tokens,
            estimated_cost_usd=est_cost,
            eco_mode=eco_mode,
            cache_hit=False,
            tools_count=len(tools_used),
            prompt_preview=clean_msg[:190],
        )
        db.add(log_row)
        db.commit()
    except Exception as exc:
        logger.warning("No se pudo guardar AIUsageLog: %s", exc)
        db.rollback()

    result_payload = {
        "reply": final_text or "No se obtuvo respuesta de Gemini. Intenta nuevamente.",
        "tools_used": tools_used,
        "model": active_model,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "usage": usage_info,
    }

    # Guardar en caché TTL si fue una consulta limpia de primer turno
    if cache_key and final_text:
        _RESPONSE_CACHE[cache_key] = (time.time(), result_payload)

    return result_payload


def get_ai_usage_stats(db: Session, days: int = 30) -> dict[str, Any]:
    """Retorna métricas en vivo de consumo de tokens, ahorro y facturación estimada."""
    settings = get_settings()
    days = min(max(int(days or 30), 1), 365)
    now_utc = datetime.now(timezone.utc)
    now_local = to_tz_aware(now_utc, settings.app_timezone)
    today_local = now_local.date()
    start_day = today_local - timedelta(days=days - 1)
    month_start = today_local.replace(day=1)

    # Cargar logs desde la fecha más temprana necesaria
    earliest_date = min(start_day, month_start)
    earliest_dt = datetime.combine(earliest_date, datetime.min.time(), tzinfo=now_local.tzinfo).astimezone(timezone.utc)

    rows = db.scalars(
        select(AIUsageLog)
        .where(AIUsageLog.created_at >= earliest_dt)
        .order_by(desc(AIUsageLog.created_at))
    ).all()

    daily_map: dict[str, dict[str, Any]] = {}
    for i in range(days):
        d_str = (start_day + timedelta(days=i)).isoformat()
        daily_map[d_str] = {
            "date": d_str,
            "prompt_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "saved_tokens": 0,
            "cost_usd": 0.0,
            "requests": 0,
            "cache_hits": 0,
        }

    by_model_map: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"model": "", "requests": 0, "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cost_usd": 0.0}
    )

    total_requests = 0
    cache_hits = 0
    eco_requests = 0
    total_prompt = 0
    total_output = 0
    total_cached = 0
    total_tokens = 0
    total_saved = 0
    total_cost = 0.0

    today_tokens = 0
    today_cost = 0.0
    today_requests = 0
    month_tokens = 0
    month_cost = 0.0

    recent_logs = []

    for r in rows:
        local_dt = to_tz_aware(r.created_at, settings.app_timezone)
        r_date = local_dt.date()
        r_date_str = r_date.isoformat()

        if r_date == today_local:
            today_tokens += r.total_tokens
            today_cost += r.estimated_cost_usd
            today_requests += 1

        if r_date >= month_start:
            month_tokens += r.total_tokens
            month_cost += r.estimated_cost_usd

        if r_date >= start_day:
            total_requests += 1
            if r.cache_hit:
                cache_hits += 1
            if r.eco_mode:
                eco_requests += 1
            total_prompt += r.prompt_tokens
            total_output += r.output_tokens
            total_cached += r.cached_tokens
            total_tokens += r.total_tokens
            total_saved += r.saved_tokens
            total_cost += r.estimated_cost_usd

            if r_date_str in daily_map:
                bucket = daily_map[r_date_str]
                bucket["prompt_tokens"] += r.prompt_tokens
                bucket["output_tokens"] += r.output_tokens
                bucket["total_tokens"] += r.total_tokens
                bucket["saved_tokens"] += r.saved_tokens
                bucket["cost_usd"] = round(bucket["cost_usd"] + r.estimated_cost_usd, 6)
                bucket["requests"] += 1
                if r.cache_hit:
                    bucket["cache_hits"] += 1

            m_entry = by_model_map[r.model]
            m_entry["model"] = r.model
            m_entry["requests"] += 1
            m_entry["prompt_tokens"] += r.prompt_tokens
            m_entry["output_tokens"] += r.output_tokens
            m_entry["total_tokens"] += r.total_tokens
            m_entry["cost_usd"] = round(m_entry["cost_usd"] + r.estimated_cost_usd, 6)

            if len(recent_logs) < 25:
                recent_logs.append({
                    "id": r.id,
                    "timestamp": local_dt.strftime("%Y-%m-%d %H:%M"),
                    "username": r.username or "Admin",
                    "model": r.model,
                    "prompt_tokens": r.prompt_tokens,
                    "output_tokens": r.output_tokens,
                    "total_tokens": r.total_tokens,
                    "saved_tokens": r.saved_tokens,
                    "cost_usd": round(r.estimated_cost_usd, 6),
                    "eco_mode": r.eco_mode,
                    "cache_hit": r.cache_hit,
                    "tools_count": r.tools_count,
                    "prompt_preview": r.prompt_preview or "",
                })

    _, active_model = _read_gemini_config()
    est_saved_cost_usd = estimate_cost_usd(active_model, prompt_tokens=total_saved, output_tokens=0)

    return {
        "days": days,
        "active_model": active_model,
        "cache_entries": len(_RESPONSE_CACHE),
        "pricing_tiers": MODEL_PRICING_TIERS,
        "summary": {
            "total_requests": total_requests,
            "cache_hits": cache_hits,
            "eco_requests": eco_requests,
            "total_prompt_tokens": total_prompt,
            "total_output_tokens": total_output,
            "total_cached_tokens": total_cached,
            "total_tokens": total_tokens,
            "total_saved_tokens": total_saved,
            "estimated_cost_usd": round(total_cost, 6),
            "estimated_saved_cost_usd": round(est_saved_cost_usd, 6),
            "today_tokens": today_tokens,
            "today_cost_usd": round(today_cost, 6),
            "today_requests": today_requests,
            "month_tokens": month_tokens,
            "month_cost_usd": round(month_cost, 6),
        },
        "daily_series": list(daily_map.values()),
        "by_model": sorted(by_model_map.values(), key=lambda x: x["total_tokens"], reverse=True),
        "recent_logs": recent_logs,
    }
