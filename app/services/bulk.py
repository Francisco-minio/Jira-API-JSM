"""
Servicio para operaciones masivas en Jira (Bulk Operations).
Permite filtrar tickets con JQL o filtros estructurados y ejecutar cambios masivos
(Organizaciones, Etiquetas, Asignado, Comentarios, etc.) con soporte para simulación (Dry Run).
"""
from __future__ import annotations

from datetime import date, datetime
import logging
import re
from typing import Any
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.services.jira import JiraClient

logger = logging.getLogger(__name__)
settings = get_settings()
APP_TZ = ZoneInfo(settings.app_timezone)

ORG_FIELD = settings.jira_organization_field_id or "customfield_10002"
CLIENT_FIELD = settings.jira_client_field_id or "customfield_10495"
SERVICE_LEVEL_FIELD = settings.jira_service_level_field_id or "customfield_10528"
CATEGORY_FIELD = settings.jira_categoria_ticket_field_id or "customfield_10396"
APPROVERS_FIELD = "customfield_10003"


def _parse_jira_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        norm = str(raw).strip().replace("Z", "+00:00")
        if re.search(r"[+-]\d{4}$", norm):
            norm = norm[:-2] + ":" + norm[-2:]
        return datetime.fromisoformat(norm).astimezone(APP_TZ)
    except Exception:
        return None


def _extract_custom_label(raw: Any, default: str = "") -> str:
    if raw is None:
        return default
    if isinstance(raw, str):
        return raw.strip() or default
    if isinstance(raw, dict):
        return str(raw.get("value") or raw.get("name") or raw.get("displayName") or default).strip() or default
    if isinstance(raw, list):
        parts = [_extract_custom_label(x, "") for x in raw]
        joined = ", ".join(p for p in parts if p)
        return joined or default
    return str(raw).strip() or default


def _plural_days(n: int) -> str:
    return f"{n} día" if n == 1 else f"{n} días"


def _compute_ticket_timing_metrics(fields: dict[str, Any], status_name: str, priority_name: str) -> dict[str, Any]:
    """Calcula fechas legibles, días abierto, inactividad, atraso y estado en backlog para un ticket."""
    now_dt = datetime.now(APP_TZ)
    today = now_dt.date()

    created_dt = _parse_jira_dt(fields.get("created"))
    updated_dt = _parse_jira_dt(fields.get("updated")) or created_dt
    resolved_dt = _parse_jira_dt(fields.get("resolutiondate"))

    due_raw = fields.get("duedate")
    due_d: date | None = None
    if due_raw:
        try:
            due_d = date.fromisoformat(str(due_raw)[:10])
        except Exception:
            due_d = None

    st_low = (status_name or "").strip().lower()
    is_closed = bool(resolved_dt) or any(
        k in st_low for k in ("cerrado", "resuelto", "cancelado", "finalizado", "done", "closed", "resolved", "terminado", "completado")
    )
    is_paused = any(k in st_low for k in ("espera", "aprobaci", "pendiente cliente", "waiting", "approval"))

    ref_dt = resolved_dt if (is_closed and resolved_dt) else now_dt
    days_open = max(0, int((ref_dt - created_dt).total_seconds() // 86400)) if created_dt else 0
    days_inactive = max(0, int((now_dt - updated_dt).total_seconds() // 86400)) if updated_dt else 0

    # Objetivo SLA orientativo en días corridos cuando no hay duedate
    p_low = (priority_name or "").strip().lower()
    if any(k in p_low for k in ("highest", "crític", "critic", "urgente", "high", "alta")):
        sla_target_days = 1
    elif any(k in p_low for k in ("low", "baja", "lowest")):
        sla_target_days = 3
    else:
        sla_target_days = 2

    # Cálculo de atraso legible
    delay_days = 0
    if is_closed:
        if due_d and resolved_dt:
            diff = (resolved_dt.date() - due_d).days
            if diff > 0:
                delay_days = diff
                delay_label = f"Cerrado con {_plural_days(diff)} de atraso (vencía el {due_d.strftime('%d/%m/%Y')})"
            else:
                delay_label = f"Resuelto en plazo ({resolved_dt.strftime('%d/%m/%Y')})"
        elif resolved_dt:
            delay_label = f"Resuelto el {resolved_dt.strftime('%d/%m/%Y')}"
        else:
            delay_label = f"Cerrado ({status_name})"
    elif due_d:
        diff = (today - due_d).days
        if diff > 0:
            delay_days = diff
            delay_label = f"{_plural_days(diff)} de atraso (vencido el {due_d.strftime('%d/%m/%Y')})"
        elif diff == 0:
            delay_label = f"Vence hoy ({due_d.strftime('%d/%m/%Y')})"
        else:
            delay_label = f"En plazo (vence el {due_d.strftime('%d/%m/%Y')}, faltan {_plural_days(-diff)})"
    else:
        excess = days_open - sla_target_days
        if is_paused:
            delay_label = f"SLA pausado en '{status_name}' ({_plural_days(days_open)} desde creación)"
        elif excess > 0:
            delay_days = excess
            delay_label = f"{_plural_days(excess)} sobre SLA objetivo ({_plural_days(days_open)} abierto, sin fecha límite)"
        else:
            delay_label = f"En plazo ({_plural_days(days_open)} abierto, sin fecha límite)"

    # Clasificación de backlog legible (alineada con Salud del Servicio: >14d antiguo, >=7d estancado)
    if is_closed:
        backlog_label = f"Fuera de backlog ({status_name})"
    elif is_paused:
        backlog_label = f"Pausado en backlog ({status_name} · {_plural_days(days_open)} abierto · {_plural_days(days_inactive)} sin movimiento)"
    elif days_open > 14 and days_inactive >= 7:
        backlog_label = f"Backlog crítico — Antiguo y Estancado ({_plural_days(days_open)} abierto · {_plural_days(days_inactive)} sin movimiento)"
    elif days_open > 14:
        backlog_label = f"Backlog antiguo ({_plural_days(days_open)} abierto · {_plural_days(days_inactive)} sin movimiento)"
    elif days_inactive >= 7:
        backlog_label = f"Backlog estancado ({_plural_days(days_open)} abierto · {_plural_days(days_inactive)} sin movimiento)"
    else:
        backlog_label = f"Backlog activo al día ({_plural_days(days_open)} abierto · {_plural_days(days_inactive)} sin movimiento)"

    return {
        "created_display": created_dt.strftime("%d/%m/%Y") if created_dt else "Sin fecha",
        "updated_display": updated_dt.strftime("%d/%m/%Y") if updated_dt else "Sin fecha",
        "due_date": due_d.isoformat() if due_d else "",
        "due_date_display": due_d.strftime("%d/%m/%Y") if due_d else "Sin fecha límite",
        "days_open": days_open,
        "days_open_display": _plural_days(days_open),
        "days_inactive": days_inactive,
        "days_inactive_display": _plural_days(days_inactive),
        "delay_days": delay_days,
        "delay_display": delay_label,
        "backlog_status": backlog_label,
    }


def _get_current_jira_account_id(jira: JiraClient) -> str | None:
    """Obtiene y cachea en la instancia el accountId del usuario autenticado en Jira API."""
    cached = getattr(jira, "_cached_myself_account_id", None)
    if cached:
        return cached
    try:
        resp = jira.session.get(f"{jira.base_url}/rest/api/3/myself", timeout=15)
        if resp.ok:
            acc_id = resp.json().get("accountId")
            if acc_id:
                setattr(jira, "_cached_myself_account_id", acc_id)
                return acc_id
    except Exception as exc:
        logger.warning("No se pudo obtener /myself en Jira: %s", exc)
    return None


def _get_pending_jsm_approval(jira: JiraClient, issue_key: str) -> tuple[dict[str, Any] | None, str | None]:
    """
    Consulta la API de aprobaciones de JSM para un ticket y retorna
    (aprobacion_pendiente, mensaje_error).
    """
    ap_url = f"{jira.base_url}/rest/servicedeskapi/request/{issue_key}/approval"
    resp = jira.session.get(ap_url, timeout=15)
    if not resp.ok:
        if resp.status_code == 404 and "vpOriginMissing" in resp.text:
            return None, "El ticket no tiene Tipo de Solicitud de portal JSM configurado (vpOriginMissing); no admite aprobación JSM."
        return None, f"Error consultando aprobaciones JSM ({resp.status_code}): {resp.text[:220]}"

    values = resp.json().get("values") or []
    pending = next((v for v in values if (v.get("finalDecision") or "").lower() == "pending"), None)
    if not pending:
        return None, "El ticket no tiene ninguna aprobación JSM pendiente actualmente."
    return pending, None


def _format_seconds_human(seconds: int | None) -> str:
    """Convierte segundos a formato legible tipo '1h 30m' o '45m'."""
    sec = int(seconds or 0)
    if sec <= 0:
        return "0m"
    total_mins = sec // 60
    hours, mins = divmod(total_mins, 60)
    if hours > 0 and mins > 0:
        return f"{hours}h {mins}m"
    if hours > 0:
        return f"{hours}h"
    return f"{mins}m"


def _parse_duration_to_seconds(raw: Any) -> tuple[int, str]:
    """
    Parsea duraciones tipo Jira ('30m', '1h', '1h 30m', '1d 2h', '45min')
    o números decimales en horas ('0.5', '1.5', '2') a (segundos, etiqueta_legible).
    """
    if raw is None:
        return 0, "0m"
    if isinstance(raw, (int, float)):
        sec = int(round(float(raw) * 3600))
        return sec, _format_seconds_human(sec)

    text = str(raw).strip().lower().replace(",", ".")
    if not text:
        return 0, "0m"

    # Número puro -> se interpreta como horas (ej: "1.5" = 1h 30m, "0.5" = 30m)
    if re.fullmatch(r"\d+(\.\d+)?", text):
        sec = int(round(float(text) * 3600))
        return sec, _format_seconds_human(sec)

    # Formato con unidades: w, d, h, m / min / hrs / horas
    pattern = re.findall(r"(\d+(?:\.\d+)?)\s*(w|sem|d|dias?|h|hrs?|horas?|m|min|mins?)\b", text)
    if not pattern:
        return 0, "0m"

    total_seconds = 0.0
    for num_str, unit in pattern:
        val = float(num_str)
        if unit in ("w", "sem"):
            total_seconds += val * 5 * 8 * 3600
        elif unit.startswith("d"):
            total_seconds += val * 8 * 3600
        elif unit.startswith("h"):
            total_seconds += val * 3600
        elif unit.startswith("m"):
            total_seconds += val * 60

    sec_int = int(round(total_seconds))
    return sec_int, _format_seconds_human(sec_int)


def _resolve_worklog_started(issue_key: str, params: dict[str, Any]) -> str:
    """Genera el campo 'started' en formato exacto Jira Cloud (YYYY-MM-DDTHH:MM:SS.000-0300)."""
    mode = str(params.get("started_mode") or "now").strip().lower()
    ticket_ctx = (params.get("ticket_context") or {}).get(issue_key, {})

    if mode == "ticket_created":
        created_raw = ticket_ctx.get("created")
        if created_raw:
            try:
                # Jira ISO ej: '2026-11-15T14:22:01.000-0300' o '2026-11-15T17:22:01.000+0000'
                norm = str(created_raw).replace("Z", "+00:00")
                if re.search(r"[+-]\d{4}$", norm):
                    norm = norm[:-2] + ":" + norm[-2:]
                dt = datetime.fromisoformat(norm).astimezone(APP_TZ)
                return dt.strftime("%Y-%m-%dT%H:%M:%S.000%z")
            except Exception:
                pass

    if mode == "custom":
        custom_val = str(params.get("started_custom") or "").strip()
        if custom_val:
            try:
                if len(custom_val) == 10:  # YYYY-MM-DD
                    dt = datetime.strptime(custom_val, "%Y-%m-%d").replace(hour=9, minute=0, tzinfo=APP_TZ)
                else:
                    dt = datetime.fromisoformat(custom_val[:16]).replace(tzinfo=APP_TZ)
                return dt.strftime("%Y-%m-%dT%H:%M:%S.000%z")
            except Exception:
                pass

    return datetime.now(APP_TZ).strftime("%Y-%m-%dT%H:%M:%S.000%z")


def _text_to_adf(text: str) -> dict[str, Any]:
    """Convierte texto plano con saltos de línea a Atlassian Document Format (ADF)."""
    paragraphs = []
    for line in text.split("\n"):
        line_clean = line.strip("\r")
        if line_clean:
            paragraphs.append({
                "type": "paragraph",
                "content": [{"type": "text", "text": line_clean}],
            })
        else:
            paragraphs.append({"type": "paragraph", "content": []})
    if not paragraphs:
        paragraphs = [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]
    return {"type": "doc", "version": 1, "content": paragraphs}


def get_bulk_metadata(jira: JiraClient) -> dict[str, Any]:
    """Obtiene metadatos útiles para la interfaz de filtros: proyectos, estados, organizaciones, tipos de solicitud y clientes."""
    metadata: dict[str, Any] = {
        "projects": [],
        "statuses": [],
        "organizations": [],
        "issue_types": [],
        "clients": [],
        "org_field": ORG_FIELD,
        "client_field": CLIENT_FIELD,
    }

    # 1. Proyectos
    try:
        resp = jira.session.get(f"{jira.base_url}/rest/api/3/project", timeout=15)
        if resp.ok:
            metadata["projects"] = [
                {"key": p.get("key"), "name": p.get("name")}
                for p in resp.json()
            ]
    except Exception as e:
        logger.warning(f"Error al obtener proyectos de Jira: {e}")

    # 2. Estados
    try:
        resp = jira.session.get(f"{jira.base_url}/rest/api/3/status", timeout=15)
        if resp.ok:
            # Eliminar duplicados por nombre
            seen = set()
            clean_statuses = []
            for s in resp.json():
                name = s.get("name")
                if name and name not in seen:
                    seen.add(name)
                    clean_statuses.append({
                        "id": s.get("id"),
                        "name": name,
                        "category": s.get("statusCategory", {}).get("name", "Other")
                    })
            metadata["statuses"] = sorted(clean_statuses, key=lambda x: x["name"])
    except Exception as e:
        logger.warning(f"Error al obtener estados de Jira: {e}")

    # 3. Organizaciones (JSM)
    try:
        all_orgs = []
        start = 0
        limit = 50
        while True:
            org_res = jira.list_organizations(start=start, limit=limit)
            values = org_res.get("values", [])
            all_orgs.extend(values)
            if org_res.get("isLastPage", True) or len(values) < limit or start >= 500:
                break
            start += limit
        metadata["organizations"] = [
            {"id": str(o.get("id")), "name": o.get("name")}
            for o in all_orgs
        ]
    except Exception as e:
        logger.warning(f"Error al obtener organizaciones de Jira: {e}")

    # 4. Tipos de Solicitud / Incidencia (Issue Types)
    try:
        resp = jira.session.get(f"{jira.base_url}/rest/api/3/issuetype", timeout=15)
        if resp.ok:
            clean_types = []
            for t in resp.json():
                clean_types.append({
                    "id": str(t.get("id")),
                    "name": t.get("name"),
                    "description": t.get("description", ""),
                    "icon_url": t.get("iconUrl"),
                    "subtask": bool(t.get("subtask", False)),
                })
            # Priorizar "Asistencia Soporte TI" (ID 10146) al tope de la lista
            def sort_issue_type(item: dict[str, Any]) -> tuple[int, str]:
                if item["id"] == "10146" or item["name"].strip().lower() == "asistencia soporte ti":
                    return (0, item["name"])
                return (1, item["name"])

            metadata["issue_types"] = sorted(clean_types, key=sort_issue_type)
    except Exception as e:
        logger.warning(f"Error al obtener tipos de incidencia de Jira: {e}")

    # 5. Clientes únicos conocidos (customfield_10495 + Organizaciones)
    try:
        seen_clients = set()
        for o in metadata.get("organizations", []):
            oname = (o.get("name") or "").strip()
            if oname:
                seen_clients.add(oname)
        recent = jira.search_issues(
            jql=f"{CLIENT_FIELD} is not empty ORDER BY updated DESC",
            max_results=100,
            extra_fields=[CLIENT_FIELD],
        )
        for iss in recent.get("issues", []):
            c_val = iss.get("fields", {}).get(CLIENT_FIELD)
            if c_val and isinstance(c_val, str) and c_val.strip():
                seen_clients.add(c_val.strip())
        metadata["clients"] = sorted(seen_clients)
    except Exception as e:
        logger.warning(f"Error al obtener lista de clientes de Jira: {e}")

    return metadata


def build_jql_from_filters(
    project: str | None = None,
    status: str | None = None,
    organization: str | None = None,
    label: str | None = None,
    search_text: str | None = None,
    custom_jql: str | None = None,
    issue_type: str | None = None,
    client: str | None = None,
) -> str:
    """Construye un JQL a partir de filtros simples o devuelve el JQL personalizado."""
    if custom_jql and custom_jql.strip():
        return custom_jql.strip()

    clauses: list[str] = []
    if project and project.strip():
        clauses.append(f'project = "{project.strip()}"')
    if status and status.strip():
        st = status.strip()
        if st.upper() == "EMPTY" or st.lower() in ("sin estado", "status is empty"):
            clauses.append("status is EMPTY")
        else:
            clauses.append(f'status = "{st}"')
    if issue_type and issue_type.strip():
        it = issue_type.strip()
        if it.upper() == "EMPTY" or it.lower() in ("sin tipo", "issuetype is empty"):
            clauses.append("issuetype is EMPTY")
        elif it.isdigit():
            clauses.append(f"issuetype = {it}")
        else:
            clauses.append(f'issuetype = "{it}"')
    if client and client.strip():
        cl = client.strip()
        if cl.upper() == "EMPTY" or cl.lower() in ("sin cliente", "client is empty", f"{CLIENT_FIELD} is empty"):
            clauses.append(f"{CLIENT_FIELD} is EMPTY")
        elif cl.upper() == "NOT_EMPTY" or cl.lower() in ("con cliente", "client is not empty"):
            clauses.append(f"{CLIENT_FIELD} is not EMPTY")
        else:
            clauses.append(f'{CLIENT_FIELD} ~ "{cl}"')
    if organization and organization.strip():
        org = organization.strip()
        if org.upper() == "EMPTY" or org.lower() in ("sin organizacion", "sin organización", "organizations is empty"):
            clauses.append("Organizations is EMPTY")
        else:
            clauses.append(f'Organizations = "{org}"')
    if label and label.strip():
        clauses.append(f'labels = "{label.strip()}"')
    if search_text and search_text.strip():
        clauses.append(f'text ~ "{search_text.strip()}"')

    if not clauses:
        return "ORDER BY updated DESC"
    return " AND ".join(clauses) + " ORDER BY updated DESC"


def search_issues_for_bulk(
    jira: JiraClient,
    jql: str,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Busca tickets en Jira según el JQL y formatea los resultados para edición masiva."""
    fields = [
        "summary",
        "status",
        "project",
        "assignee",
        "reporter",
        "created",
        "updated",
        "labels",
        "issuetype",
        CLIENT_FIELD,
        ORG_FIELD,
    ]

    all_issues: list[dict[str, Any]] = []
    next_token = None
    batch_size = min(limit, 50)

    while len(all_issues) < limit:
        res = jira.search_issues(
            jql=jql,
            max_results=batch_size,
            next_page_token=next_token,
            extra_fields=[
                ORG_FIELD,
                CLIENT_FIELD,
                SERVICE_LEVEL_FIELD,
                CATEGORY_FIELD,
                "labels",
                "issuetype",
                "reporter",
                "timespent",
                "priority",
                "duedate",
                "resolutiondate",
            ],
        )
        batch = res.get("issues", [])
        for iss in batch:
            f = iss.get("fields", {})
            # Extraer organizaciones
            org_objs = f.get(ORG_FIELD) or []
            org_names = []
            if isinstance(org_objs, list):
                for o in org_objs:
                    if isinstance(o, dict):
                        org_names.append(o.get("name") or str(o.get("id")))
                    else:
                        org_names.append(str(o))

            # Extraer tipo de incidencia
            itype = f.get("issuetype") or {}
            issue_type_name = itype.get("name") or "Sin Tipo"
            issue_type_id = str(itype.get("id", ""))
            issue_type_icon = itype.get("iconUrl")

            # Extraer informador
            rep = f.get("reporter") or {}
            reporter_name = rep.get("displayName") or rep.get("name") or rep.get("emailAddress") or "Sin Informador"

            # Extraer cliente (customfield_10495)
            c_val = f.get(CLIENT_FIELD)
            client_name = str(c_val).strip() if (c_val and isinstance(c_val, str)) else ("" if not c_val else str(c_val))

            # Extraer estado y prioridad
            st = f.get("status")
            status_name = st.get("name") if (st and isinstance(st, dict)) else (st if st else "Sin Estado")
            prio = f.get("priority") or {}
            priority_name = prio.get("name") if isinstance(prio, dict) else (str(prio) if prio else "Normal")

            # Extraer nivel de servicio y categoría
            service_level = _extract_custom_label(f.get(SERVICE_LEVEL_FIELD), "Sin nivel")
            category_name = _extract_custom_label(f.get(CATEGORY_FIELD), "Sin categoría")

            # Extraer tiempo registrado actual (timespent en segundos)
            time_spent_sec = int(f.get("timespent") or 0)

            # Calcular atraso, antigüedad, inactividad y backlog
            timing = _compute_ticket_timing_metrics(f, status_name, priority_name)

            all_issues.append({
                "key": iss.get("key"),
                "summary": f.get("summary") or "Sin resumen",
                "status": status_name,
                "priority": priority_name,
                "project": f.get("project", {}).get("name") or f.get("project", {}).get("key") or "",
                "assignee": f.get("assignee", {}).get("displayName") if f.get("assignee") else "Sin Asignar",
                "reporter": reporter_name,
                "client": client_name,
                "service_level": service_level,
                "category": category_name,
                "created": f.get("created"),
                "updated": f.get("updated"),
                "labels": f.get("labels") or [],
                "organizations": org_names,
                "issue_type": issue_type_name,
                "issue_type_id": issue_type_id,
                "issue_type_icon": issue_type_icon,
                "time_spent_seconds": time_spent_sec,
                "time_spent_display": _format_seconds_human(time_spent_sec),
                **timing,
            })
            if len(all_issues) >= limit:
                break

        next_token = res.get("nextPageToken")
        if not next_token or res.get("isLast", False) or not batch:
            break

    return all_issues


def _interpolate_comment(
    raw_body: str,
    issue_key: str,
    params: dict[str, Any],
    jira: JiraClient | None = None,
) -> tuple[str, bool, str]:
    """Interpola variables en el comentario y retorna (cuerpo_interpolado, es_interno, nombre_informador)."""
    is_internal = bool(params.get("is_internal", False))
    ticket_context = (params.get("ticket_context") or {}).get(issue_key, {})

    reporter = ticket_context.get("reporter")
    if not reporter and jira and ("{informador}" in raw_body or "{reporter}" in raw_body):
        try:
            iss_data = jira.session.get(f"{jira.base_url}/rest/api/3/issue/{issue_key}?fields=reporter", timeout=10)
            if iss_data.ok:
                rep_f = iss_data.json().get("fields", {}).get("reporter") or {}
                reporter = rep_f.get("displayName") or rep_f.get("name")
        except Exception:
            pass
    if not reporter:
        reporter = "Estimado/a cliente"

    date_str = str(params.get("date") or datetime.now(APP_TZ).strftime("%d/%m/%Y")).strip()
    my_name = str(params.get("my_name") or "Soporte TI").strip()
    summary = str(ticket_context.get("summary") or "").strip()
    client_name = str(ticket_context.get("client") or "Sin cliente").strip()
    assignee = str(ticket_context.get("assignee") or "Sin Asignar").strip()
    status_name = str(ticket_context.get("status") or "Sin Estado").strip()
    priority_name = str(ticket_context.get("priority") or "Normal").strip()
    issue_type = str(ticket_context.get("issue_type") or "Sin Tipo").strip()
    project_name = str(ticket_context.get("project") or "").strip()
    service_level = str(ticket_context.get("service_level") or "Sin nivel").strip()
    category_name = str(ticket_context.get("category") or "Sin categoría").strip()
    orgs_raw = ticket_context.get("organizations") or []
    org_str = ", ".join(orgs_raw) if isinstance(orgs_raw, list) and orgs_raw else (str(orgs_raw).strip() if orgs_raw else "Sin organización")
    time_spent = str(ticket_context.get("time_spent_display") or _format_seconds_human(ticket_context.get("time_spent_seconds"))).strip()
    created_disp = str(ticket_context.get("created_display") or "Sin fecha").strip()
    updated_disp = str(ticket_context.get("updated_display") or "Sin fecha").strip()
    due_disp = str(ticket_context.get("due_date_display") or "Sin fecha límite").strip()
    days_open_disp = str(ticket_context.get("days_open_display") or "0 días").strip()
    days_inact_disp = str(ticket_context.get("days_inactive_display") or "0 días").strip()
    delay_disp = str(ticket_context.get("delay_display") or "En plazo").strip()
    backlog_disp = str(ticket_context.get("backlog_status") or "Backlog activo").strip()

    replacements = {
        "{informador}": reporter,
        "{reporter}": reporter,
        "{ticket}": issue_key,
        "{clave}": issue_key,
        "{key}": issue_key,
        "{cliente}": client_name,
        "{client}": client_name,
        "{organizacion}": org_str,
        "{org}": org_str,
        "{tecnico}": assignee,
        "{asignado}": assignee,
        "{assignee}": assignee,
        "{estado}": status_name,
        "{status}": status_name,
        "{prioridad}": priority_name,
        "{priority}": priority_name,
        "{tipo}": issue_type,
        "{issue_type}": issue_type,
        "{nivel_servicio}": service_level,
        "{sla_level}": service_level,
        "{categoria}": category_name,
        "{proyecto}": project_name,
        "{project}": project_name,
        "{horas_registradas}": time_spent,
        "{tiempo}": time_spent,
        "{fecha}": date_str,
        "{date}": date_str,
        "{fecha_creacion}": created_disp,
        "{creado}": created_disp,
        "{ultima_actualizacion}": updated_disp,
        "{actualizado}": updated_disp,
        "{fecha_vencimiento}": due_disp,
        "{vencimiento}": due_disp,
        "{duedate}": due_disp,
        "{atraso}": delay_disp,
        "{tiempo_atraso}": delay_disp,
        "{backlog}": backlog_disp,
        "{estado_backlog}": backlog_disp,
        "{dias_abierto}": days_open_disp,
        "{antiguedad}": days_open_disp,
        "{dias_sin_movimiento}": days_inact_disp,
        "{inactividad}": days_inact_disp,
        "{mi_nombre}": my_name,
        "{agent_name}": my_name,
        "{resumen}": summary,
        "{summary}": summary,
    }
    interpolated = raw_body
    for k, v in replacements.items():
        interpolated = interpolated.replace(k, v)
    return interpolated, is_internal, reporter


def apply_bulk_operation_single(
    jira: JiraClient,
    issue_key: str,
    operation: str,
    params: dict[str, Any],
    dry_run: bool = True,
) -> dict[str, Any]:
    """
    Ejecuta o simula la modificación de un ticket específico.
    Operaciones soportadas:
    - remove_org: { "org_id": int | str, "org_name": str }
    - add_org: { "org_id": int }
    - clear_orgs: {}
    - set_client: { "client_name": str }
    - clear_client: {}
    - add_label: { "label": str }
    - remove_label: { "label": str }
    - clear_labels: {}
    - set_assignee: { "account_id": str | None }
    - add_comment: { "body": str, "is_internal": bool, "my_name": str, "ticket_context": dict }
    - set_issue_type: { "issue_type_id": str, "issue_type_name": str }
    - transition_status: { "status_name": str, "transition_id": str | None }
    """
    if dry_run:
        # En modo simulación solo validamos la operación y retornamos éxito descriptivo
        msg = f"[Simulación] Operación '{operation}' lista para aplicarse en {issue_key}"
        if operation == "remove_org":
            msg = f"[Simulación] Se removerá la organización {params.get('org_name') or params.get('org_id')} de {issue_key}"
        elif operation == "add_org":
            msg = f"[Simulación] Se agregará la organización {params.get('org_id')} a {issue_key}"
        elif operation == "clear_orgs":
            msg = f"[Simulación] Se vaciará el campo Organización de {issue_key}"
        elif operation == "set_client":
            msg = f"[Simulación] Se cambiará el campo Cliente a '{params.get('client_name')}' en {issue_key}"
        elif operation == "clear_client":
            msg = f"[Simulación] Se vaciará el campo Cliente (customfield_10495) en {issue_key}"
        elif operation == "add_label":
            msg = f"[Simulación] Se añadirá la etiqueta '{params.get('label')}' a {issue_key}"
        elif operation == "remove_label":
            msg = f"[Simulación] Se quitará la etiqueta '{params.get('label')}' de {issue_key}"
        elif operation == "add_comment":
            raw_body = str(params.get("body", "")).strip()
            interpolated, is_internal, reporter = _interpolate_comment(raw_body, issue_key, params, jira)
            tipo_lbl = "INTERNA (Privada)" if is_internal else "A CLIENTE (Pública)"
            snippet = interpolated.replace("\n", " ")[:75]
            msg = f"[Simulación] Se agregará nota {tipo_lbl} en {issue_key} ({reporter}): \"{snippet}...\""
        elif operation == "set_issue_type":
            type_label = params.get("issue_type_name") or params.get("issue_type_id")
            msg = f"[Simulación] Se cambiará el Tipo de Solicitud a '{type_label}' en {issue_key}"
        elif operation == "transition_status":
            st_label = params.get("status_name") or params.get("transition_id")
            msg = f"[Simulación] Se transicionará el estado a '{st_label}' en {issue_key}"
        elif operation == "add_worklog":
            sec, dur_label = _parse_duration_to_seconds(params.get("time_spent"))
            if sec < 60:
                return {"key": issue_key, "success": False, "message": "Duración inválida (mínimo 1m, ej: '30m', '1h', '1h 30m').", "dry_run": True}
            ticket_ctx = (params.get("ticket_context") or {}).get(issue_key, {})
            if params.get("only_if_empty") and int(ticket_ctx.get("time_spent_seconds") or 0) > 0:
                existing_lbl = _format_seconds_human(ticket_ctx.get("time_spent_seconds"))
                return {"key": issue_key, "success": True, "message": f"[Simulación] Omitido {issue_key} porque ya tiene {existing_lbl} registrados.", "dry_run": True}
            started_iso = _resolve_worklog_started(issue_key, params)
            raw_cmt = str(params.get("comment") or "").strip()
            cmt_preview = ""
            if raw_cmt:
                interp, _, _ = _interpolate_comment(raw_cmt, issue_key, params, jira)
                cmt_preview = f" · Nota: \"{interp.replace(chr(10), ' ')[:55]}\""
            msg = f"[Simulación] Se registrará worklog de {dur_label} ({started_iso[:16].replace('T', ' ')}) en {issue_key}{cmt_preview}"
        elif operation == "set_original_estimate":
            sec, dur_label = _parse_duration_to_seconds(params.get("time_spent"))
            if sec < 60:
                return {"key": issue_key, "success": False, "message": "Estimación inválida (mínimo 1m, ej: '30m', '1h', '2h').", "dry_run": True}
            msg = f"[Simulación] Se asignará Estimación Original de {dur_label} en {issue_key}"
        elif operation == "approve_ticket":
            decision = str(params.get("decision") or "approve").strip().lower()
            action_lbl = "APROBARÁ" if decision == "approve" else "RECHAZARÁ"
            auto_add = bool(params.get("auto_add_approver", False))
            pending, err = _get_pending_jsm_approval(jira, issue_key)
            if err:
                return {"key": issue_key, "success": False, "message": f"[Simulación] {err}", "dry_run": True}
            ap_name = pending.get("name") or "Aprobación"
            can_answer = bool(pending.get("canAnswerApproval", False))
            approvers_names = [
                (a.get("approver") or {}).get("displayName") or (a.get("approver") or {}).get("emailAddress") or "Desconocido"
                for a in (pending.get("approvers") or [])
            ]
            if can_answer:
                msg = f"[Simulación] Se {action_lbl} '{ap_name}' (#{pending.get('id')}) en {issue_key} (tienes permiso directo)."
            elif auto_add:
                msg = f"[Simulación] Se agregará tu usuario a Approvers y luego se {action_lbl} '{ap_name}' (#{pending.get('id')}) en {issue_key} (aprobadores actuales: {', '.join(approvers_names) or 'Ninguno'})."
            else:
                return {
                    "key": issue_key,
                    "success": False,
                    "message": f"[Simulación] No eres aprobador en {issue_key} (actuales: {', '.join(approvers_names) or 'Ninguno'}). Activa 'Agregarme como aprobador automáticamente' si eres admin.",
                    "dry_run": True,
                }
        return {"key": issue_key, "success": True, "message": msg, "dry_run": True}

    # EJECUCIÓN REAL
    url = f"{jira.base_url}/rest/api/3/issue/{issue_key}"
    try:
        if operation == "remove_org":
            org_id = int(params.get("org_id"))
            # PUT update remove
            payload = {
                "update": {
                    ORG_FIELD: [
                        {"remove": org_id}
                    ]
                }
            }
            resp = jira.session.put(url, json=payload, timeout=25)
            if not resp.ok:
                # Intento alternativo con fields vacío si solo tenía esa organización
                payload_alt = {"fields": {ORG_FIELD: []}}
                resp = jira.session.put(url, json=payload_alt, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": "Organización eliminada con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "add_org":
            org_id = int(params.get("org_id"))
            payload = {
                "update": {
                    ORG_FIELD: [
                        {"add": org_id}
                    ]
                }
            }
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": "Organización añadida con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "clear_orgs":
            payload = {"fields": {ORG_FIELD: []}}
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": "Campo Organización vaciado correctamente."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "set_client":
            client_name = str(params.get("client_name", "")).strip()
            if not client_name:
                return {"key": issue_key, "success": False, "message": "Nombre de cliente vacío no permitido."}
            payload = {"fields": {CLIENT_FIELD: client_name}}
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": f"Cliente actualizado a '{client_name}' con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "clear_client":
            payload = {"fields": {CLIENT_FIELD: None}}
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": "Campo Cliente vaciado correctamente."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "add_label":
            label = str(params.get("label", "")).strip()
            if not label:
                return {"key": issue_key, "success": False, "message": "Etiqueta vacía no permitida."}
            payload = {
                "update": {
                    "labels": [
                        {"add": label}
                    ]
                }
            }
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": f"Etiqueta '{label}' añadida."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "remove_label":
            label = str(params.get("label", "")).strip()
            payload = {
                "update": {
                    "labels": [
                        {"remove": label}
                    ]
                }
            }
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": f"Etiqueta '{label}' eliminada."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "set_assignee":
            account_id = params.get("account_id")
            # account_id puede ser None para desasignar
            payload = {"fields": {"assignee": {"accountId": account_id} if account_id else None}}
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                msg = f"Asignado a {account_id}" if account_id else "Ticket desasignado"
                return {"key": issue_key, "success": True, "message": msg}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "add_comment":
            raw_body = str(params.get("body", "")).strip()
            if not raw_body:
                return {"key": issue_key, "success": False, "message": "Texto del comentario vacío."}

            interpolated_body, is_internal, _ = _interpolate_comment(raw_body, issue_key, params, jira)

            # Construir párrafos en ADF para preservar formato y saltos de línea correctamente
            paragraphs = []
            for line in interpolated_body.split("\n"):
                line_clean = line.strip("\r")
                if line_clean:
                    paragraphs.append({
                        "type": "paragraph",
                        "content": [{"type": "text", "text": line_clean}]
                    })
                else:
                    paragraphs.append({"type": "paragraph", "content": []})
            if not paragraphs:
                paragraphs = [{"type": "paragraph", "content": [{"type": "text", "text": interpolated_body}]}]

            payload = {
                "body": {
                    "type": "doc",
                    "version": 1,
                    "content": paragraphs,
                },
                "properties": [
                    {
                        "key": "sd.public.comment",
                        "value": {
                            "internal": is_internal
                        }
                    }
                ]
            }

            comment_url = f"{jira.base_url}/rest/api/3/issue/{issue_key}/comment"
            resp = jira.session.post(comment_url, json=payload, timeout=25)
            if resp.status_code in (200, 201):
                tipo_lbl = "interno (nota privada)" if is_internal else "a cliente (público)"
                return {"key": issue_key, "success": True, "message": f"Comentario ({tipo_lbl}) añadido con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "set_issue_type":
            issue_type_id = str(params.get("issue_type_id", "")).strip()
            if not issue_type_id:
                return {"key": issue_key, "success": False, "message": "ID de tipo de incidencia no especificado."}
            payload = {"fields": {"issuetype": {"id": issue_type_id}}}
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                type_label = params.get("issue_type_name") or issue_type_id
                return {"key": issue_key, "success": True, "message": f"Tipo de solicitud cambiado a '{type_label}' con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "transition_status":
            target_status = str(params.get("status_name", "")).strip()
            transition_id = str(params.get("transition_id", "")).strip()

            # Si no se pasó transition_id, buscar transiciones posibles para el ticket
            if not transition_id:
                t_url = f"{jira.base_url}/rest/api/3/issue/{issue_key}/transitions"
                t_resp = jira.session.get(t_url, timeout=15)
                if not t_resp.ok:
                    return {"key": issue_key, "success": False, "message": f"No se pudieron consultar transiciones de Jira: {t_resp.text}"}
                avail = t_resp.json().get("transitions", [])
                matched = None
                for trans in avail:
                    to_name = (trans.get("to", {}).get("name") or "").lower()
                    tr_name = (trans.get("name") or "").lower()
                    if target_status.lower() in (to_name, tr_name):
                        matched = trans
                        break
                if not matched:
                    avail_names = [f"'{t.get('name')}' (a {t.get('to', {}).get('name')})" for t in avail]
                    return {
                        "key": issue_key,
                        "success": False,
                        "message": f"No hay transición disponible hacia '{target_status}'. Opciones posibles: {', '.join(avail_names) if avail_names else 'Ninguna'}",
                    }
                transition_id = str(matched["id"])

            t_post_url = f"{jira.base_url}/rest/api/3/issue/{issue_key}/transitions"
            t_payload = {"transition": {"id": transition_id}}
            resp = jira.session.post(t_post_url, json=t_payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": f"Estado cambiado a '{target_status or transition_id}' con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "add_worklog":
            sec, dur_label = _parse_duration_to_seconds(params.get("time_spent"))
            if sec < 60:
                return {"key": issue_key, "success": False, "message": "Duración inválida (mínimo 1m, ej: '30m', '1h', '1h 30m')."}

            ticket_ctx = (params.get("ticket_context") or {}).get(issue_key, {})
            if params.get("only_if_empty") and int(ticket_ctx.get("time_spent_seconds") or 0) > 0:
                existing_lbl = _format_seconds_human(ticket_ctx.get("time_spent_seconds"))
                return {"key": issue_key, "success": True, "message": f"Omitido: el ticket ya tenía {existing_lbl} registrados."}

            started_iso = _resolve_worklog_started(issue_key, params)
            wl_payload: dict[str, Any] = {
                "timeSpentSeconds": sec,
                "started": started_iso,
            }

            raw_cmt = str(params.get("comment") or "").strip()
            if raw_cmt:
                interp_cmt, _, _ = _interpolate_comment(raw_cmt, issue_key, params, jira)
                wl_payload["comment"] = _text_to_adf(interp_cmt)

            wl_url = f"{jira.base_url}/rest/api/3/issue/{issue_key}/worklog"
            resp = jira.session.post(wl_url, json=wl_payload, timeout=25)
            if resp.status_code in (200, 201):
                return {"key": issue_key, "success": True, "message": f"Tiempo registrado ({dur_label}) el {started_iso[:16].replace('T', ' ')} con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "set_original_estimate":
            sec, dur_label = _parse_duration_to_seconds(params.get("time_spent"))
            if sec < 60:
                return {"key": issue_key, "success": False, "message": "Estimación inválida (mínimo 1m, ej: '30m', '1h', '2h')."}

            payload = {"fields": {"timetracking": {"originalEstimate": dur_label}}}
            resp = jira.session.put(url, json=payload, timeout=25)
            if resp.status_code in (200, 204):
                return {"key": issue_key, "success": True, "message": f"Estimación original asignada a '{dur_label}' con éxito."}
            return {"key": issue_key, "success": False, "message": f"Error Jira {resp.status_code}: {resp.text}"}

        elif operation == "approve_ticket":
            decision = str(params.get("decision") or "approve").strip().lower()
            if decision not in ("approve", "decline"):
                return {"key": issue_key, "success": False, "message": f"Decisión inválida: '{decision}'. Usa 'approve' o 'decline'."}

            auto_add = bool(params.get("auto_add_approver", False))
            pending, err = _get_pending_jsm_approval(jira, issue_key)
            if err:
                return {"key": issue_key, "success": False, "message": err}

            approval_id = str(pending.get("id"))
            ap_name = pending.get("name") or "Aprobación"
            can_answer = bool(pending.get("canAnswerApproval", False))

            # Si el usuario actual no figura en Approvers y activó auto_add_approver, agregarlo a customfield_10003
            added_self = False
            if not can_answer and auto_add:
                my_acc_id = _get_current_jira_account_id(jira)
                if not my_acc_id:
                    return {"key": issue_key, "success": False, "message": "No se pudo determinar tu accountId en Jira para agregarte como aprobador."}

                # Obtener lista actual de customfield_10003 para no sobrescribir los aprobadores existentes
                iss_resp = jira.session.get(f"{url}?fields={APPROVERS_FIELD}", timeout=15)
                current_approvers = []
                if iss_resp.ok:
                    raw_ap = (iss_resp.json().get("fields") or {}).get(APPROVERS_FIELD) or []
                    for u in raw_ap:
                        if isinstance(u, dict) and u.get("accountId"):
                            current_approvers.append({"accountId": u["accountId"]})

                if not any(u["accountId"] == my_acc_id for u in current_approvers):
                    current_approvers.append({"accountId": my_acc_id})
                    put_resp = jira.session.put(url, json={"fields": {APPROVERS_FIELD: current_approvers}}, timeout=20)
                    if put_resp.status_code not in (200, 204):
                        return {
                            "key": issue_key,
                            "success": False,
                            "message": f"No se pudo agregarte a Approvers ({put_resp.status_code}): {put_resp.text[:200]}",
                        }
                    added_self = True

                # Re-consultar la aprobación JSM para verificar canAnswerApproval
                pending2, err2 = _get_pending_jsm_approval(jira, issue_key)
                if err2:
                    return {"key": issue_key, "success": False, "message": err2}
                approval_id = str(pending2.get("id"))
                can_answer = bool(pending2.get("canAnswerApproval", False))

            if not can_answer:
                approvers_names = [
                    (a.get("approver") or {}).get("displayName") or (a.get("approver") or {}).get("emailAddress") or "Desconocido"
                    for a in (pending.get("approvers") or [])
                ]
                return {
                    "key": issue_key,
                    "success": False,
                    "message": f"No tienes permiso para responder '{ap_name}' en {issue_key} (aprobadores actuales: {', '.join(approvers_names) or 'Ninguno'}).",
                }

            # Responder la aprobación JSM
            ans_url = f"{jira.base_url}/rest/servicedeskapi/request/{issue_key}/approval/{approval_id}"
            ans_resp = jira.session.post(ans_url, json={"decision": decision}, timeout=25)
            if ans_resp.status_code not in (200, 201, 204):
                return {"key": issue_key, "success": False, "message": f"Error Jira JSM {ans_resp.status_code}: {ans_resp.text[:220]}"}

            # Comentario opcional tras aprobar/rechazar
            raw_cmt = str(params.get("comment") or "").strip()
            cmt_note = ""
            if raw_cmt:
                interp_cmt, is_internal, _ = _interpolate_comment(raw_cmt, issue_key, params, jira)
                cmt_payload = {
                    "body": _text_to_adf(interp_cmt),
                    "properties": [{"key": "sd.public.comment", "value": {"internal": is_internal}}],
                }
                c_resp = jira.session.post(f"{url}/comment", json=cmt_payload, timeout=20)
                if c_resp.status_code in (200, 201):
                    cmt_note = " + comentario registrado"

            verb = "Aprobado" if decision == "approve" else "Rechazado"
            extra = " (auto-agregado como aprobador)" if added_self else ""
            return {"key": issue_key, "success": True, "message": f"{verb} con éxito en '{ap_name}'{extra}{cmt_note}."}

        else:
            return {"key": issue_key, "success": False, "message": f"Operación no soportada: {operation}"}

    except Exception as e:
        logger.error(f"Excepción al modificar {issue_key}: {e}")
        return {"key": issue_key, "success": False, "message": f"Error de conexión o timeout: {str(e)}"}
