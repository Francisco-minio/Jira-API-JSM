"""
Servicio de generación de métricas completas para el Informe Ejecutivo Anual
del Helpdesk Jira (MABC), usando el reloj SLA calibrado en horas hábiles.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timezone
import statistics
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models import JiraIssue, JiraWorklog, SyncState
from app.services.calendar import business_days_between, to_tz_aware
from app.services.reports import (
    _classify_ticket_topic,
    _extract_issue_field_text,
    _is_status_resolved,
    _issue_client_label,
    _issue_service_level_label,
    build_visits_report,
)
from app.services.service_health import (
    _cached_chile_holidays,
    _is_cancelled_issue,
    _is_done_issue,
    _is_sla_pause_status,
    _is_sla_stop_status,
    calculate_service_health,
    compute_effective_sla_metrics,
)

settings = get_settings()


def _pct(part: float, whole: float) -> float:
    return round((part / whole) * 100.0, 1) if whole else 0.0


def _quantiles(vals: list[float]) -> dict[str, Any]:
    if not vals:
        return {"count": 0, "avg": 0.0, "median": 0.0, "p75": 0.0, "p90": 0.0}
    s = sorted(vals)
    n = len(s)
    return {
        "count": n,
        "avg": round(sum(s) / n, 2),
        "median": round(statistics.median(s), 2),
        "p75": round(s[min(n - 1, int(n * 0.75))], 2),
        "p90": round(s[min(n - 1, int(n * 0.90))], 2),
    }


def build_annual_executive_report(session: Session, year: int | None = None) -> dict[str, Any]:
    """Construye el dataset ejecutivo anual consolidado desde PostgreSQL."""
    tz = settings.app_timezone
    now = datetime.now(timezone.utc)
    now_local = to_tz_aware(now, tz)
    today = now_local.date()

    target_year = int(year or today.year)
    year_start = date(target_year, 1, 1)
    year_end = min(date(target_year, 12, 31), today) if target_year == today.year else date(target_year, 12, 31)
    holiday_set = _cached_chile_holidays(target_year - 1, target_year + 1)

    sync_row = session.scalar(select(SyncState).where(SyncState.name == "jira_last_sync"))
    last_sync_str = sync_row.value if sync_row else None

    issues = session.scalars(
        select(JiraIssue).options(
            selectinload(JiraIssue.assignee_agent),
            selectinload(JiraIssue.reporter_client),
            selectinload(JiraIssue.organizations),
            selectinload(JiraIssue.worklogs).selectinload(JiraWorklog.author_agent),
        )
    ).all()

    worklogs = session.scalars(
        select(JiraWorklog).options(
            selectinload(JiraWorklog.author_agent),
            selectinload(JiraWorklog.issue),
        )
    ).all()

    issues_yr = [
        i for i in issues
        if i.created_at_jira and to_tz_aware(i.created_at_jira, tz).year == target_year
    ]
    yr_valid = [i for i in issues_yr if not _is_cancelled_issue(i)]
    resolved_yr = [
        i for i in issues
        if i.resolved_at_jira
        and to_tz_aware(i.resolved_at_jira, tz).year == target_year
        and not _is_cancelled_issue(i)
    ]
    worklogs_yr = [
        w for w in worklogs
        if w.started_at and to_tz_aware(w.started_at, tz).year == target_year
    ]

    # Evolución mensual
    month_names = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
    monthly: dict[str, dict[str, Any]] = {}
    for m in range(1, 13):
        key = f"{target_year}-{m:02d}"
        monthly[key] = {
            "month": key,
            "label": f"{month_names[m - 1]} {target_year}",
            "created": 0,
            "valid": 0,
            "cancelled": 0,
            "resolved": 0,
            "hours": 0.0,
            "worklogs": 0,
            "sla_eval": 0,
            "sla_ok": 0,
        }

    for i in issues_yr:
        mk = to_tz_aware(i.created_at_jira, tz).strftime("%Y-%m")
        monthly[mk]["created"] += 1
        if _is_cancelled_issue(i):
            monthly[mk]["cancelled"] += 1
        else:
            monthly[mk]["valid"] += 1

    # SLA calibrado sobre resueltos del año
    agent_sla: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0, "ok": 0, "bh_list": []})
    cal_bh_resolved: list[float] = []
    cal_sla_total = 0
    cal_sla_ok = 0
    due_total = 0
    due_ok = 0

    for i in resolved_yr:
        mk = to_tz_aware(i.resolved_at_jira, tz).strftime("%Y-%m")
        if mk in monthly:
            monthly[mk]["resolved"] += 1

        if i.created_at_jira and i.resolved_at_jira:
            sla_info = compute_effective_sla_metrics(i, i.resolved_at_jira, holiday_set)
            bh = sla_info["active_business_hours"]
            cal_bh_resolved.append(bh)
            raw_fields = (i.raw_payload or {}).get("fields") or {}
            due_str = raw_fields.get("duedate")
            eff_d = sla_info["effective_delivery_dt"] or to_tz_aware(i.resolved_at_jira, tz)
            if due_str:
                try:
                    due_d = date.fromisoformat(due_str[:10])
                    ok = eff_d.date() <= due_d
                    due_total += 1
                    if ok:
                        due_ok += 1
                except Exception:
                    ok = bh <= sla_info["target_business_hours"]
            else:
                ok = bh <= sla_info["target_business_hours"]

            cal_sla_total += 1
            if ok:
                cal_sla_ok += 1
            if mk in monthly:
                monthly[mk]["sla_eval"] += 1
                if ok:
                    monthly[mk]["sla_ok"] += 1
            ag = i.assignee_agent.name if i.assignee_agent else "Sin asignar"
            agent_sla[ag]["total"] += 1
            if ok:
                agent_sla[ag]["ok"] += 1
            agent_sla[ag]["bh_list"].append(bh)

    for w in worklogs_yr:
        mk = to_tz_aware(w.started_at, tz).strftime("%Y-%m")
        if mk in monthly:
            monthly[mk]["hours"] += w.time_spent_seconds / 3600.0
            monthly[mk]["worklogs"] += 1

    monthly_rows = []
    for k in sorted(monthly.keys()):
        v = monthly[k]
        monthly_rows.append({
            "month": v["month"],
            "label": v["label"],
            "created": v["created"],
            "valid": v["valid"],
            "cancelled": v["cancelled"],
            "resolved": v["resolved"],
            "net_delta": v["valid"] - v["resolved"],
            "hours": round(v["hours"], 2),
            "worklogs": v["worklogs"],
            "sla_pct": _pct(v["sla_ok"], v["sla_eval"]),
        })

    # Backlog abierto actual (excluyendo Cancelado y Terminado)
    open_active = [i for i in issues if not _is_cancelled_issue(i) and not _is_done_issue(i)]
    open_by_status = Counter(i.status for i in open_active)
    open_by_client = Counter(_issue_client_label(i) for i in open_active)
    open_by_agent = Counter(i.assignee_agent.name if i.assignee_agent else "Sin Asignar" for i in open_active)

    open_in_our_court = 0
    open_paused = 0
    open_aging_90 = 0
    open_stalled_7 = 0
    open_stalled_30 = 0
    open_with_0h = 0

    for i in open_active:
        age = (now - i.created_at_jira).total_seconds() / 86400.0 if i.created_at_jira else 0
        upd = i.updated_at_jira or i.created_at_jira or now
        inact = (now - upd).total_seconds() / 86400.0
        if _is_sla_pause_status(i.status) or _is_sla_stop_status(i.status):
            open_paused += 1
        else:
            open_in_our_court += 1
        if age > 90:
            open_aging_90 += 1
        if inact >= 7:
            open_stalled_7 += 1
        if inact >= 30:
            open_stalled_30 += 1
        if sum(w.time_spent_seconds for w in i.worklogs) == 0:
            open_with_0h += 1

    # Calidad, TTFA, FCR, Auditoría, Temáticas y Categorías
    ttfa_list: list[float] = []
    raw_res_list: list[float] = []
    wl_lag_list: list[float] = []
    reopened_cnt = 0
    fcr_cnt = 0
    done_yr_cnt = 0
    orphan_0h = 0
    missing_client = 0
    missing_sl = 0
    missing_cat = 0
    missing_org = 0

    topics_t = Counter()
    topics_h: dict[str, float] = defaultdict(float)
    cats_t = Counter()
    sl_t = Counter()
    sl_h: dict[str, float] = defaultdict(float)
    client_t = defaultdict(lambda: {"valid": 0, "resolved": 0, "cancelled": 0})

    for i in issues_yr:
        cl = _issue_client_label(i)
        if _is_cancelled_issue(i):
            client_t[cl]["cancelled"] += 1
            continue
        client_t[cl]["valid"] += 1
        if _is_done_issue(i):
            client_t[cl]["resolved"] += 1

        hrs = sum(w.time_spent_seconds for w in i.worklogs) / 3600.0
        sl = _issue_service_level_label(i)
        sl_t[sl] += 1
        sl_h[sl] += hrs
        cat = _extract_issue_field_text(i, settings.jira_categoria_ticket_field_id) or "Sin categoría"
        cats_t[cat] += 1
        topic = _classify_ticket_topic(i.summary or "", " ".join((w.comment or "") for w in i.worklogs[:2]))
        topics_t[topic] += 1
        topics_h[topic] += hrs

        if cl == "Sin cliente":
            missing_client += 1
        if sl == "Sin nivel":
            missing_sl += 1
        if cat == "Sin categoría":
            missing_cat += 1
        if not i.organizations:
            missing_org += 1

        if i.worklogs and i.created_at_jira:
            starts = [w.started_at for w in i.worklogs if w.started_at]
            if starts:
                ttfa = (min(starts) - i.created_at_jira).total_seconds() / 3600.0
                if 0 <= ttfa <= 24 * 120:
                    ttfa_list.append(ttfa)

        reopened = False
        for h in ((i.raw_payload or {}).get("changelog") or {}).get("histories") or []:
            for it in h.get("items") or []:
                if it.get("field") == "status" and _is_status_resolved(it.get("fromString")) and not _is_status_resolved(it.get("toString")):
                    reopened = True
        if reopened:
            reopened_cnt += 1

        if _is_done_issue(i):
            done_yr_cnt += 1
            authors = {w.author_agent_id for w in i.worklogs if w.author_agent_id is not None}
            if hrs == 0 and len(i.worklogs) == 0:
                orphan_0h += 1
            if len(i.worklogs) == 1 and len(authors) <= 1 and not reopened:
                fcr_cnt += 1
            if i.resolved_at_jira and i.created_at_jira:
                rh = (i.resolved_at_jira - i.created_at_jira).total_seconds() / 3600.0
                if rh >= 0:
                    raw_res_list.append(rh)

    # Horas por cliente y agente en el año
    client_hours: dict[str, float] = defaultdict(float)
    agent_stats = defaultdict(lambda: {"hours": 0.0, "worklogs": 0, "tickets": set(), "l12": 0.0, "l3": 0.0})
    for w in worklogs_yr:
        hrs = w.time_spent_seconds / 3600.0
        cl = _issue_client_label(w.issue) if w.issue else "Sin cliente"
        client_hours[cl] += hrs

        ag = w.author_agent.name if w.author_agent else "Sin asignar"
        agent_stats[ag]["hours"] += hrs
        agent_stats[ag]["worklogs"] += 1
        agent_stats[ag]["tickets"].add(w.issue_id)
        sl = (_issue_service_level_label(w.issue) if w.issue else "").upper()
        if "L3" in sl:
            agent_stats[ag]["l3"] += hrs
        elif "L1" in sl or "L2" in sl:
            agent_stats[ag]["l12"] += hrs

        if w.started_at and w.updated_at_jira:
            lag = (w.updated_at_jira - w.started_at).total_seconds() / 3600.0
            if 0 <= lag <= 24 * 60:
                wl_lag_list.append(lag)

    total_hours_yr = round(sum(w.time_spent_seconds for w in worklogs_yr) / 3600.0, 2)
    sorted_clients = sorted(client_hours.items(), key=lambda x: x[1], reverse=True)

    cum = 0.0
    pareto_50 = 0
    pareto_80 = 0
    for idx, (_c, h) in enumerate(sorted_clients, 1):
        cum += h
        if not pareto_50 and total_hours_yr > 0 and cum / total_hours_yr >= 0.50:
            pareto_50 = idx
        if not pareto_80 and total_hours_yr > 0 and cum / total_hours_yr >= 0.80:
            pareto_80 = idx

    top_clients = []
    for cl, h in sorted_clients[:15]:
        ct = client_t[cl]
        top_clients.append({
            "client": cl,
            "hours": round(h, 2),
            "share_pct": _pct(h, total_hours_yr),
            "tickets_valid": ct["valid"],
            "resolved": ct["resolved"],
            "open_backlog": open_by_client.get(cl, 0),
            "avg_h_ticket": round(h / ct["valid"], 2) if ct["valid"] else 0.0,
        })

    # Visitas del año + Salud del Servicio
    visits_report = build_visits_report(session, year_start, year_end)
    visits_by_agent = {
        a.get("agent_name"): int(a.get("total_visits") or 0)
        for a in (visits_report.get("agents") or [])
    }

    health_annual = calculate_service_health(session, year_start, year_end)
    b_days_yr = len(business_days_between(year_start, year_end))

    agents_rows = []
    for ag, st in sorted(agent_stats.items(), key=lambda x: x[1]["hours"], reverse=True):
        s_ag = agent_sla[ag]
        agents_rows.append({
            "agent": ag,
            "hours": round(st["hours"], 2),
            "share_pct": _pct(st["hours"], total_hours_yr),
            "tickets": len(st["tickets"]),
            "avg_h_ticket": round(st["hours"] / len(st["tickets"]), 2) if st["tickets"] else 0.0,
            "sla_pct": _pct(s_ag["ok"], s_ag["total"]),
            "median_bh": round(statistics.median(s_ag["bh_list"]), 2) if s_ag["bh_list"] else 0.0,
            "l12_hours": round(st["l12"], 2),
            "l3_hours": round(st["l3"], 2),
            "visits": visits_by_agent.get(ag, 0),
            "open_assigned": open_by_agent.get(ag, 0),
        })

    sin_cliente_hours = round(client_hours.get("Sin cliente", 0.0), 2)
    aprob_open = open_by_status.get("Aprobación Ticket", 0) + open_by_status.get("Aprobación Interna", 0)

    recommendations = [
        f"Aprobar/cerrar en lote los {aprob_open} tickets en estado Aprobación ({_pct(aprob_open, len(open_active))}% del backlog activo) desde Edición Masiva -> Aprobar/Rechazar (JSM).",
        f"Depurar los {open_aging_90} tickets abiertos con más de 90 días de antigüedad y reasignar/gestionar los {open_in_our_court} tickets actualmente activos en cancha del equipo.",
        f"Imputar las {sin_cliente_hours} horas registradas en 'Sin cliente' ({missing_client} tickets válidos) y normalizar variantes de nombres en customfield_10495 para evitar fugas de facturación.",
        f"Revisar reglas de correo automático que generaron {len(issues_yr) - len(yr_valid)} tickets cancelados ({_pct(len(issues_yr) - len(yr_valid), len(issues_yr))}% del volumen anual).",
        "Desactivar en el catálogo de agentes a ex-técnicos o cuentas no operativas para reflejar la utilización real del equipo en Salud del Servicio.",
    ]

    return {
        "year": target_year,
        "period": {
            "start": year_start.isoformat(),
            "end": year_end.isoformat(),
            "business_days": b_days_yr,
            "generated_at": now_local.strftime("%d/%m/%Y %H:%M"),
            "last_sync": last_sync_str,
        },
        "kpis": {
            "created_total": len(issues_yr),
            "created_valid": len(yr_valid),
            "cancelled": len(issues_yr) - len(yr_valid),
            "cancel_rate_pct": _pct(len(issues_yr) - len(yr_valid), len(issues_yr)),
            "resolved": len(resolved_yr),
            "resolution_ratio_pct": _pct(len(resolved_yr), len(yr_valid)),
            "hours_logged": total_hours_yr,
            "worklogs_count": len(worklogs_yr),
            "avg_hours_per_ticket": round(total_hours_yr / len(yr_valid), 2) if yr_valid else 0.0,
            "sla_calibrated_pct": _pct(cal_sla_ok, cal_sla_total),
            "sla_ok_count": cal_sla_ok,
            "sla_eval_count": cal_sla_total,
            "effective_bh": _quantiles(cal_bh_resolved),
            "raw_res_h": _quantiles(raw_res_list),
            "ttfa_h": _quantiles(ttfa_list),
            "wl_lag_h": _quantiles(wl_lag_list),
            "due_date_pct": _pct(due_ok, due_total),
            "fcr_pct": _pct(fcr_cnt, done_yr_cnt),
            "reopen_pct": _pct(reopened_cnt, len(yr_valid)),
            "unique_clients": len([c for c, h in client_hours.items() if h > 0 and c != "Sin cliente"]),
            "pareto_50": pareto_50,
            "pareto_80": pareto_80,
        },
        "health": {
            "global_score": health_annual["global_score"],
            "status": health_annual["health_status"],
            "dimensions": health_annual["dimensions"],
            "exclusions": health_annual.get("exclusions") or {},
        },
        "monthly": monthly_rows,
        "backlog": {
            "total_open": len(open_active),
            "in_our_court": open_in_our_court,
            "paused": open_paused,
            "aging_90": open_aging_90,
            "stalled_7": open_stalled_7,
            "stalled_30": open_stalled_30,
            "open_0h": open_with_0h,
            "by_status": open_by_status.most_common(),
        },
        "audit": {
            "orphan_0h": orphan_0h,
            "orphan_0h_pct": _pct(orphan_0h, done_yr_cnt),
            "missing_client": missing_client,
            "missing_client_pct": _pct(missing_client, len(yr_valid)),
            "missing_client_hours": sin_cliente_hours,
            "missing_sl": missing_sl,
            "missing_sl_pct": _pct(missing_sl, len(yr_valid)),
            "missing_cat": missing_cat,
            "missing_cat_pct": _pct(missing_cat, len(yr_valid)),
            "missing_org_pct": _pct(missing_org, len(yr_valid)),
        },
        "top_clients": top_clients,
        "agents": agents_rows,
        "visits": {
            "kpis": {
                **(visits_report.get("kpis") or {}),
                "clients_visited": len(visits_report.get("clients") or []),
            },
            "top_clients": (visits_report.get("clients") or [])[:10],
        },
        "topics": [
            {"topic": k, "tickets": v, "share_pct": _pct(v, len(yr_valid)), "hours": round(topics_h[k], 2)}
            for k, v in topics_t.most_common(9)
        ],
        "categories": cats_t.most_common(8),
        "service_levels": [
            {"level": k, "tickets": v, "hours": round(sl_h[k], 2)}
            for k, v in sl_t.most_common()
        ],
        "recommendations": recommendations,
    }
