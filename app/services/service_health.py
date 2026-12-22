"""
Servicio para el cálculo del Índice de Salud del Servicio (Service Health Score).
Mide el desempeño global de la mesa de ayuda (Helpdesk) en escala de 0 a 100 basada en 4 dimensiones clave:
1. Cumplimiento SLA (40% de ponderación)
2. Backlog y Envejecimiento (25% de ponderación)
3. Capacidad del Equipo (20% de ponderación)
4. Consumo Contractual (15% de ponderación)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time as dt_time, timedelta, timezone
from functools import lru_cache
import math
import re
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models import Agent, JiraIssue, JiraWorklog
from app.services.calendar import business_days_between, chile_holidays, to_tz_aware
from app.services.reports import (
    _extract_client_text,
    _is_status_resolved,
    _issue_client_label,
    _issue_service_level_label,
    _normalize_client_filter,
    _normalize_text,
    get_issues_and_worklogs_in_range,
)

settings = get_settings()
app_tz = ZoneInfo(settings.app_timezone)


def _is_cancelled_issue(issue: JiraIssue) -> bool:
    """Retorna True si el ticket está en estado Cancelado / Anulado / Descartado."""
    norm = _normalize_text(issue.status) or ""
    cancelled_keywords = (
        "cancelado",
        "canceled",
        "cancelled",
        "anulado",
        "descartado",
        "duplicado",
    )
    return any(kw in norm for kw in cancelled_keywords)


def _is_done_issue(issue: JiraIssue) -> bool:
    """
    Retorna True si el ticket ya finalizó (Cerrado, Terminado, Resuelto, Cancelado)
    aunque Jira no haya poblado resolved_at_jira.
    """
    if issue.resolved_at_jira is not None:
        return True
    if _is_status_resolved(issue.status):
        return True
    status_obj = ((issue.raw_payload or {}).get("fields") or {}).get("status") or {}
    cat_key = ((status_obj.get("statusCategory") or {}).get("key") or "").strip().lower()
    return cat_key == "done"


WORKDAY_START = dt_time(8, 30)
WORKDAY_END = dt_time(18, 30)
WORKDAY_HOURS = 10.0


@lru_cache(maxsize=8)
def _cached_chile_holidays(start_year: int, end_year: int) -> frozenset[date]:
    return frozenset(chile_holidays(list(range(start_year, end_year + 1))))


def _is_sla_stop_status(status: str | None) -> bool:
    """Estados donde la entrega técnica ya ocurrió (aprobación o cierre) y el reloj SLA se detiene."""
    if not status:
        return False
    norm = _normalize_text(status) or ""
    if _is_status_resolved(status):
        return True
    stop_keywords = (
        "aprobacion",
        "approval",
        "por aprobar",
    )
    return any(kw in norm for kw in stop_keywords)


def _is_sla_pause_status(status: str | None) -> bool:
    """Estados en pausa esperando respuesta del cliente (el reloj SLA no corre)."""
    if not status:
        return False
    norm = _normalize_text(status) or ""
    pause_keywords = (
        "espera",
        "waiting",
        "pausado",
        "pendiente cliente",
        "en pausa",
    )
    return any(kw in norm for kw in pause_keywords)


def _parse_jira_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        s = str(ts).strip().replace("Z", "+00:00")
        if re.search(r"[+-]\d{4}$", s):
            s = s[:-2] + ":" + s[-2:]
        return datetime.fromisoformat(s).astimezone(app_tz)
    except Exception:
        return None


def _business_hours_between(
    start_dt: datetime,
    end_dt: datetime,
    holiday_set: frozenset[date],
) -> float:
    """Calcula horas hábiles reales (L-V 08:30-18:30 excluyendo feriados CL) entre dos instantes."""
    if end_dt <= start_dt:
        return 0.0

    s_loc = start_dt.astimezone(app_tz)
    e_loc = end_dt.astimezone(app_tz)
    s_day = s_loc.date()
    e_day = e_loc.date()

    def _day_hours(day: date, t_from: datetime, t_to: datetime) -> float:
        if day.weekday() >= 5 or day in holiday_set:
            return 0.0
        w_start = datetime.combine(day, WORKDAY_START, tzinfo=app_tz)
        w_end = datetime.combine(day, WORKDAY_END, tzinfo=app_tz)
        a = max(t_from, w_start)
        b = min(t_to, w_end)
        if b <= a:
            return 0.0
        return (b - a).total_seconds() / 3600.0

    if s_day == e_day:
        return _day_hours(s_day, s_loc, e_loc)

    total = _day_hours(s_day, s_loc, datetime.combine(s_day, WORKDAY_END, tzinfo=app_tz))
    total += _day_hours(e_day, datetime.combine(e_day, WORKDAY_START, tzinfo=app_tz), e_loc)

    # Días hábiles completos estrictamente intermedios
    cur = s_day + timedelta(days=1)
    while cur < e_day:
        if cur.weekday() < 5 and cur not in holiday_set:
            total += WORKDAY_HOURS
        cur += timedelta(days=1)
    return total


def _sla_target_business_hours(issue: JiraIssue) -> float:
    """Objetivo SLA en horas hábiles según criticidad y nivel de servicio."""
    prio = (_normalize_text(issue.priority) or "")
    if issue.is_incident or prio in ("high", "highest", "critical", "alta", "critica"):
        return 16.0  # ~1.6 a 2 días hábiles
    sl = (_issue_service_level_label(issue) or "").upper()
    if "L3" in sl:
        return 40.0  # ~4 a 5 días hábiles
    return 24.0  # ~2.4 a 3 días hábiles (L1/L2 estándar)


def compute_effective_sla_metrics(
    issue: JiraIssue,
    end_ref_dt: datetime,
    holiday_set: frozenset[date],
) -> dict[str, Any]:
    """
    Calcula el tiempo hábil efectivo bajo responsabilidad del equipo de soporte:
    - Detiene el reloj al pasar a Aprobación (Aprobación Ticket / en Proceso / Interna) o Cierre.
    - Pausa el reloj mientras está en Espera de Información del cliente.
    - Excluye fines de semana y feriados de Chile.
    """
    created_loc = to_tz_aware(issue.created_at_jira, settings.app_timezone)
    end_loc = to_tz_aware(end_ref_dt, settings.app_timezone)
    if not created_loc or not end_loc:
        return {
            "active_business_hours": 0.0,
            "effective_delivery_dt": end_loc,
            "target_business_hours": _sla_target_business_hours(issue),
            "paused_now": _is_sla_pause_status(issue.status) or _is_sla_stop_status(issue.status),
        }

    # Extraer transiciones de estado en orden cronológico
    histories = ((issue.raw_payload or {}).get("changelog") or {}).get("histories") or []
    transitions: list[tuple[datetime, str, str]] = []
    for hist in histories:
        h_dt = _parse_jira_iso(hist.get("created"))
        if not h_dt or h_dt > end_loc:
            continue
        for item in hist.get("items") or []:
            if item.get("field") == "status":
                transitions.append((h_dt, str(item.get("fromString") or ""), str(item.get("toString") or "")))
    transitions.sort(key=lambda x: x[0])

    effective_delivery_dt = end_loc
    active_hours = 0.0

    if transitions:
        # Detectar el instante de entrada al último bloque de estados de parada (Aprobación/Cierre)
        if issue.resolved_at_jira is not None:
            delivery_candidate: datetime | None = None
            for t_dt, f_st, to_st in transitions:
                if _is_sla_stop_status(to_st) and not _is_sla_stop_status(f_st):
                    delivery_candidate = t_dt
                elif not _is_sla_stop_status(to_st):
                    delivery_candidate = None
            if delivery_candidate is not None:
                effective_delivery_dt = delivery_candidate

        # Acumular únicamente segmentos activos (no pausados ni detenidos) hasta effective_delivery_dt
        cur_dt = created_loc
        cur_status = transitions[0][1]
        for t_dt, _f_st, to_st in transitions:
            seg_end = min(t_dt, effective_delivery_dt)
            if seg_end > cur_dt and not _is_sla_pause_status(cur_status) and not _is_sla_stop_status(cur_status):
                active_hours += _business_hours_between(cur_dt, seg_end, holiday_set)
            cur_dt = seg_end
            cur_status = to_st
            if cur_dt >= effective_delivery_dt:
                break

        if effective_delivery_dt > cur_dt and not _is_sla_pause_status(cur_status) and not _is_sla_stop_status(cur_status):
            active_hours += _business_hours_between(cur_dt, effective_delivery_dt, holiday_set)
    else:
        # Fallback si el ticket no trajo changelog: detectar autocierre de ~7 días tras último worklog
        if issue.resolved_at_jira is not None and issue.worklogs:
            wl_starts = [to_tz_aware(w.started_at, settings.app_timezone) for w in issue.worklogs if w.started_at]
            if wl_starts:
                last_wl = max(wl_starts)
                if (end_loc - last_wl).total_seconds() >= 120 * 3600:
                    effective_delivery_dt = max(created_loc, last_wl)
        active_hours = _business_hours_between(created_loc, effective_delivery_dt, holiday_set)

    return {
        "active_business_hours": round(active_hours, 2),
        "effective_delivery_dt": effective_delivery_dt,
        "target_business_hours": _sla_target_business_hours(issue),
        "paused_now": _is_sla_pause_status(issue.status) or _is_sla_stop_status(issue.status),
    }


def calculate_service_health(
    session: Session,
    start_date: date,
    end_date: date,
    client_text: str | None = None,
    agent_id: int | None = None,
    project_key: str | None = None,
    contract_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Calcula el Score de Salud del Servicio (0-100) y el desglose de sus 4 dimensiones ponderadas.
    """
    now = datetime.now(timezone.utc)
    today = date.today()
    contract_overrides = contract_overrides or {}

    # 1. Obtener tickets y worklogs del periodo y backlog abierto
    issues_in_period, worklogs_in_period = get_issues_and_worklogs_in_range(
        session, start_date, end_date, client_text=client_text
    )

    # Filtrar por agente si se especificó
    if agent_id is not None:
        worklogs_in_period = [w for w in worklogs_in_period if w.author_agent_id == agent_id]

    # Filtrar por proyecto si se especificó
    if project_key:
        p_key_norm = project_key.strip().upper()
        issues_in_period = [i for i in issues_in_period if i.project_key == p_key_norm]

    # Excluir tickets Cancelados de las métricas de periodo (SLA y consumo contractual)
    cancelled_in_period = [i for i in issues_in_period if _is_cancelled_issue(i)]
    issues_in_period = [i for i in issues_in_period if not _is_cancelled_issue(i)]

    # Todos los tickets sin fecha de resolución en base de datos
    open_query = (
        select(JiraIssue)
        .options(selectinload(JiraIssue.assignee_agent), selectinload(JiraIssue.worklogs))
        .filter(JiraIssue.resolved_at_jira.is_(None))
    )
    if project_key:
        open_query = open_query.filter(JiraIssue.project_key == project_key.strip().upper())
    open_issues_all = session.execute(open_query).scalars().all()

    # Si hay filtro de cliente, aplicarlo también al backlog
    norm_client = _normalize_client_filter(client_text)
    if norm_client:
        open_issues_all = [
            i for i in open_issues_all
            if _normalize_client_filter(_issue_client_label(i)) == norm_client
        ]

    # Excluir tickets Cancelados y estados terminales (ej. Terminado / statusCategory == done)
    # que no tienen resolved_at_jira en Jira para no distorsionar SLA ni Backlog abierto
    excluded_cancelled_count = sum(1 for i in open_issues_all if _is_cancelled_issue(i))
    excluded_done_without_res_count = sum(
        1 for i in open_issues_all if not _is_cancelled_issue(i) and _is_done_issue(i)
    )
    open_issues = [
        i for i in open_issues_all
        if not _is_cancelled_issue(i) and not _is_done_issue(i)
    ]

    # Tickets resueltos en el periodo (excluyendo cancelados)
    resolved_in_period = [
        i for i in issues_in_period
        if i.resolved_at_jira is not None
        and start_date <= to_tz_aware(i.resolved_at_jira, settings.app_timezone).date() <= end_date
    ]

    # =========================================================================
    # DIMENSIÓN 1: CUMPLIMIENTO SLA (Ponderación 40%)
    # Reloj calibrado en horas hábiles (L-V 08:30-18:30, sin feriados CL),
    # pausado en Espera de Información y detenido al pasar a Aprobación.
    # =========================================================================
    holiday_set = _cached_chile_holidays(min(start_date.year, today.year) - 1, max(end_date.year, today.year) + 1)

    # A) Cumplimiento promedio en tickets resueltos en el periodo
    resolved_with_sla = 0
    resolved_on_time = 0

    for iss in resolved_in_period:
        raw_fields = (iss.raw_payload or {}).get("fields") or {}
        due_str = raw_fields.get("duedate")
        created = iss.created_at_jira
        resolved = iss.resolved_at_jira

        # Verificar si hubo incumplimiento explícito en ciclos de JSM SLA nativo
        jsm_sla_breached = False
        for f_val in raw_fields.values():
            if isinstance(f_val, dict) and ("completedCycles" in f_val or "ongoingCycle" in f_val):
                cycles = list(f_val.get("completedCycles") or [])
                if f_val.get("ongoingCycle"):
                    cycles.append(f_val["ongoingCycle"])
                for cyc in cycles:
                    if isinstance(cyc, dict) and cyc.get("breached"):
                        jsm_sla_breached = True
                        break

        resolved_with_sla += 1
        if jsm_sla_breached:
            continue

        if created and resolved:
            sla_info = compute_effective_sla_metrics(iss, resolved, holiday_set)
            eff_delivery_dt = sla_info["effective_delivery_dt"] or to_tz_aware(resolved, settings.app_timezone)
            if due_str:
                try:
                    due_d = date.fromisoformat(due_str[:10])
                    if eff_delivery_dt.date() <= due_d:
                        resolved_on_time += 1
                except Exception:
                    if sla_info["active_business_hours"] <= sla_info["target_business_hours"]:
                        resolved_on_time += 1
            else:
                if sla_info["active_business_hours"] <= sla_info["target_business_hours"]:
                    resolved_on_time += 1
        else:
            resolved_on_time += 1

    if resolved_with_sla > 0:
        avg_compliance = round((resolved_on_time / resolved_with_sla) * 100.0, 1)
    else:
        avg_compliance = 95.0  # Base saludable si no hay cierres en el rango

    # B) Abiertos con SLA en riesgo o vencido (excluyendo tickets pausados en Aprobación / Espera de Cliente)
    total_open = len(open_issues)
    open_sla_paused_count = 0
    open_sla_at_risk_list: list[dict[str, Any]] = []

    for iss in open_issues:
        raw_fields = (iss.raw_payload or {}).get("fields") or {}
        due_str = raw_fields.get("duedate")
        created = iss.created_at_jira
        updated = iss.updated_at_jira or created or now
        age_days = round((now - created).total_seconds() / 86400.0, 1) if created else 0.0
        inactivity_days = round((now - updated).total_seconds() / 86400.0, 1)

        sla_info = compute_effective_sla_metrics(iss, now, holiday_set)
        if sla_info["paused_now"]:
            open_sla_paused_count += 1
            continue

        active_bh = sla_info["active_business_hours"]
        target_bh = sla_info["target_business_hours"]
        is_risk_or_breached = False
        reason = ""
        due_date_formatted = None

        if due_str:
            try:
                due_d = date.fromisoformat(due_str[:10])
                due_date_formatted = due_d.strftime("%Y-%m-%d")
                if due_d < today:
                    is_risk_or_breached = True
                    reason = f"Vencido el {due_d.strftime('%d/%m/%Y')}"
                elif due_d <= today + timedelta(days=2):
                    is_risk_or_breached = True
                    reason = f"En riesgo (vence el {due_d.strftime('%d/%m/%Y')})"
            except Exception:
                pass

        if not is_risk_or_breached and active_bh > target_bh:
            is_risk_or_breached = True
            reason = f"Excede objetivo hábil ({active_bh}h / {int(target_bh)}h hábiles)"

        if is_risk_or_breached:
            open_sla_at_risk_list.append({
                "key": iss.jira_key,
                "summary": iss.summary,
                "client": _issue_client_label(iss),
                "agent": iss.assignee_agent.name if iss.assignee_agent else "Sin Asignar",
                "status": iss.status,
                "priority": iss.priority or "Normal",
                "due_date": due_date_formatted,
                "age_days": age_days,
                "inactivity_days": inactivity_days,
                "active_business_hours": active_bh,
                "reason": reason,
            })

    open_sla_risk_count = len(open_sla_at_risk_list)
    risk_ratio = (open_sla_risk_count / total_open) if total_open > 0 else 0.0
    sla_penalty = round(risk_ratio * 20.0, 1)

    sla_score = max(0.0, min(100.0, round(avg_compliance - sla_penalty, 1)))
    pause_note = f" ({open_sla_paused_count} pausados en Aprobación/Espera)" if open_sla_paused_count > 0 else ""
    sla_explanation = (
        f"Cumplimiento hábil {avg_compliance}%; "
        f"−{sla_penalty} por {open_sla_risk_count} de {total_open} abiertos activos en riesgo{pause_note}."
    )

    # =========================================================================
    # DIMENSIÓN 2: BACKLOG Y ENVEJECIMIENTO (Ponderación 25%)
    # =========================================================================
    aging_threshold_days = 14
    stalled_threshold_days = 7

    aging_tickets_list: list[dict[str, Any]] = []
    stalled_tickets_list: list[dict[str, Any]] = []

    for iss in open_issues:
        created = iss.created_at_jira
        updated = iss.updated_at_jira or created or now
        age_days = round((now - created).total_seconds() / 86400.0, 1) if created else 0.0
        inactivity_days = round((now - updated).total_seconds() / 86400.0, 1)

        t_data = {
            "key": iss.jira_key,
            "summary": iss.summary,
            "client": _issue_client_label(iss),
            "agent": iss.assignee_agent.name if iss.assignee_agent else "Sin Asignar",
            "status": iss.status,
            "age_days": age_days,
            "inactivity_days": inactivity_days,
        }

        if age_days > aging_threshold_days:
            aging_tickets_list.append(t_data)
        if inactivity_days >= stalled_threshold_days:
            stalled_tickets_list.append(t_data)

    aging_count = len(aging_tickets_list)
    stalled_count = len(stalled_tickets_list)

    aging_ratio = (aging_count / total_open) if total_open > 0 else 0.0
    stalled_ratio = (stalled_count / total_open) if total_open > 0 else 0.0

    # Fórmula: Si la mayoría son antiguos y están estancados, el puntaje decae proporcionalmente
    backlog_score_raw = 100.0 - (aging_ratio * 50.0) - (stalled_ratio * 40.0)
    backlog_score = max(0.0, min(100.0, round(backlog_score_raw, 1)))
    backlog_explanation = f"{aging_count} de {total_open} abiertos son antiguos y {stalled_count} están estancados."

    # =========================================================================
    # DIMENSIÓN 3: CAPACIDAD DEL EQUIPO (Ponderación 20%)
    # =========================================================================
    b_days = len(business_days_between(start_date, end_date))
    expected_hours_per_agent = b_days * 8.0

    agent_hours_map = defaultdict(float)
    agent_tickets_map = defaultdict(set)
    for w in worklogs_in_period:
        a_name = w.author_agent.name if w.author_agent else "Sin Asignar"
        hrs = w.time_spent_seconds / 3600.0
        agent_hours_map[a_name] += hrs
        agent_tickets_map[a_name].add(w.issue_id)

    # Agentes activos (con worklogs o en sistema)
    all_agents_db = session.execute(select(Agent).filter(Agent.active.is_(True))).scalars().all()
    active_agent_names = {a.name for a in all_agents_db if a.name}
    for aname in agent_hours_map.keys():
        if aname != "Sin Asignar":
            active_agent_names.add(aname)

    num_agents = max(len(active_agent_names), len(agent_hours_map), 1)
    total_logged_team = sum(agent_hours_map.values())
    total_expected_team = num_agents * expected_hours_per_agent

    team_load_pct = (
        round((total_logged_team / total_expected_team) * 100.0, 1)
        if total_expected_team > 0 else 0.0
    )

    # Evaluación de carga: ideal 60%–100%
    if 60.0 <= team_load_pct <= 100.0:
        base_capacity_score = 100.0
    elif team_load_pct < 60.0:
        base_capacity_score = max(10.0, (team_load_pct / 60.0) * 100.0)
    else:  # Sobrecarga > 100%
        base_capacity_score = max(40.0, 100.0 - (team_load_pct - 100.0) * 1.5)

    # Coeficiente de variación para detectar desbalance entre agentes
    hours_values = [h for h in agent_hours_map.values() if h > 0]
    has_imbalance = False
    balance_penalty = 0.0
    if len(hours_values) >= 2:
        mean_h = sum(hours_values) / len(hours_values)
        if mean_h > 0:
            variance = sum((x - mean_h) ** 2 for x in hours_values) / len(hours_values)
            std_dev = math.sqrt(variance)
            cv = std_dev / mean_h
            if cv > 0.65:  # Alta disparidad en la carga
                has_imbalance = True
                balance_penalty = 15.0

    capacity_score = max(0.0, min(100.0, round(base_capacity_score - balance_penalty, 1)))
    imbalance_text = " Hay desbalance entre agentes (−15)." if has_imbalance else " Carga distribuida equitativamente."
    capacity_explanation = f"Carga del equipo {team_load_pct} % (ideal 60–100 %).{imbalance_text}"

    agent_breakdown: list[dict[str, Any]] = []
    for aname, ahrs in sorted(agent_hours_map.items(), key=lambda x: x[1], reverse=True):
        ag_load = round((ahrs / expected_hours_per_agent) * 100.0, 1) if expected_hours_per_agent > 0 else 0.0
        agent_breakdown.append({
            "agent_name": aname,
            "hours_logged": round(ahrs, 2),
            "tickets_attended": len(agent_tickets_map[aname]),
            "expected_hours": expected_hours_per_agent,
            "utilization_pct": ag_load,
            "status": "Sobrecargado" if ag_load > 105 else ("En Rango" if ag_load >= 60 else "Baja Carga"),
        })

    # =========================================================================
    # DIMENSIÓN 4: CONSUMO CONTRACTUAL (Ponderación 15%)
    # =========================================================================
    client_consumed_map = defaultdict(float)
    client_ticket_count = defaultdict(set)
    for iss in issues_in_period:
        cl_label = _issue_client_label(iss)
        hrs = sum(w.time_spent_seconds for w in iss.worklogs) / 3600.0
        client_consumed_map[cl_label] += hrs
        client_ticket_count[cl_label].add(iss.id)

    # Heurística y configuración de contratos
    current_day = today.day
    last_day_of_month = (
        (today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    ).day

    contracts_at_risk_list: list[dict[str, Any]] = []
    all_contracts_list: list[dict[str, Any]] = []

    for client_name, consumed in sorted(client_consumed_map.items(), key=lambda x: x[1], reverse=True):
        if client_name in ("Sin cliente", "Interno"):
            continue

        # Obtener bolsa configurada o heurística
        ovr = contract_overrides.get(client_name)
        contracted = 10.0
        end_date_str = None
        if isinstance(ovr, dict):
            contracted = float(ovr.get("hours") or 10.0)
            end_date_str = ovr.get("endDate")
        elif isinstance(ovr, (int, float)):
            contracted = float(ovr)
        else:
            if consumed > 40: contracted = 50.0
            elif consumed > 20: contracted = 30.0
            elif consumed > 10: contracted = 20.0
            else: contracted = 10.0

        burn_rate = round((consumed / max(contracted, 1.0)) * 100.0, 1)
        projected = (consumed / max(current_day, 1)) * last_day_of_month
        projected_burn_rate = round((projected / max(contracted, 1.0)) * 100.0, 1)

        is_risk = False
        risk_reason = "En Rango"
        if burn_rate >= 100.0:
            is_risk = True
            risk_reason = f"Bolsa Agotada ({burn_rate}%)"
        elif projected_burn_rate > 105.0:
            is_risk = True
            risk_reason = f"Riesgo de agotamiento proyectado ({projected_burn_rate}%)"

        if end_date_str:
            try:
                end_d = date.fromisoformat(end_date_str[:10])
                diff_d = (end_d - today).days
                if diff_d < 0:
                    is_risk = True
                    risk_reason = f"Vigencia Vencida hace {abs(diff_d)}d"
                elif diff_d <= 15:
                    is_risk = True
                    risk_reason = f"Vence en {diff_d} días"
            except Exception:
                pass

        contract_item = {
            "client": client_name,
            "contracted_hours": contracted,
            "consumed_hours": round(consumed, 2),
            "burn_rate": burn_rate,
            "projected_burn_rate": projected_burn_rate,
            "end_date": end_date_str,
            "is_risk": is_risk,
            "risk_reason": risk_reason,
            "ticket_count": len(client_ticket_count[client_name]),
        }
        all_contracts_list.append(contract_item)
        if is_risk:
            contracts_at_risk_list.append(contract_item)

    total_contracts = max(len(all_contracts_list), 1)
    contracts_at_risk_count = len(contracts_at_risk_list)
    healthy_contracts = max(0, total_contracts - contracts_at_risk_count)

    contracts_score = round((healthy_contracts / total_contracts) * 100.0, 1)
    contracts_explanation = f"{contracts_at_risk_count} de {total_contracts} contratos con consumo en riesgo."

    # =========================================================================
    # SCORE GLOBAL COMPUESTO (0 - 100)
    # =========================================================================
    weighted_sla = sla_score * 0.40
    weighted_backlog = backlog_score * 0.25
    weighted_capacity = capacity_score * 0.20
    weighted_contracts = contracts_score * 0.15

    global_score = round(weighted_sla + weighted_backlog + weighted_capacity + weighted_contracts)
    global_score = max(0, min(100, global_score))

    # Nivel y estado
    if global_score >= 80:
        health_status = "Óptimo"
        health_color = "green"
        health_badge = "success"
    elif global_score >= 60:
        health_status = "En Riesgo"
        health_color = "amber"
        health_badge = "warning"
    else:
        health_status = "Crítico"
        health_color = "red"
        health_badge = "danger"

    # =========================================================================
    # RECOMENDACIONES DE MEJORA ("¿Cómo subir el puntaje?")
    # =========================================================================
    recommendations: list[dict[str, Any]] = []

    if open_sla_risk_count > 0:
        pts_gain = round((open_sla_risk_count / max(total_open, 1)) * 20.0 * 0.40, 1)
        recommendations.append({
            "dimension": "Cumplimiento SLA",
            "icon": "⏱️",
            "title": f"Atender los {open_sla_risk_count} tickets con SLA en riesgo o vencidos",
            "action": f"Priorizar su resolución o reprogramación inmediata. Aportará hasta +{pts_gain} puntos directos al índice general.",
            "link": "/bulk-operations",
            "link_text": "Gestionar en Edición Masiva",
            "priority": "Alta" if sla_score < 70 else "Media",
        })

    if stalled_count > 0:
        pts_gain = round((stalled_count / max(total_open, 1)) * 40.0 * 0.25, 1)
        recommendations.append({
            "dimension": "Backlog y Envejecimiento",
            "icon": "📦",
            "title": f"Depurar y movilizar {stalled_count} tickets estancados (>7 días)",
            "action": f"Cerrar tickets resueltos o solicitar información mediante actualización masiva. Recuperará hasta +{pts_gain} puntos.",
            "link": "/bulk-operations",
            "link_text": "Filtrar y Depurar Backlog",
            "priority": "Alta" if backlog_score < 50 else "Media",
        })

    if has_imbalance:
        recommendations.append({
            "dimension": "Capacidad del Equipo",
            "icon": "⚖️",
            "title": "Equilibrar la asignación de carga de trabajo entre agentes",
            "action": "Se detecta desbalance significativo. Reasignar tickets hacia agentes con baja carga eliminará la penalización de −15 puntos (+3.0 pts al score general).",
            "link": "/agents",
            "link_text": "Ver Carga de Agentes",
            "priority": "Media",
        })

    if contracts_at_risk_count > 0:
        pts_gain = round((contracts_at_risk_count / max(total_contracts, 1)) * 100.0 * 0.15, 1)
        recommendations.append({
            "dimension": "Consumo Contractual",
            "icon": "💼",
            "title": f"Gestionar {contracts_at_risk_count} contratos/bolsas en riesgo",
            "action": f"Coordinar ampliación de horas contratadas o facturación de exceso para los clientes con sobreconsumo. Recuperará hasta +{pts_gain} puntos.",
            "link": "/hours-consumption",
            "link_text": "Revisar Bolsas de Horas",
            "priority": "Media",
        })

    return {
        "global_score": global_score,
        "health_status": health_status,
        "health_color": health_color,
        "health_badge": health_badge,
        "legend": "Verde ≥ 80 · ámbar 60–79 · rojo < 60",
        "exclusions": {
            "cancelled_excluded": excluded_cancelled_count,
            "cancelled_in_period": len(cancelled_in_period),
            "done_without_resolution_excluded": excluded_done_without_res_count,
        },
        "period": {
            "start_date": start_date.strftime("%Y-%m-%d"),
            "end_date": end_date.strftime("%Y-%m-%d"),
            "days_count": (end_date - start_date).days + 1,
            "business_days": b_days,
        },
        "dimensions": [
            {
                "id": "sla",
                "name": "Cumplimiento SLA",
                "weight": 40,
                "score": sla_score,
                "weighted_score": round(weighted_sla, 2),
                "explanation": sla_explanation,
                "status": "Crítico" if sla_score < 60 else ("En Riesgo" if sla_score < 80 else "Óptimo"),
                "status_color": "red" if sla_score < 60 else ("amber" if sla_score < 80 else "green"),
                "metrics": {
                    "avg_compliance": avg_compliance,
                    "penalty": sla_penalty,
                    "open_at_risk": open_sla_risk_count,
                    "open_paused": open_sla_paused_count,
                    "total_open": total_open,
                    "resolved_in_period": len(resolved_in_period),
                    "resolved_on_time": resolved_on_time,
                },
            },
            {
                "id": "backlog",
                "name": "Backlog y envejecimiento",
                "weight": 25,
                "score": backlog_score,
                "weighted_score": round(weighted_backlog, 2),
                "explanation": backlog_explanation,
                "status": "Crítico" if backlog_score < 60 else ("En Riesgo" if backlog_score < 80 else "Óptimo"),
                "status_color": "red" if backlog_score < 60 else ("amber" if backlog_score < 80 else "green"),
                "metrics": {
                    "total_open": total_open,
                    "aging_count": aging_count,
                    "stalled_count": stalled_count,
                    "aging_pct": round(aging_ratio * 100.0, 1),
                    "stalled_pct": round(stalled_ratio * 100.0, 1),
                },
            },
            {
                "id": "capacity",
                "name": "Capacidad del equipo",
                "weight": 20,
                "score": capacity_score,
                "weighted_score": round(weighted_capacity, 2),
                "explanation": capacity_explanation,
                "status": "Crítico" if capacity_score < 60 else ("En Riesgo" if capacity_score < 80 else "Óptimo"),
                "status_color": "red" if capacity_score < 60 else ("amber" if capacity_score < 80 else "green"),
                "metrics": {
                    "team_load_pct": team_load_pct,
                    "ideal_range": "60–100 %",
                    "total_logged_hours": round(total_logged_team, 1),
                    "total_expected_hours": round(total_expected_team, 1),
                    "num_agents": num_agents,
                    "has_imbalance": has_imbalance,
                    "balance_penalty": balance_penalty,
                },
            },
            {
                "id": "contracts",
                "name": "Consumo contractual",
                "weight": 15,
                "score": contracts_score,
                "weighted_score": round(weighted_contracts, 2),
                "explanation": contracts_explanation,
                "status": "Crítico" if contracts_score < 60 else ("En Riesgo" if contracts_score < 80 else "Óptimo"),
                "status_color": "red" if contracts_score < 60 else ("amber" if contracts_score < 80 else "green"),
                "metrics": {
                    "total_contracts": total_contracts,
                    "contracts_at_risk": contracts_at_risk_count,
                    "healthy_contracts": healthy_contracts,
                },
            },
        ],
        "drilldowns": {
            "open_sla_at_risk": open_sla_at_risk_list[:50],
            "stalled_tickets": stalled_tickets_list[:50],
            "aging_tickets": aging_tickets_list[:50],
            "agent_breakdown": agent_breakdown,
            "contracts_at_risk": contracts_at_risk_list,
            "all_contracts": all_contracts_list,
        },
        "recommendations": recommendations,
    }
