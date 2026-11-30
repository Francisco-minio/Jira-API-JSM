"""
Servicio para operaciones masivas en Jira (Bulk Operations).
Permite filtrar tickets con JQL o filtros estructurados y ejecutar cambios masivos
(Organizaciones, Etiquetas, Asignado, Comentarios, etc.) con soporte para simulación (Dry Run).
"""
from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

from app.core.config import get_settings
from app.services.jira import JiraClient

logger = logging.getLogger(__name__)
settings = get_settings()

ORG_FIELD = settings.jira_organization_field_id or "customfield_10002"
CLIENT_FIELD = "customfield_10495"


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
            extra_fields=[ORG_FIELD, CLIENT_FIELD, "labels", "issuetype", "reporter"],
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

            # Extraer estado
            st = f.get("status")
            status_name = st.get("name") if (st and isinstance(st, dict)) else (st if st else "Sin Estado")

            all_issues.append({
                "key": iss.get("key"),
                "summary": f.get("summary") or "Sin resumen",
                "status": status_name,
                "project": f.get("project", {}).get("name") or f.get("project", {}).get("key") or "",
                "assignee": f.get("assignee", {}).get("displayName") if f.get("assignee") else "Sin Asignar",
                "reporter": reporter_name,
                "client": client_name,
                "created": f.get("created"),
                "updated": f.get("updated"),
                "labels": f.get("labels") or [],
                "organizations": org_names,
                "issue_type": issue_type_name,
                "issue_type_id": issue_type_id,
                "issue_type_icon": issue_type_icon,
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

    date_str = str(params.get("date") or datetime.now().strftime("%d/%m/%Y")).strip()
    my_name = str(params.get("my_name") or "Soporte TI").strip()
    summary = str(ticket_context.get("summary") or "").strip()
    client_name = str(ticket_context.get("client") or "").strip()

    interpolated = (
        raw_body
        .replace("{informador}", reporter)
        .replace("{reporter}", reporter)
        .replace("{ticket}", issue_key)
        .replace("{clave}", issue_key)
        .replace("{key}", issue_key)
        .replace("{cliente}", client_name)
        .replace("{client}", client_name)
        .replace("{fecha}", date_str)
        .replace("{date}", date_str)
        .replace("{mi_nombre}", my_name)
        .replace("{agent_name}", my_name)
        .replace("{resumen}", summary)
        .replace("{summary}", summary)
    )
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

        else:
            return {"key": issue_key, "success": False, "message": f"Operación no soportada: {operation}"}

    except Exception as e:
        logger.error(f"Excepción al modificar {issue_key}: {e}")
        return {"key": issue_key, "success": False, "message": f"Error de conexión o timeout: {str(e)}"}
