from __future__ import annotations

from datetime import datetime
import html
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfgen import canvas
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


class NumberedCanvas(canvas.Canvas):
    """
    Canvas personalizado para calcular y mostrar el número total de páginas 
    ("Página X de Y") y agregar encabezados/pies de página ejecutivos.
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_page_decorations(num_pages)
            super().showPage()
        super().save()

    def draw_page_decorations(self, page_count: int):
        self.saveState()
        width, height = letter

        # Encabezado corporativo (a partir de página 2 o en todas)
        self.setFont("Helvetica-Bold", 8)
        self.setFillColor(colors.HexColor("#64748b"))
        self.drawString(36, height - 30, "REPORTE EJECUTIVO - CONSUMO DE HORAS")

        self.setFont("Helvetica", 8)
        now_str = datetime.now().strftime("%d/%m/%Y %H:%M")
        self.drawRightString(width - 36, height - 30, f"Generado el: {now_str}")

        self.setStrokeColor(colors.HexColor("#e2e8f0"))
        self.setLineWidth(0.5)
        self.line(36, height - 35, width - 36, height - 35)

        # Pie de página
        self.line(36, 40, width - 36, 40)
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748b"))
        self.drawString(36, 25, "Confidencial - Reporte Interno de Consumo de Horas Jira")
        page_str = f"Página {self._pageNumber} de {page_count}"
        self.drawRightString(width - 36, 25, page_str)

        self.restoreState()


def generate_hours_consumption_pdf(
    report_data: dict,
    client_filter_label: str = "Todos los clientes",
    agent_filter_label: str = "Todos los agentes",
    status_filter_label: str = "Todos los estados",
) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=48,
        bottomMargin=54,
    )

    styles = getSampleStyleSheet()

    # Normal Styles
    title_style = ParagraphStyle(
        "DocTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0f172a"),
    )
    subtitle_style = ParagraphStyle(
        "DocSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#0ea5e9"),
    )
    meta_label_style = ParagraphStyle(
        "MetaLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#334155"),
    )
    meta_val_style = ParagraphStyle(
        "MetaVal",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#0f172a"),
    )
    section_heading = ParagraphStyle(
        "SectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=16,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    cell_head = ParagraphStyle(
        "CellHead",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8.5,
        leading=11,
        textColor=colors.white,
    )
    cell_head_right = ParagraphStyle(
        "CellHeadRight",
        parent=cell_head,
        alignment=2,  # Right
    )
    cell_body = ParagraphStyle(
        "CellBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#1e293b"),
    )
    cell_body_bold = ParagraphStyle(
        "CellBodyBold",
        parent=cell_body,
        fontName="Helvetica-Bold",
    )
    cell_body_right = ParagraphStyle(
        "CellBodyRight",
        parent=cell_body,
        alignment=2,
    )
    cell_body_right_bold = ParagraphStyle(
        "CellBodyRightBold",
        parent=cell_body_right,
        fontName="Helvetica-Bold",
    )

    story = []

    # Title & Header Banner
    story.append(Paragraph("REPORTE EJECUTIVO DE CONSUMO DE HORAS", title_style))
    story.append(Paragraph("Resumen Estratégico e Indicadores de Gestión de Servicio", subtitle_style))
    story.append(Spacer(1, 14))

    # Metadata Panel Table
    start_d = report_data.get("start_date", "")
    end_d = report_data.get("end_date", "")
    meta_data = [
        [
            Paragraph("Período de Análisis:", meta_label_style),
            Paragraph(f"{start_d} al {end_d}", meta_val_style),
            Paragraph("Cliente:", meta_label_style),
            Paragraph(client_filter_label, meta_val_style),
        ],
        [
            Paragraph("Técnico / Agente:", meta_label_style),
            Paragraph(agent_filter_label, meta_val_style),
            Paragraph("Estados Filtrados:", meta_label_style),
            Paragraph(status_filter_label, meta_val_style),
        ],
        [
            Paragraph("Fecha de Emisión:", meta_label_style),
            Paragraph(datetime.now().strftime("%Y-%m-%d %H:%M"), meta_val_style),
            Paragraph("", meta_label_style),
            Paragraph("", meta_val_style),
        ],
    ]
    meta_table = Table(meta_data, colWidths=[110, 160, 100, 170])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#e2e8f0")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#f1f5f9")),
                ("PADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(meta_table)
    story.append(Spacer(1, 16))

    # KPI Summary Cards Table
    kpis = report_data.get("kpis", {})
    tot_hrs = kpis.get("total_hours", 0.0)
    tot_tkts = kpis.get("total_tickets", 0)
    avg_hrs = kpis.get("avg_hours_per_ticket", 0.0)
    top_c_name = kpis.get("top_client_name") or "N/A"
    top_c_hrs = kpis.get("top_client_hours", 0.0)

    kpi_card_style_num = ParagraphStyle(
        "KpiNum",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=18,
        textColor=colors.HexColor("#0ea5e9"),
        alignment=1,  # Center
    )
    kpi_card_style_lbl = ParagraphStyle(
        "KpiLbl",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor("#64748b"),
        alignment=1,
    )

    kpi_data = [
        [
            Paragraph(f"{tot_hrs:.1f} hrs", kpi_card_style_num),
            Paragraph(f"{tot_tkts}", kpi_card_style_num),
            Paragraph(f"{avg_hrs:.2f} hrs", kpi_card_style_num),
            Paragraph(f"{top_c_name[:18]}", kpi_card_style_num),
        ],
        [
            Paragraph("TOTAL CONSUMIDO", kpi_card_style_lbl),
            Paragraph("TICKETS TRABAJADOS", kpi_card_style_lbl),
            Paragraph("PROMEDIO / TICKET", kpi_card_style_lbl),
            Paragraph(f"MAYOR CONSUMO ({top_c_hrs:.1f}h)", kpi_card_style_lbl),
        ],
    ]
    kpi_table = Table(kpi_data, colWidths=[135, 135, 135, 135])
    kpi_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
                ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#1e293b")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#334155")),
                ("PADDING", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(kpi_table)
    story.append(Spacer(1, 20))

    # Section 1: Resumen por Cliente
    clients = report_data.get("clients", [])
    if clients:
        story.append(Paragraph("1. Consumo de Horas por Cliente", section_heading))
        client_table_data = [
            [
                Paragraph("Cliente", cell_head),
                Paragraph("Tickets", cell_head_right),
                Paragraph("Horas Registradas", cell_head_right),
                Paragraph("% del Total", cell_head_right),
            ]
        ]
        for c_row in clients[:15]:  # Top 15 clientes
            client_table_data.append(
                [
                    Paragraph(c_row["client_name"], cell_body_bold),
                    Paragraph(str(c_row["ticket_count"]), cell_body_right),
                    Paragraph(f"{c_row['hours_logged']:.2f} hrs", cell_body_right_bold),
                    Paragraph(f"{c_row['percentage']:.1f}%", cell_body_right),
                ]
            )

        client_table = Table(client_table_data, colWidths=[240, 80, 110, 110])
        client_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(client_table)
        story.append(Spacer(1, 18))

    # Section 2: Resumen por Agente / Técnico
    agents = report_data.get("agents", [])
    if agents:
        story.append(Paragraph("2. Consumo de Horas por Agente / Técnico", section_heading))
        agent_table_data = [
            [
                Paragraph("Agente / Técnico", cell_head),
                Paragraph("Tickets Atendidos", cell_head_right),
                Paragraph("Horas Registradas", cell_head_right),
                Paragraph("% del Total", cell_head_right),
            ]
        ]
        for a_row in agents:
            agent_table_data.append(
                [
                    Paragraph(a_row["agent_name"], cell_body_bold),
                    Paragraph(str(a_row["ticket_count"]), cell_body_right),
                    Paragraph(f"{a_row['hours_logged']:.2f} hrs", cell_body_right_bold),
                    Paragraph(f"{a_row['percentage']:.1f}%", cell_body_right),
                ]
            )

        agent_table = Table(agent_table_data, colWidths=[240, 80, 110, 110])
        agent_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(agent_table)
        story.append(Spacer(1, 18))

    # Section 3: Resumen por Nivel de Servicio
    service_levels = report_data.get("service_levels", [])
    if service_levels:
        story.append(Paragraph("3. Consumo por Nivel de Servicio", section_heading))
        sl_table_data = [
            [
                Paragraph("Nivel de Servicio", cell_head),
                Paragraph("Tickets", cell_head_right),
                Paragraph("Horas Registradas", cell_head_right),
                Paragraph("% del Total", cell_head_right),
            ]
        ]
        for sl_row in service_levels:
            sl_table_data.append(
                [
                    Paragraph(sl_row["service_level"], cell_body_bold),
                    Paragraph(str(sl_row["ticket_count"]), cell_body_right),
                    Paragraph(f"{sl_row['hours_logged']:.2f} hrs", cell_body_right_bold),
                    Paragraph(f"{sl_row['percentage']:.1f}%", cell_body_right),
                ]
            )

        sl_table = Table(sl_table_data, colWidths=[240, 80, 110, 110])
        sl_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(sl_table)
        story.append(Spacer(1, 18))

    # Section 4: Resumen por Estado de Ticket
    statuses = report_data.get("statuses", [])
    if statuses:
        story.append(Paragraph("4. Consumo por Estado de Ticket", section_heading))
        st_table_data = [
            [
                Paragraph("Estado de Ticket", cell_head),
                Paragraph("Tickets", cell_head_right),
                Paragraph("Horas Registradas", cell_head_right),
                Paragraph("% del Total", cell_head_right),
            ]
        ]
        for st_row in statuses:
            st_table_data.append(
                [
                    Paragraph(st_row["status_name"], cell_body_bold),
                    Paragraph(str(st_row["ticket_count"]), cell_body_right),
                    Paragraph(f"{st_row['hours_logged']:.2f} hrs", cell_body_right_bold),
                    Paragraph(f"{st_row['percentage']:.1f}%", cell_body_right),
                ]
            )

        st_table = Table(st_table_data, colWidths=[240, 80, 110, 110])
        st_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(st_table)
        story.append(Spacer(1, 18))

    # Section 5: Detalle de Tickets Atendidos
    tickets = report_data.get("tickets", [])
    if tickets:
        story.append(Paragraph("5. Detalle de Tickets y Atenciones con Registros de Horas", section_heading))
        tkt_table_data = [
            [
                Paragraph("Clave Jira", cell_head),
                Paragraph("Tipo Solicitud", cell_head),
                Paragraph("Solicitante", cell_head),
                Paragraph("Resumen / Comentario de Atención", cell_head),
                Paragraph("Cliente / Técnico", cell_head),
                Paragraph("Horas", cell_head_right),
            ]
        ]
        for t_row in tickets[:60]:  # Top 60 tickets por consumo
            summary_text = t_row.get("summary", "") or ""
            if len(summary_text) > 70:
                summary_text = summary_text[:67] + "..."
            
            comment_text = t_row.get("comment", "") or ""
            if len(comment_text) > 130:
                comment_text = comment_text[:127] + "..."

            if comment_text:
                desc_html = f"<b>{html.escape(summary_text)}</b><br/><font color='#64748b' size='7'>{html.escape(comment_text)}</font>"
            else:
                desc_html = f"<b>{html.escape(summary_text)}</b>"

            client_agent_html = f"{html.escape(t_row.get('client_name', ''))}<br/><font color='#64748b' size='7'>Téc: {html.escape(t_row.get('agent_name', ''))}</font>"
            
            tkt_table_data.append(
                [
                    Paragraph(t_row["jira_key"], cell_body_bold),
                    Paragraph(html.escape(t_row.get("issue_type", "Ticket")), cell_body),
                    Paragraph(html.escape(t_row.get("reporter_name", "Sin informador")), cell_body),
                    Paragraph(desc_html, cell_body),
                    Paragraph(client_agent_html, cell_body),
                    Paragraph(f"{t_row['hours_logged']:.2f} h", cell_body_right_bold),
                ]
            )

        tkt_table = Table(tkt_table_data, colWidths=[52, 68, 75, 205, 90, 50])
        tkt_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(tkt_table)

    doc.build(story, canvasmaker=NumberedCanvas)
    buffer.seek(0)
    return buffer.getvalue()


def generate_visits_report_pdf(
    report_data: dict,
    client_filter_label: str = "Todos los clientes",
    agent_filter_label: str = "Todos los agentes",
    visit_type_filter_label: str = "Todas las visitas",
) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=48,
        bottomMargin=54,
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "DocTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0f172a"),
    )
    subtitle_style = ParagraphStyle(
        "DocSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#0ea5e9"),
    )
    meta_label_style = ParagraphStyle(
        "MetaLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#334155"),
    )
    meta_val_style = ParagraphStyle(
        "MetaVal",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#0f172a"),
    )
    section_heading = ParagraphStyle(
        "SectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=16,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    cell_head = ParagraphStyle(
        "CellHead",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8.5,
        leading=11,
        textColor=colors.white,
    )
    cell_head_right = ParagraphStyle(
        "CellHeadRight",
        parent=cell_head,
        alignment=2,
    )
    cell_body = ParagraphStyle(
        "CellBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#1e293b"),
    )
    cell_body_bold = ParagraphStyle(
        "CellBodyBold",
        parent=cell_body,
        fontName="Helvetica-Bold",
    )
    cell_body_right = ParagraphStyle(
        "CellBodyRight",
        parent=cell_body,
        alignment=2,
    )
    cell_body_right_bold = ParagraphStyle(
        "CellBodyRightBold",
        parent=cell_body_right,
        fontName="Helvetica-Bold",
    )

    story = []

    # Title & Subtitle
    story.append(Paragraph("REPORTE EJECUTIVO DE VISITAS REALIZADAS", title_style))
    story.append(Paragraph("Resumen de Visitas Programadas y No Programadas", subtitle_style))
    story.append(Spacer(1, 14))

    # Metadata Panel
    start_d = report_data.get("start_date", "")
    end_d = report_data.get("end_date", "")
    meta_data = [
        [
            Paragraph("Período de Análisis:", meta_label_style),
            Paragraph(f"{start_d} al {end_d}", meta_val_style),
            Paragraph("Cliente:", meta_label_style),
            Paragraph(client_filter_label, meta_val_style),
        ],
        [
            Paragraph("Técnico / Agente:", meta_label_style),
            Paragraph(agent_filter_label, meta_val_style),
            Paragraph("Tipo de Visita:", meta_label_style),
            Paragraph(visit_type_filter_label, meta_val_style),
        ],
        [
            Paragraph("Fecha de Emisión:", meta_label_style),
            Paragraph(datetime.now().strftime("%Y-%m-%d %H:%M"), meta_val_style),
            Paragraph("", meta_label_style),
            Paragraph("", meta_val_style),
        ],
    ]
    meta_table = Table(meta_data, colWidths=[110, 160, 100, 170])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#e2e8f0")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#f1f5f9")),
                ("PADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(meta_table)
    story.append(Spacer(1, 16))

    # KPI Summary Cards
    kpis = report_data.get("kpis", {})
    tot_visits = kpis.get("total_visits", 0)
    sch_visits = kpis.get("scheduled_visits", 0)
    unsch_visits = kpis.get("unscheduled_visits", 0)
    tot_hrs = kpis.get("total_hours", 0.0)

    kpi_card_style_num = ParagraphStyle(
        "KpiNum",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=18,
        textColor=colors.HexColor("#0ea5e9"),
        alignment=1,
    )
    kpi_card_style_lbl = ParagraphStyle(
        "KpiLbl",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor("#64748b"),
        alignment=1,
    )

    kpi_table_data = [
        [
            Paragraph(str(tot_visits), kpi_card_style_num),
            Paragraph(str(sch_visits), kpi_card_style_num),
            Paragraph(str(unsch_visits), kpi_card_style_num),
            Paragraph(f"{tot_hrs:.1f} hrs", kpi_card_style_num),
        ],
        [
            Paragraph("TOTAL VISITAS", kpi_card_style_lbl),
            Paragraph("VISITAS PROGRAMADAS", kpi_card_style_lbl),
            Paragraph("VISITAS NO PROGRAMADAS", kpi_card_style_lbl),
            Paragraph("HORAS REGISTRADAS", kpi_card_style_lbl),
        ],
    ]
    kpi_table = Table(kpi_table_data, colWidths=[135, 135, 135, 135])
    kpi_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f1f5f9")),
                ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
                ("PADDING", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    story.append(kpi_table)
    story.append(Spacer(1, 20))

    # Section 1: Resumen por Tipo de Visita
    types = report_data.get("types", [])
    if types:
        story.append(Paragraph("1. Resumen por Tipo de Visita", section_heading))
        t_table_data = [
            [
                Paragraph("Tipo de Visita", cell_head),
                Paragraph("Cantidad", cell_head_right),
                Paragraph("Horas Registradas", cell_head_right),
                Paragraph("% del Total Horas", cell_head_right),
            ]
        ]
        for t_row in types:
            t_table_data.append(
                [
                    Paragraph(t_row["visit_type"], cell_body_bold),
                    Paragraph(str(t_row["visit_count"]), cell_body_right),
                    Paragraph(f"{t_row['hours_logged']:.2f} hrs", cell_body_right_bold),
                    Paragraph(f"{t_row['percentage']:.1f}%", cell_body_right),
                ]
            )
        t_table = Table(t_table_data, colWidths=[240, 80, 110, 110])
        t_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(t_table)
        story.append(Spacer(1, 18))

    # Section 2: Resumen por Cliente
    clients = report_data.get("clients", [])
    if clients:
        story.append(Paragraph("2. Resumen de Visitas por Cliente", section_heading))
        c_table_data = [
            [
                Paragraph("Cliente / Empresa", cell_head),
                Paragraph("Programadas", cell_head_right),
                Paragraph("No Programadas", cell_head_right),
                Paragraph("Total Visitas", cell_head_right),
                Paragraph("Horas Registradas", cell_head_right),
            ]
        ]
        for c_row in clients[:25]:
            c_table_data.append(
                [
                    Paragraph(c_row["client_name"], cell_body_bold),
                    Paragraph(str(c_row["scheduled_count"]), cell_body_right),
                    Paragraph(str(c_row["unscheduled_count"]), cell_body_right),
                    Paragraph(str(c_row["total_visits"]), cell_body_right_bold),
                    Paragraph(f"{c_row['hours_logged']:.2f} hrs", cell_body_right_bold),
                ]
            )

        c_table = Table(c_table_data, colWidths=[200, 80, 80, 80, 100])
        c_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(c_table)
        story.append(Spacer(1, 18))

    # Section 3: Detalle de Visitas Realizadas
    tickets = report_data.get("tickets", [])
    if tickets:
        story.append(Paragraph("3. Detalle de Visitas Realizadas", section_heading))
        tkt_table_data = [
            [
                Paragraph("Clave", cell_head),
                Paragraph("Fecha", cell_head),
                Paragraph("Resumen / Ticket", cell_head),
                Paragraph("Cliente", cell_head),
                Paragraph("Tipo", cell_head),
                Paragraph("Horas", cell_head_right),
            ]
        ]
        for t_row in tickets[:50]:
            summary_trunc = t_row["summary"]
            if len(summary_trunc) > 35:
                summary_trunc = summary_trunc[:33] + "..."
            tkt_table_data.append(
                [
                    Paragraph(t_row["jira_key"], cell_body_bold),
                    Paragraph(t_row["visit_date"], cell_body),
                    Paragraph(summary_trunc, cell_body),
                    Paragraph(t_row["client_name"], cell_body),
                    Paragraph(t_row["visit_type"], cell_body),
                    Paragraph(f"{t_row['hours_logged']:.2f} h", cell_body_right_bold),
                ]
            )

        tkt_table = Table(tkt_table_data, colWidths=[60, 65, 175, 110, 80, 50])
        tkt_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ]
            )
        )
        story.append(tkt_table)

    doc.build(story, canvasmaker=NumberedCanvas)
    buffer.seek(0)
    return buffer.getvalue()


class AnnualNumberedCanvas(NumberedCanvas):
    """Canvas ejecutivo dedicado para el Informe Anual del Helpdesk."""

    def draw_page_decorations(self, page_count: int):
        self.saveState()
        width, height = letter

        self.setFont("Helvetica-Bold", 8)
        self.setFillColor(colors.HexColor("#64748b"))
        self.drawString(36, height - 30, "INFORME EJECUTIVO ANUAL - HELPDESK JIRA")

        self.setFont("Helvetica", 8)
        now_str = datetime.now().strftime("%d/%m/%Y %H:%M")
        self.drawRightString(width - 36, height - 30, f"Generado el: {now_str}")

        self.setStrokeColor(colors.HexColor("#e2e8f0"))
        self.setLineWidth(0.5)
        self.line(36, height - 35, width - 36, height - 35)

        self.line(36, 40, width - 36, 40)
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748b"))
        self.drawString(36, 25, "Confidencial - Informe Ejecutivo Anual Helpdesk Jira")
        page_str = f"Página {self._pageNumber} de {page_count}"
        self.drawRightString(width - 36, 25, page_str)

        self.restoreState()


def generate_annual_executive_pdf(report_data: dict) -> bytes:
    """Genera el PDF ejecutivo anual completo del Helpdesk (SLA calibrado en horas hábiles)."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=48,
        bottomMargin=52,
    )

    styles = getSampleStyleSheet()
    esc = lambda v: html.escape(str(v if v is not None else ""))

    title_style = ParagraphStyle(
        "AnnualTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=19,
        leading=23,
        textColor=colors.HexColor("#0f172a"),
    )
    subtitle_style = ParagraphStyle(
        "AnnualSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#0284c7"),
    )
    meta_style = ParagraphStyle(
        "AnnualMeta",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#334155"),
    )
    section_heading = ParagraphStyle(
        "AnnualSection",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=11.5,
        leading=15,
        textColor=colors.HexColor("#0f172a"),
        spaceBefore=12,
        spaceAfter=6,
    )
    note_style = ParagraphStyle(
        "AnnualNote",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#475569"),
    )
    kpi_lbl = ParagraphStyle(
        "AnnualKpiLbl",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.2,
        leading=9,
        textColor=colors.HexColor("#64748b"),
    )
    kpi_val = ParagraphStyle(
        "AnnualKpiVal",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=13,
        leading=16,
        textColor=colors.HexColor("#0f172a"),
    )
    kpi_sub = ParagraphStyle(
        "AnnualKpiSub",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7,
        leading=9,
        textColor=colors.HexColor("#475569"),
    )
    th_l = ParagraphStyle(
        "AnnualThL",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=10,
        textColor=colors.white,
    )
    th_r = ParagraphStyle("AnnualThR", parent=th_l, alignment=2)
    td_l = ParagraphStyle(
        "AnnualTdL",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7.5,
        leading=10,
        textColor=colors.HexColor("#0f172a"),
    )
    td_lb = ParagraphStyle("AnnualTdLB", parent=td_l, fontName="Helvetica-Bold")
    td_r = ParagraphStyle("AnnualTdR", parent=td_l, alignment=2)
    td_rb = ParagraphStyle("AnnualTdRB", parent=td_lb, alignment=2)

    year = report_data.get("year", datetime.now().year)
    period = report_data.get("period") or {}
    kpis = report_data.get("kpis") or {}
    health = report_data.get("health") or {}
    backlog = report_data.get("backlog") or {}
    audit = report_data.get("audit") or {}
    eff_bh = kpis.get("effective_bh") or {}
    ttfa = kpis.get("ttfa_h") or {}

    story = []

    # Encabezado principal
    story.append(Paragraph(f"INFORME EJECUTIVO ANUAL {esc(year)}", title_style))
    story.append(Paragraph("OPERACIÓN HELPDESK JIRA (MABC) · SLA CALIBRADO EN HORAS HÁBILES CHILE", subtitle_style))
    story.append(Spacer(1, 6))

    meta_text = (
        f"<b>Periodo analizado:</b> {esc(period.get('start'))} al {esc(period.get('end'))} "
        f"({esc(period.get('business_days'))} días hábiles) &nbsp;|&nbsp; "
        f"<b>Última sincronización Jira:</b> {esc(period.get('last_sync') or 'Al día')}<br/>"
        f"<b>Metodología SLA:</b> Horario laboral L-V 08:30-18:30 (sin feriados de Chile), "
        f"pausado en 'En Espera de Información' y detenido al pasar a 'Aprobación'."
    )
    meta_box = Table([[Paragraph(meta_text, meta_style)]], colWidths=[540])
    meta_box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f0f9ff")),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#bae6fd")),
                ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor("#0284c7")),
                ("PADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.append(meta_box)
    story.append(Spacer(1, 10))

    # 1. Scorecard Ejecutivo (8 KPIs)
    story.append(Paragraph("1. Scorecard Ejecutivo Anual", section_heading))

    def _kpi_cell(label: str, value: str, sub: str):
        return [
            Paragraph(esc(label), kpi_lbl),
            Paragraph(esc(value), kpi_val),
            Paragraph(esc(sub), kpi_sub),
        ]

    kpi_grid = [
        [
            _kpi_cell(
                "TICKETS VÁLIDOS",
                f"{kpis.get('created_valid', 0):,}",
                f"{kpis.get('created_total', 0):,} totales · {kpis.get('cancel_rate_pct', 0)}% canc.",
            ),
            _kpi_cell(
                "TICKETS RESUELTOS",
                f"{kpis.get('resolved', 0):,}",
                f"Ratio cierre {kpis.get('resolution_ratio_pct', 0)}%",
            ),
            _kpi_cell(
                "HORAS REGISTRADAS",
                f"{kpis.get('hours_logged', 0):,.1f} h",
                f"{kpis.get('worklogs_count', 0):,} worklogs · {kpis.get('avg_hours_per_ticket', 0)} h/tkt",
            ),
            _kpi_cell(
                "SLA CALIBRADO",
                f"{kpis.get('sla_calibrated_pct', 0)} %",
                f"{kpis.get('sla_ok_count', 0):,} / {kpis.get('sla_eval_count', 0):,} en plazo",
            ),
        ],
        [
            _kpi_cell(
                "ENTREGA EFECTIVA (MEDIANA)",
                f"{eff_bh.get('median', 0)} h háb.",
                f"P75: {eff_bh.get('p75', 0)}h · P90: {eff_bh.get('p90', 0)}h",
            ),
            _kpi_cell(
                "1RA ATENCIÓN (TTFA)",
                f"{ttfa.get('median', 0)} h",
                f"Prom: {ttfa.get('avg', 0)}h · DueDate: {kpis.get('due_date_pct', 0)}%",
            ),
            _kpi_cell(
                "CALIDAD (FCR / REAP.)",
                f"{kpis.get('fcr_pct', 0)} % FCR",
                f"Tasa reapertura: {kpis.get('reopen_pct', 0)}%",
            ),
            _kpi_cell(
                "SALUD DEL SERVICIO",
                f"{health.get('global_score', 0)} / 100",
                f"Estado: {health.get('status', '--')} · {kpis.get('unique_clients', 0)} clientes",
            ),
        ],
    ]
    kpi_table = Table(kpi_grid, colWidths=[135, 135, 135, 135])
    kpi_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 7),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(kpi_table)
    story.append(Spacer(1, 6))

    # 2. Salud del Servicio (4 Dimensiones)
    story.append(Paragraph("2. Salud del Servicio (4 Dimensiones Ponderadas)", section_heading))
    raw_dims = health.get("dimensions") or []
    dim_list = list(raw_dims.values()) if isinstance(raw_dims, dict) else list(raw_dims)
    dim_rows = [
        [
            Paragraph("Dimensión", th_l),
            Paragraph("Peso", th_r),
            Paragraph("Puntaje", th_r),
            Paragraph("Diagnóstico Operacional", th_l),
        ]
    ]
    for d in dim_list:
        if not isinstance(d, dict):
            continue
        dim_rows.append(
            [
                Paragraph(esc(d.get("name") or d.get("label") or d.get("id", "")), td_lb),
                Paragraph(f"{d.get('weight', d.get('weight_pct', 0))}%", td_r),
                Paragraph(f"{d.get('score', 0)} / 100", td_rb),
                Paragraph(esc(d.get("explanation", "")), td_l),
            ]
        )

    dim_table = Table(dim_rows, colWidths=[125, 45, 60, 310])
    dim_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )
    story.append(dim_table)
    story.append(Spacer(1, 6))

    # 3. Evolución Mensual
    story.append(Paragraph(f"3. Evolución Mensual {esc(year)}", section_heading))
    m_rows = [
        [
            Paragraph("Mes", th_l),
            Paragraph("Creados", th_r),
            Paragraph("Válidos", th_r),
            Paragraph("Canc.", th_r),
            Paragraph("Resueltos", th_r),
            Paragraph("Delta", th_r),
            Paragraph("Horas", th_r),
            Paragraph("Worklogs", th_r),
            Paragraph("SLA Calib.", th_r),
        ]
    ]
    for m in report_data.get("monthly") or []:
        delta = m.get("net_delta", 0)
        delta_str = f"+{delta}" if delta > 0 else str(delta)
        m_rows.append(
            [
                Paragraph(esc(m.get("label")), td_lb),
                Paragraph(str(m.get("created", 0)), td_r),
                Paragraph(str(m.get("valid", 0)), td_r),
                Paragraph(str(m.get("cancelled", 0)), td_r),
                Paragraph(str(m.get("resolved", 0)), td_r),
                Paragraph(delta_str, td_r),
                Paragraph(f"{m.get('hours', 0):.1f} h", td_rb),
                Paragraph(str(m.get("worklogs", 0)), td_r),
                Paragraph(f"{m.get('sla_pct', 0):.1f}%", td_rb),
            ]
        )
    m_table = Table(m_rows, colWidths=[72, 54, 54, 46, 62, 50, 72, 62, 68], repeatRows=1)
    m_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )
    story.append(m_table)
    story.append(Spacer(1, 8))

    # 4. Backlog Abierto y Auditoría de Higiene
    story.append(Paragraph("4. Backlog Abierto Activo y Auditoría de Calidad de Datos", section_heading))
    b_summary = (
        f"<b>Total abiertos activos:</b> {backlog.get('total_open', 0)} "
        f"(en cancha del equipo: <b>{backlog.get('in_our_court', 0)}</b> · "
        f"pausados/en aprobación: <b>{backlog.get('paused', 0)}</b>) &nbsp;|&nbsp; "
        f"<b>Antiguos &gt;90d:</b> {backlog.get('aging_90', 0)} &nbsp;|&nbsp; "
        f"<b>Estancados &gt;=7d:</b> {backlog.get('stalled_7', 0)} (&gt;=30d: {backlog.get('stalled_30', 0)}) &nbsp;|&nbsp; "
        f"<b>Abiertos con 0h:</b> {backlog.get('open_0h', 0)}"
    )
    story.append(Paragraph(b_summary, note_style))
    story.append(Spacer(1, 5))

    status_rows = [
        [Paragraph("Estado del Backlog", th_l), Paragraph("Tickets", th_r), Paragraph("% Backlog", th_r)]
    ]
    total_open = backlog.get("total_open", 0) or 1
    for st_name, cnt in (backlog.get("by_status") or [])[:10]:
        status_rows.append(
            [
                Paragraph(esc(st_name), td_l),
                Paragraph(str(cnt), td_rb),
                Paragraph(f"{(cnt / total_open) * 100:.1f}%", td_r),
            ]
        )
    st_table = Table(status_rows, colWidths=[155, 50, 55])
    st_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )

    audit_rows = [
        [Paragraph("Indicador de Higiene", th_l), Paragraph("Hallazgo", th_r)],
        [Paragraph("Cerrados con 0h registradas", td_l), Paragraph(f"{audit.get('orphan_0h', 0)} ({audit.get('orphan_0h_pct', 0)}%)", td_rb)],
        [Paragraph("Sin campo 'Cliente' válido", td_l), Paragraph(f"{audit.get('missing_client', 0)} ({audit.get('missing_client_pct', 0)}%)", td_rb)],
        [Paragraph("Horas en 'Sin cliente'", td_l), Paragraph(f"{audit.get('missing_client_hours', 0)} h", td_rb)],
        [Paragraph("Sin Nivel de Servicio", td_l), Paragraph(f"{audit.get('missing_sl', 0)} ({audit.get('missing_sl_pct', 0)}%)", td_r)],
        [Paragraph("Sin Categoría de Ticket", td_l), Paragraph(f"{audit.get('missing_cat', 0)} ({audit.get('missing_cat_pct', 0)}%)", td_r)],
        [Paragraph("Sin Organización Jira", td_l), Paragraph(f"{audit.get('missing_org_pct', 0)}%", td_r)],
    ]
    au_table = Table(audit_rows, colWidths=[165, 100])
    au_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )

    side_by_side = Table([[st_table, Spacer(15, 1), au_table]], colWidths=[260, 15, 265])
    side_by_side.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("PADDING", (0, 0), (-1, -1), 0)]))
    story.append(side_by_side)
    story.append(Spacer(1, 8))

    # 5. Top 15 Clientes
    story.append(Paragraph("5. Top 15 Clientes por Horas Consumidas", section_heading))
    story.append(
        Paragraph(
            f"Concentración Pareto: <b>{kpis.get('pareto_50', 0)} clientes</b> concentran el 50% de las horas "
            f"y <b>{kpis.get('pareto_80', 0)} clientes</b> concentran el 80% del esfuerzo anual.",
            note_style,
        )
    )
    story.append(Spacer(1, 4))

    cl_rows = [
        [
            Paragraph("#", th_r),
            Paragraph("Cliente", th_l),
            Paragraph("Horas", th_r),
            Paragraph("% Total", th_r),
            Paragraph("Tkts Vál.", th_r),
            Paragraph("Resueltos", th_r),
            Paragraph("Abiertos", th_r),
            Paragraph("Prom. h/Tkt", th_r),
        ]
    ]
    for idx, c in enumerate(report_data.get("top_clients") or [], 1):
        cl_rows.append(
            [
                Paragraph(str(idx), td_r),
                Paragraph(esc(c.get("client", ""))[:36], td_lb),
                Paragraph(f"{c.get('hours', 0):.1f} h", td_rb),
                Paragraph(f"{c.get('share_pct', 0):.1f}%", td_r),
                Paragraph(str(c.get("tickets_valid", 0)), td_r),
                Paragraph(str(c.get("resolved", 0)), td_r),
                Paragraph(str(c.get("open_backlog", 0)), td_r),
                Paragraph(f"{c.get('avg_h_ticket', 0):.2f} h", td_r),
            ]
        )
    cl_table = Table(cl_rows, colWidths=[24, 176, 62, 52, 54, 58, 52, 62], repeatRows=1)
    cl_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )
    story.append(cl_table)
    story.append(Spacer(1, 8))

    # 6. Desempeño por Agente
    story.append(Paragraph("6. Desempeño y Productividad por Agente", section_heading))
    ag_rows = [
        [
            Paragraph("Agente", th_l),
            Paragraph("Horas", th_r),
            Paragraph("% Part.", th_r),
            Paragraph("Tickets", th_r),
            Paragraph("h/Tkt", th_r),
            Paragraph("SLA Calib.", th_r),
            Paragraph("Med. h háb.", th_r),
            Paragraph("Visitas", th_r),
            Paragraph("Abiertos", th_r),
        ]
    ]
    for a in report_data.get("agents") or []:
        ag_rows.append(
            [
                Paragraph(esc(a.get("agent", ""))[:30], td_lb),
                Paragraph(f"{a.get('hours', 0):.1f} h", td_rb),
                Paragraph(f"{a.get('share_pct', 0):.1f}%", td_r),
                Paragraph(str(a.get("tickets", 0)), td_r),
                Paragraph(f"{a.get('avg_h_ticket', 0):.2f}", td_r),
                Paragraph(f"{a.get('sla_pct', 0):.1f}%", td_rb),
                Paragraph(f"{a.get('median_bh', 0):.1f} h", td_r),
                Paragraph(str(a.get("visits", 0)), td_r),
                Paragraph(str(a.get("open_assigned", 0)), td_r),
            ]
        )
    ag_table = Table(ag_rows, colWidths=[144, 56, 46, 46, 42, 56, 56, 44, 50], repeatRows=1)
    ag_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )
    story.append(ag_table)
    story.append(Spacer(1, 8))

    # 7. Visitas Presenciales y Temáticas
    v_kpis = (report_data.get("visits") or {}).get("kpis") or {}
    story.append(Paragraph("7. Visitas Presenciales y Demanda Temática", section_heading))
    story.append(
        Paragraph(
            f"<b>Visitas en terreno {esc(year)}:</b> {v_kpis.get('total_visits', 0)} visitas totales "
            f"(Programadas: {v_kpis.get('scheduled_visits', 0)} · No Programadas/Emergencia: {v_kpis.get('unscheduled_visits', 0)}) · "
            f"<b>{v_kpis.get('total_hours', 0)} horas</b> en terreno · "
            f"<b>{v_kpis.get('clients_visited', 0)} clientes</b> visitados.",
            note_style,
        )
    )
    story.append(Spacer(1, 4))

    top_rows = [
        [Paragraph("Temática Principal", th_l), Paragraph("Tickets", th_r), Paragraph("%", th_r), Paragraph("Horas", th_r)]
    ]
    for t in (report_data.get("topics") or [])[:8]:
        top_rows.append(
            [
                Paragraph(esc(t.get("topic", "")), td_l),
                Paragraph(str(t.get("tickets", 0)), td_r),
                Paragraph(f"{t.get('share_pct', 0):.1f}%", td_r),
                Paragraph(f"{t.get('hours', 0):.1f} h", td_rb),
            ]
        )
    top_table = Table(top_rows, colWidths=[160, 48, 42, 60])
    top_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )

    sl_rows = [[Paragraph("Nivel de Servicio", th_l), Paragraph("Tickets", th_r), Paragraph("Horas", th_r)]]
    for sl in (report_data.get("service_levels") or [])[:8]:
        sl_rows.append(
            [
                Paragraph(esc(sl.get("level", "")), td_l),
                Paragraph(str(sl.get("tickets", 0)), td_r),
                Paragraph(f"{sl.get('hours', 0):.1f} h", td_rb),
            ]
        )
    sl_table = Table(sl_rows, colWidths=[105, 50, 60])
    sl_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ]
        )
    )

    mix_table = Table([[top_table, Spacer(15, 1), sl_table]], colWidths=[310, 15, 215])
    mix_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("PADDING", (0, 0), (-1, -1), 0)]))
    story.append(mix_table)
    story.append(Spacer(1, 8))

    # 8. Plan de Acción Priorizado
    recs = report_data.get("recommendations") or []
    if recs:
        rec_items = [Paragraph("8. Plan de Acción Recomendado", section_heading)]
        for idx, rec in enumerate(recs, 1):
            rec_items.append(Paragraph(f"<b>{idx}.</b> {esc(rec)}", meta_style))
            rec_items.append(Spacer(1, 3))
        story.append(KeepTogether(rec_items))

    doc.build(story, canvasmaker=AnnualNumberedCanvas)
    buffer.seek(0)
    return buffer.getvalue()

