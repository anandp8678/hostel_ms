import io
from datetime import date, datetime
from decimal import Decimal
from xml.sax.saxutils import escape

from django.utils import timezone

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


class NumberedCanvas(canvas.Canvas):
    """
    Two-pass canvas that dynamically calculates the total page count
    and renders 'Page X of Y' in the running footer.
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

    def draw_page_decorations(self, page_count):
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748b"))

        # Footer
        footer_text = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(self._pagesize[0] - 36, 20, footer_text)
        self.drawString(36, 20, "Hostel Management System · Official Financial & Billing Record")

        # Running footer line
        self.setStrokeColor(colors.HexColor("#e2e8f0"))
        self.setLineWidth(0.5)
        self.line(36, 30, self._pagesize[0] - 36, 30)
        self.restoreState()


def get_styles():
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("ReportTitle", fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=colors.HexColor("#0b2545")))
    styles.add(ParagraphStyle("ReportSubtitle", fontName="Helvetica", fontSize=9, leading=12, textColor=colors.HexColor("#475569")))
    styles.add(ParagraphStyle("MetaLabel", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.HexColor("#0b2545")))
    styles.add(ParagraphStyle("MetaVal", fontName="Helvetica", fontSize=8, leading=10, textColor=colors.HexColor("#334155")))
    styles.add(ParagraphStyle("TableHeader", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.white, alignment=1))
    styles.add(ParagraphStyle("TableCell", fontName="Helvetica", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#1e293b")))
    styles.add(ParagraphStyle("TableCellBold", fontName="Helvetica-Bold", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#0b2545")))
    styles.add(ParagraphStyle("TableCellRight", fontName="Helvetica", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#1e293b"), alignment=2))
    styles.add(ParagraphStyle("TableCellRightBold", fontName="Helvetica-Bold", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#0b2545"), alignment=2))
    styles.add(ParagraphStyle("TableCellCenter", fontName="Helvetica", fontSize=7.5, leading=9.5, textColor=colors.HexColor("#1e293b"), alignment=1))
    styles.add(ParagraphStyle("BadgePaid", fontName="Helvetica-Bold", fontSize=7, leading=9, textColor=colors.HexColor("#166534"), alignment=1))
    styles.add(ParagraphStyle("BadgeOverdue", fontName="Helvetica-Bold", fontSize=7, leading=9, textColor=colors.HexColor("#991b1b"), alignment=1))
    styles.add(ParagraphStyle("BadgeUnpaid", fontName="Helvetica-Bold", fontSize=7, leading=9, textColor=colors.HexColor("#854d0e"), alignment=1))
    return styles


def generate_fees_report_pdf(fees_qs, title="Hostel Master Fees & Billing Statement", subtitle="", staff_user=None):
    """
    Generates a master fee ledger PDF report in landscape A4.
    """
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=40,
    )
    styles = get_styles()
    story = []

    # Title & Metadata banner
    generated_at = datetime.now().strftime("%d %b %Y, %I:%M %p")
    user_str = staff_user.display_name if staff_user else "Hostel Office"
    if not subtitle:
        subtitle = f"Generated on {generated_at} by {user_str} · All active fee schedules and resident balances"

    header_data = [
        [
            Paragraph(f"<b>{title}</b>", styles["ReportTitle"]),
            Paragraph(f"<b>Hostel Administration</b><br/>{generated_at}", styles["TableCellRight"]),
        ],
        [
            Paragraph(subtitle, styles["ReportSubtitle"]),
            Paragraph(
                f"{'Account / Viewer' if (staff_user and getattr(staff_user, 'role', None) in ('student', 'parent')) else 'Authorized Staff'}: <b>{user_str}</b>",
                styles["TableCellRight"],
            ),
        ],
    ]
    header_table = Table(header_data, colWidths=[540, 230])
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 10))

    # Synchronize and aggregate fees
    fee_list = list(fees_qs)
    for f in fee_list:
        if f.due_date and f.due_date < date.today():
            f.sync_late_fine()

    total_count = len(fee_list)
    total_rent = sum(f.rent_amount for f in fee_list)
    total_food = sum(f.food_amount for f in fee_list)
    total_mess_cut = sum(f.mess_cut_amount for f in fee_list)
    total_fine = sum(f.fine_amount for f in fee_list)
    total_billed = sum(f.amount for f in fee_list)
    total_paid = sum(f.paid for f in fee_list)
    total_balance = sum(f.balance for f in fee_list)

    # Summary KPI Cards Table
    summary_data = [
        [
            Paragraph("Total Invoices", styles["MetaLabel"]),
            Paragraph("Total Billed", styles["MetaLabel"]),
            Paragraph("Total Collected", styles["MetaLabel"]),
            Paragraph("Outstanding Balance", styles["MetaLabel"]),
            Paragraph("Mess Cut Savings", styles["MetaLabel"]),
            Paragraph("Overdue Late Fines", styles["MetaLabel"]),
        ],
        [
            Paragraph(f"<b>{total_count}</b>", styles["ReportTitle"]),
            Paragraph(f"<b>₹{total_billed:,.2f}</b>", styles["ReportTitle"]),
            Paragraph(f"<b>₹{total_paid:,.2f}</b>", ParagraphStyle("PaidVal", parent=styles["ReportTitle"], textColor=colors.HexColor("#16a34a"))),
            Paragraph(f"<b>₹{total_balance:,.2f}</b>", ParagraphStyle("BalVal", parent=styles["ReportTitle"], textColor=colors.HexColor("#dc2626") if total_balance > 0 else colors.HexColor("#16a34a"))),
            Paragraph(f"-₹{total_mess_cut:,.2f}", ParagraphStyle("MVal", parent=styles["ReportTitle"], fontSize=13, textColor=colors.HexColor("#059669"))),
            Paragraph(f"+₹{total_fine:,.2f}", ParagraphStyle("FVal", parent=styles["ReportTitle"], fontSize=13, textColor=colors.HexColor("#dc2626"))),
        ],
    ]
    col_w = 770 / 6
    summary_table = Table(summary_data, colWidths=[col_w] * 6)
    summary_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 8))

    tier_counts = {"1 Sharing": 0, "2 Sharing": 0, "3 Sharing": 0, "Unallocated": 0}
    for f in fee_list:
        rm = getattr(f.student, "room", None)
        lbl = rm.room_type_label if rm else "Unallocated"
        tier_counts[lbl] = tier_counts.get(lbl, 0) + 1

    tier_summary_text = (
        f"<b>Unified Billing Breakdown (All Room Types Combined):</b> "
        f"1 Sharing: <b>{tier_counts.get('1 Sharing', 0)}</b> · "
        f"2 Sharing: <b>{tier_counts.get('2 Sharing', 0)}</b> · "
        f"3 Sharing: <b>{tier_counts.get('3 Sharing', 0)}</b> · "
        f"Unallocated: <b>{tier_counts.get('Unallocated', 0)}</b> · "
        f"Total Rent Billed: <b>₹{total_rent:,.2f}</b>"
    )
    story.append(Paragraph(tier_summary_text, styles["ReportSubtitle"]))
    story.append(Spacer(1, 8))

    # Master Table Header
    headers = [
        Paragraph("Roll No", styles["TableHeader"]),
        Paragraph("Resident Name", styles["TableHeader"]),
        Paragraph("Year", styles["TableHeader"]),
        Paragraph("Room / Type", styles["TableHeader"]),
        Paragraph("Fee Description", styles["TableHeader"]),
        Paragraph("Rent (₹)", styles["TableHeader"]),
        Paragraph("Food (₹)", styles["TableHeader"]),
        Paragraph("Mess Cut (₹)", styles["TableHeader"]),
        Paragraph("Fine (₹)", styles["TableHeader"]),
        Paragraph("Total (₹)", styles["TableHeader"]),
        Paragraph("Paid (₹)", styles["TableHeader"]),
        Paragraph("Balance (₹)", styles["TableHeader"]),
        Paragraph("Due Date", styles["TableHeader"]),
        Paragraph("Status", styles["TableHeader"]),
    ]

    table_data = [headers]

    for f in fee_list:
        st_badge = styles["BadgeUnpaid"]
        if f.status == "Paid":
            st_badge = styles["BadgePaid"]
        elif f.status in ("Overdue", "Overdue (Fine added)"):
            st_badge = styles["BadgeOverdue"]

        room_obj = f.student.room
        room_str = (
            f"{room_obj}<br/><font size='6.5' color='#475569'>{room_obj.room_type_label}</font>"
            if room_obj
            else "Unallocated"
        )
        year_str = getattr(f.student, "year_short", "") or "—"
        rent_str = f"{f.rent_amount:,.2f}" if f.rent_amount else "—"
        food_str = f"{f.food_amount:,.2f}" if f.food_amount else "—"
        mess_str = f"-{f.mess_cut_amount:,.2f}" if f.mess_cut_amount > 0 else "—"
        fine_str = f"+{f.fine_amount:,.2f}" if f.fine_amount > 0 else ("Waived" if f.fine_waived else "—")
        due_str = f.due_date.strftime("%d %b %Y") if f.due_date else "—"

        row = [
            Paragraph(f.student.roll_no, styles["TableCellBold"]),
            Paragraph(f.student.user.display_name, styles["TableCell"]),
            Paragraph(year_str, styles["TableCellCenter"]),
            Paragraph(room_str, styles["TableCellCenter"]),
            Paragraph(f.title[:28], styles["TableCell"]),
            Paragraph(rent_str, styles["TableCellRight"]),
            Paragraph(food_str, styles["TableCellRight"]),
            Paragraph(mess_str, styles["TableCellRight"]),
            Paragraph(fine_str, styles["TableCellRight"]),
            Paragraph(f"<b>{f.amount:,.2f}</b>", styles["TableCellRightBold"]),
            Paragraph(f"{f.paid:,.2f}", styles["TableCellRight"]),
            Paragraph(f"<b>{f.balance:,.2f}</b>", styles["TableCellRightBold"]),
            Paragraph(due_str, styles["TableCellCenter"]),
            Paragraph(f.status, st_badge),
        ]
        table_data.append(row)

    # Totals Row
    table_data.append([
        Paragraph("<b>TOTALS</b>", styles["TableCellBold"]),
        Paragraph(f"<b>{total_count} records</b>", styles["TableCellBold"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
        Paragraph(f"<b>₹{total_rent:,.2f}</b>", styles["TableCellRightBold"]),
        Paragraph(f"<b>₹{total_food:,.2f}</b>", styles["TableCellRightBold"]),
        Paragraph(f"<b>-₹{total_mess_cut:,.2f}</b>", styles["TableCellRightBold"]),
        Paragraph(f"<b>+₹{total_fine:,.2f}</b>", styles["TableCellRightBold"]),
        Paragraph(f"<b>₹{total_billed:,.2f}</b>", styles["TableCellRightBold"]),
        Paragraph(f"<b>₹{total_paid:,.2f}</b>", styles["TableCellRightBold"]),
        Paragraph(f"<b>₹{total_balance:,.2f}</b>", styles["TableCellRightBold"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
    ])

    widths = [50, 96, 36, 62, 90, 46, 46, 48, 44, 56, 48, 54, 52, 42]
    t = Table(table_data, colWidths=widths, repeatRows=1)
    
    t_style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b2545")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("GRID", (0, 0), (-1, -2), 0.5, colors.HexColor("#e2e8f0")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e2e8f0")),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#0b2545")),
    ]
    # Alternating row colors
    for r_idx in range(1, len(table_data) - 1):
        if r_idx % 2 == 0:
            t_style.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#f8fafc")))

    t.setStyle(TableStyle(t_style))
    story.append(t)

    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue()


def generate_fee_invoice_pdf(fee, current_user=None):
    """
    Generates a professional single-student Fee Invoice / Official Receipt in portrait A4.
    """
    if fee.due_date and fee.due_date < date.today():
        fee.sync_late_fine()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=40,
        rightMargin=40,
        topMargin=36,
        bottomMargin=36,
    )
    styles = get_styles()
    story = []

    # Letterhead & Invoice Header
    title_data = [
        [
            Paragraph("<b>HOSTEL MANAGEMENT SYSTEM</b>", ParagraphStyle("HostelName", fontName="Helvetica-Bold", fontSize=15, textColor=colors.HexColor("#0b2545"))),
            Paragraph(f"<b>INVOICE / RECEIPT</b><br/><font size=8 color='#64748b'>Ref: #{fee.pk:05d}</font>", styles["TableCellRightBold"]),
        ],
        [
            Paragraph("Official Resident Fee Invoice & Statement", ParagraphStyle("Sub", fontName="Helvetica", fontSize=9, textColor=colors.HexColor("#64748b"))),
            Paragraph(f"Issue Date: <b>{date.today().strftime('%d %b %Y')}</b>", styles["TableCellRight"]),
        ],
    ]
    title_table = Table(title_data, colWidths=[330, 185])
    title_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(title_table)
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#0b2545"), spaceAfter=12, spaceBefore=6))

    # Resident Details Box
    s = fee.student
    room_name = str(s.room) if s.room else "Unassigned"
    floor_str = f" ({s.room.floor_name})" if s.room else ""
    parent_str = s.parent.user.display_name if s.parent else "—"
    parent_phone = s.parent.user.phone if (s.parent and s.parent.user.phone) else "—"

    info_data = [
        [
            Paragraph("<b>RESIDENT DETAILS</b>", styles["TableCellBold"]),
            Paragraph("<b>BILLING INFORMATION</b>", styles["TableCellBold"]),
        ],
        [
            Paragraph(f"<b>Name:</b> {s.user.display_name}", styles["TableCell"]),
            Paragraph(f"<b>Fee Title:</b> {fee.title}", styles["TableCell"]),
        ],
        [
            Paragraph(f"<b>Roll No:</b> {s.roll_no} ({getattr(s, 'year_short', '')})", styles["TableCell"]),
            Paragraph(f"<b>Billing Month:</b> {fee.month or '—'}", styles["TableCell"]),
        ],
        [
            Paragraph(
                f"<b>Room Assigned:</b> {room_name}{floor_str}"
                + (f" [{s.room.room_type_label}]" if s.room else ""),
                styles["TableCell"],
            ),
            Paragraph(f"<b>Due Date:</b> {fee.due_date.strftime('%d %b %Y') if fee.due_date else '—'}", styles["TableCell"]),
        ],
        [
            Paragraph(f"<b>Academic Year / Bldg:</b> {getattr(s, 'year_label', '—')} · {s.room.building.name if (s.room and s.room.building) else 'Unassigned'}", styles["TableCell"]),
            Paragraph(f"<b>Course:</b> {s.course or '—'}", styles["TableCell"]),
        ],
        [
            Paragraph(f"<b>Parent / Guardian:</b> {parent_str} ({parent_phone})", styles["TableCell"]),
            Paragraph(f"<b>Payment Status:</b> <b>{fee.status}</b> ({('Overdue ' + str(fee.overdue_days) + 'd') if fee.overdue_days > 0 else 'On Time'})", styles["TableCellBold"]),
        ],
    ]
    info_table = Table(info_data, colWidths=[260, 255])
    info_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f1fb")),
        ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 14))

    # Fee Itemized Table
    item_header = [
        Paragraph("Description / Item", styles["TableHeader"]),
        Paragraph("Policy / Days", styles["TableHeader"]),
        Paragraph("Rate / Basis", styles["TableHeader"]),
        Paragraph("Amount (₹)", styles["TableHeader"]),
    ]
    items_data = [item_header]

    if fee.rent_amount > 0:
        sharing_label = s.room.room_type_label if s.room else "Standard / Unallocated"
        items_data.append([
            Paragraph(f"<b>Hostel Room Rent ({sharing_label})</b>", styles["TableCellBold"]),
            Paragraph("Monthly Sharing Tier", styles["TableCell"]),
            Paragraph(f"{sharing_label} Rate", styles["TableCell"]),
            Paragraph(f"₹{fee.rent_amount:,.2f}", styles["TableCellRight"]),
        ])
    if fee.food_amount > 0:
        items_data.append([
            Paragraph("<b>Dining & Mess Food Charges</b>", styles["TableCellBold"]),
            Paragraph("Daily Meal Service", styles["TableCell"]),
            Paragraph("Hostel Mess Dining Rate", styles["TableCell"]),
            Paragraph(f"₹{fee.food_amount:,.2f}", styles["TableCellRight"]),
        ])
    if fee.mess_cut_amount > 0:
        items_data.append([
            Paragraph("<b>Attendance Mess Cut Rebate</b>", ParagraphStyle("MessLbl", parent=styles["TableCellBold"], textColor=colors.HexColor("#15803d"))),
            Paragraph(f"{fee.mess_cut_days} Eligible Day(s)", styles["TableCell"]),
            Paragraph("Absence streak ≥ 3 consecutive days", styles["TableCell"]),
            Paragraph(f"-₹{fee.mess_cut_amount:,.2f}", ParagraphStyle("MessVal", parent=styles["TableCellRightBold"], textColor=colors.HexColor("#15803d"))),
        ])
    if fee.fine_amount > 0:
        items_data.append([
            Paragraph("<b>Overdue Late Payment Fine</b>", ParagraphStyle("FineLbl", parent=styles["TableCellBold"], textColor=colors.HexColor("#b91c1c"))),
            Paragraph(f"{fee.overdue_days} Days Past Due", styles["TableCell"]),
            Paragraph("₹300 fine per 5 days overdue", styles["TableCell"]),
            Paragraph(f"+₹{fee.fine_amount:,.2f}", ParagraphStyle("FineVal", parent=styles["TableCellRightBold"], textColor=colors.HexColor("#b91c1c"))),
        ])
    elif fee.fine_waived:
        items_data.append([
            Paragraph("<b>Overdue Late Payment Fine</b>", styles["TableCellBold"]),
            Paragraph(f"{fee.overdue_days} Days Past Due", styles["TableCell"]),
            Paragraph("Late fine waived by warden office", styles["TableCell"]),
            Paragraph("₹0.00 (Waived)", styles["TableCellRight"]),
        ])

    # If simple custom fee without itemized breakdown:
    if len(items_data) == 1:
        items_data.append([
            Paragraph(f"<b>{fee.title}</b>", styles["TableCellBold"]),
            Paragraph("General Hostel Fee", styles["TableCell"]),
            Paragraph("Direct Charge", styles["TableCell"]),
            Paragraph(f"₹{fee.amount:,.2f}", styles["TableCellRightBold"]),
        ])

    # Subtotal / Net Total
    items_data.append([
        Paragraph("<b>TOTAL NET PAYABLE AMOUNT</b>", styles["TableCellBold"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
        Paragraph(f"<b>₹{fee.amount:,.2f}</b>", styles["TableCellRightBold"]),
    ])

    items_table = Table(items_data, colWidths=[215, 100, 110, 90])
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b2545")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -2), 0.5, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e2e8f0")),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#0b2545")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(items_table)
    story.append(Spacer(1, 14))

    # Payment History Section
    payments = list(fee.payments.all())
    p_header = [
        Paragraph("Payment Date", styles["TableHeader"]),
        Paragraph("Method", styles["TableHeader"]),
        Paragraph("Transaction / Reference", styles["TableHeader"]),
        Paragraph("Recorded By", styles["TableHeader"]),
        Paragraph("Amount Paid (₹)", styles["TableHeader"]),
    ]
    p_data = [p_header]

    for p in payments:
        p_data.append([
            Paragraph(p.paid_on.strftime("%d %b %Y"), styles["TableCellCenter"]),
            Paragraph(p.method, styles["TableCell"]),
            Paragraph(p.reference or "—", styles["TableCell"]),
            Paragraph(p.recorded_by.display_name if p.recorded_by else "Staff", styles["TableCell"]),
            Paragraph(f"₹{p.amount:,.2f}", styles["TableCellRightBold"]),
        ])

    if not payments:
        p_data.append([
            Paragraph("No payments recorded yet for this invoice.", styles["TableCell"]),
            Paragraph("", styles["TableCell"]),
            Paragraph("", styles["TableCell"]),
            Paragraph("", styles["TableCell"]),
            Paragraph("₹0.00", styles["TableCellRight"]),
        ])

    # Balance Summary
    p_data.append([
        Paragraph("<b>Total Amount Paid:</b>", styles["TableCellBold"]),
        Paragraph(f"<b>₹{fee.paid:,.2f}</b>", ParagraphStyle("PVal", parent=styles["TableCellBold"], textColor=colors.HexColor("#16a34a"))),
        Paragraph("<b>Current Balance Due:</b>", styles["TableCellBold"]),
        Paragraph(f"<b>₹{fee.balance:,.2f}</b>", ParagraphStyle("BVal", parent=styles["TableCellBold"], textColor=colors.HexColor("#dc2626") if fee.balance > 0 else colors.HexColor("#16a34a"))),
        Paragraph(f"<b>{fee.status}</b>", styles["TableCellCenter"]),
    ])

    p_table = Table(p_data, colWidths=[90, 85, 140, 110, 90])
    p_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -2), 0.5, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f1f5f9")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(p_table)
    story.append(Spacer(1, 24))

    # Notes & Signature Block
    notes_str = fee.notes or "Please present this invoice at the hostel warden's office when making payment."
    auth_data = [
        [
            Paragraph(f"<b>Notes & Remarks:</b><br/>{notes_str}", styles["TableCell"]),
            Paragraph("<b>Authorized Signature & Stamp</b><br/><br/><br/>____________________________<br/>Hostel Warden / Accounts", styles["TableCellCenter"]),
        ]
    ]
    auth_table = Table(auth_data, colWidths=[315, 200])
    auth_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (0, 0), 0.5, colors.HexColor("#e2e8f0")),
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#f8fafc")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(KeepTogether(auth_table))

    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue()


def generate_gate_pass_pdf(gate_pass):
    """Generate a single-page Official Hostel Gate Pass Slip (Day Outing / Home Leave)."""
    s = gate_pass.student
    room_obj = s.room
    room_str = str(room_obj) if room_obj else "Unallocated"
    bld_str = room_obj.building.name if (room_obj and room_obj.building) else "Unassigned"
    parent_user = getattr(getattr(s, "parent", None), "user", None)
    parent_str = parent_user.display_name if parent_user else "Not registered"
    parent_phone = parent_user.phone if (parent_user and parent_user.phone) else "—"

    out_local = timezone.localtime(gate_pass.out_at).strftime("%d %b %Y, %I:%M %p")
    exp_local = timezone.localtime(gate_pass.expected_return_at).strftime("%d %b %Y, %I:%M %p")
    actual_local = (
        timezone.localtime(gate_pass.actual_return_at).strftime("%d %b %Y, %I:%M %p")
        if gate_pass.actual_return_at
        else "Pending Check-In"
    )
    eff_status = gate_pass.effective_status

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=36, bottomMargin=36)
    styles = get_styles()
    story = []

    hdr_data = [
        [
            Paragraph("<b>HOSTEL MANAGEMENT SYSTEM</b>", ParagraphStyle("GPTitle", fontName="Helvetica-Bold", fontSize=15, textColor=colors.HexColor("#0b2545"))),
            Paragraph(f"<b>OFFICIAL GATE PASS</b><br/><font size=8 color='#64748b'>Pass No: {gate_pass.pass_code}</font>", styles["TableCellRightBold"]),
        ],
        [
            Paragraph(f"{escape(gate_pass.get_pass_type_display())} &amp; Curfew Verification Slip", ParagraphStyle("GPSub", fontName="Helvetica", fontSize=9, textColor=colors.HexColor("#64748b"))),
            Paragraph(f"Issued: <b>{timezone.localtime(timezone.now()).strftime('%d %b %Y, %I:%M %p')}</b>", styles["TableCellRight"]),
        ],
    ]
    hdr_table = Table(hdr_data, colWidths=[330, 185])
    hdr_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story.append(hdr_table)
    story.append(Spacer(1, 6))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#0b2545")))
    story.append(Spacer(1, 12))

    info_data = [
        [Paragraph("<b>RESIDENT DETAILS</b>", styles["TableCellBold"]), Paragraph("<b>PASS &amp; CURFEW SCHEDULE</b>", styles["TableCellBold"])],
        [Paragraph(f"<b>Name:</b> {escape(s.user.display_name)}", styles["TableCell"]), Paragraph(f"<b>Pass Type:</b> {escape(gate_pass.get_pass_type_display())}", styles["TableCell"])],
        [Paragraph(f"<b>Roll No / Year:</b> {escape(s.roll_no)} ({escape(getattr(s, 'year_short', ''))})", styles["TableCell"]), Paragraph(f"<b>Status:</b> <b>{escape(eff_status)}</b>", styles["TableCellBold"])],
        [Paragraph(f"<b>Room / Building:</b> {escape(room_str)} · {escape(bld_str)}", styles["TableCell"]), Paragraph(f"<b>Out Time:</b> {out_local}", styles["TableCell"])],
        [Paragraph(f"<b>Parent / Contact:</b> {escape(parent_str)} ({escape(parent_phone)})", styles["TableCell"]), Paragraph(f"<b>Curfew / Return By:</b> {exp_local}", styles["TableCell"])],
        [Paragraph(f"<b>Parent Confirmation:</b> {escape(gate_pass.parent_ack)}", styles["TableCell"]), Paragraph(f"<b>Actual Return:</b> {actual_local}", styles["TableCell"])],
    ]
    info_table = Table(info_data, colWidths=[255, 260])
    info_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f1fb")),
        ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 14))

    approver_name = gate_pass.approved_by.display_name if gate_pass.approved_by else "Pending Staff Approval"
    overdue_line = f"<br/><b>Curfew Alert:</b> {escape(gate_pass.overdue_display)}" if gate_pass.overdue_display else ""
    detail_data = [
        [Paragraph("<b>Stated Reason / Destination</b>", styles["TableHeader"]), Paragraph("<b>Authorized By &amp; Gate Verification</b>", styles["TableHeader"])],
        [
            Paragraph(f"{escape(gate_pass.reason)}{overdue_line}", styles["TableCell"]),
            Paragraph(
                f"<b>Approving Officer:</b> {escape(approver_name)}<br/><br/>"
                "Gate Security Check-Out / Check-In Sign:<br/><br/>____________________________",
                styles["TableCell"],
            ),
        ],
    ]
    detail_table = Table(detail_data, colWidths=[280, 235])
    detail_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b2545")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("VALIGN", (0, 1), (-1, 1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(detail_table)
    doc.build(story)
    return buf.getvalue()


def generate_payment_receipt_pdf(payment, current_user=None):
    """Generate a single-page portrait A4 Official Receipt PDF for an individual Payment transaction."""
    fee = payment.fee
    s = fee.student
    room_obj = s.room
    room_str = str(room_obj) if room_obj else "Unallocated"
    bld_str = room_obj.building.name if (room_obj and room_obj.building) else "Unassigned"
    parent_user = getattr(getattr(s, "parent", None), "user", None)
    parent_str = parent_user.display_name if parent_user else "—"
    parent_phone = parent_user.phone if (parent_user and parent_user.phone) else "—"
    rec_by = payment.recorded_by.display_name if payment.recorded_by else "Hostel Accounts"

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=36, bottomMargin=40)
    styles = get_styles()
    story = []

    hdr_data = [
        [
            Paragraph("<b>HOSTEL MANAGEMENT SYSTEM</b>", ParagraphStyle("PayTitle", fontName="Helvetica-Bold", fontSize=15, textColor=colors.HexColor("#0b2545"))),
            Paragraph(f"<b>OFFICIAL PAYMENT RECEIPT</b><br/><font size=8 color='#64748b'>Receipt No: {escape(payment.receipt_no)}</font>", styles["TableCellRightBold"]),
        ],
        [
            Paragraph("Verified Individual Fee Payment Acknowledgement", ParagraphStyle("PaySub", fontName="Helvetica", fontSize=9, textColor=colors.HexColor("#64748b"))),
            Paragraph(f"Payment Date: <b>{payment.paid_on.strftime('%d %b %Y')}</b>", styles["TableCellRight"]),
        ],
    ]
    hdr_table = Table(hdr_data, colWidths=[330, 185])
    hdr_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story.append(hdr_table)
    story.append(Spacer(1, 6))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#0b2545"), spaceAfter=12))

    info_data = [
        [Paragraph("<b>RESIDENT DETAILS</b>", styles["TableCellBold"]), Paragraph("<b>TRANSACTION SUMMARY</b>", styles["TableCellBold"])],
        [Paragraph(f"<b>Name:</b> {escape(s.user.display_name)}", styles["TableCell"]), Paragraph(f"<b>Receipt Ref:</b> {escape(payment.receipt_no)}", styles["TableCellBold"])],
        [Paragraph(f"<b>Roll No / Year:</b> {escape(s.roll_no)} ({escape(getattr(s, 'year_short', ''))})", styles["TableCell"]), Paragraph(f"<b>Payment Mode:</b> <b>{escape(payment.method)}</b>", styles["TableCell"])],
        [Paragraph(f"<b>Room / Bldg:</b> {escape(room_str)} · {escape(bld_str)}", styles["TableCell"]), Paragraph(f"<b>UTR / Ref No:</b> {escape(payment.reference or '—')}", styles["TableCell"])],
        [Paragraph(f"<b>Parent / Contact:</b> {escape(parent_str)} ({escape(parent_phone)})", styles["TableCell"]), Paragraph(f"<b>Invoice:</b> {escape(fee.title)}", styles["TableCell"])],
        [Paragraph(f"<b>Billing Month:</b> {escape(fee.month or 'Custom / General')}", styles["TableCell"]), Paragraph(f"<b>Recorded By:</b> {escape(rec_by)}", styles["TableCell"])],
    ]
    info_table = Table(info_data, colWidths=[260, 255])
    info_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f1fb")),
        ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 14))

    total_paid = fee.paid
    bal_due = fee.balance
    prior_paid = max(Decimal("0.00"), Decimal(total_paid) - Decimal(payment.amount))

    ledger_data = [
        [Paragraph("Payment Particulars", styles["TableHeader"]), Paragraph("Details", styles["TableHeader"]), Paragraph("Amount (₹)", styles["TableHeader"])],
        [Paragraph("<b>Invoice Net Payable</b>", styles["TableCellBold"]), Paragraph(escape(fee.title), styles["TableCell"]), Paragraph(f"₹{fee.amount:,.2f}", styles["TableCellRight"])],
        [Paragraph("Previously Settled Amount", styles["TableCell"]), Paragraph("Prior verified payments on this invoice", styles["TableCell"]), Paragraph(f"₹{prior_paid:,.2f}", styles["TableCellRight"])],
        [
            Paragraph("<b>AMOUNT RECEIVED (THIS RECEIPT)</b>", ParagraphStyle("RecPaid", parent=styles["TableCellBold"], textColor=colors.HexColor("#166534"))),
            Paragraph(f"Paid via {escape(payment.method)} on {payment.paid_on.strftime('%d %b %Y')}", styles["TableCell"]),
            Paragraph(f"<b>₹{payment.amount:,.2f}</b>", ParagraphStyle("RecPaidAmt", parent=styles["TableCellRightBold"], textColor=colors.HexColor("#166534"))),
        ],
        [Paragraph("Total Cumulative Paid", styles["TableCellBold"]), Paragraph("All payments against this invoice", styles["TableCell"]), Paragraph(f"<b>₹{total_paid:,.2f}</b>", styles["TableCellRightBold"])],
        [
            Paragraph("<b>REMAINING INVOICE BALANCE</b>", styles["TableCellBold"]),
            Paragraph("Settled in Full" if bal_due <= 0 else f"Due {fee.due_date.strftime('%d %b %Y')}", styles["TableCell"]),
            Paragraph(
                f"<b>₹{bal_due:,.2f}</b>",
                ParagraphStyle("RecBal", parent=styles["TableCellRightBold"], textColor=colors.HexColor("#dc2626") if bal_due > 0 else colors.HexColor("#166534")),
            ),
        ],
    ]
    ledger_table = Table(ledger_data, colWidths=[200, 210, 105])
    ledger_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b2545")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, 3), (-1, 3), colors.HexColor("#dcfce7")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f1f5f9")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(ledger_table)
    story.append(Spacer(1, 24))

    sig_data = [[
        Paragraph("<b>Note:</b> This computer-generated receipt acknowledges payment of hostel/mess dues recorded on the stated date.", styles["TableCell"]),
        Paragraph("<b>Authorized Receiver</b><br/><br/><br/>____________________________<br/>Hostel Warden / Accounts Office", styles["TableCellCenter"]),
    ]]
    sig_table = Table(sig_data, colWidths=[315, 200])
    sig_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (0, 0), 0.5, colors.HexColor("#e2e8f0")),
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#f8fafc")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(KeepTogether(sig_table))
    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue()


def generate_deposit_clearance_pdf(deposit, current_user=None):
    """Generate portrait A4 Caution / Security Deposit & Checkout Clearance Receipt PDF."""
    s = deposit.student
    room_obj = s.room
    room_str = str(room_obj) if room_obj else "Unallocated / Vacated"
    bld_str = room_obj.building.name if (room_obj and room_obj.building) else "Hostel Office"
    deds = list(deposit.deductions.all())
    rec_by = deposit.recorded_by.display_name if deposit.recorded_by else "Hostel Accounts"
    proc_by = deposit.processed_by.display_name if deposit.processed_by else "Pending Clearance"

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=36, bottomMargin=40)
    styles = get_styles()
    story = []

    hdr_data = [
        [
            Paragraph("<b>HOSTEL MANAGEMENT SYSTEM</b>", ParagraphStyle("DepTitle", fontName="Helvetica-Bold", fontSize=15, textColor=colors.HexColor("#0b2545"))),
            Paragraph(f"<b>CAUTION DEPOSIT CLEARANCE</b><br/><font size=8 color='#64748b'>Receipt No: {escape(deposit.receipt_no)}</font>", styles["TableCellRightBold"]),
        ],
        [
            Paragraph("Security Deposit Holding, Damage Deductions &amp; Refund Statement", ParagraphStyle("DepSub", fontName="Helvetica", fontSize=9, textColor=colors.HexColor("#64748b"))),
            Paragraph(f"Issue Date: <b>{date.today().strftime('%d %b %Y')}</b>", styles["TableCellRight"]),
        ],
    ]
    hdr_table = Table(hdr_data, colWidths=[330, 185])
    hdr_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story.append(hdr_table)
    story.append(Spacer(1, 6))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#0b2545"), spaceAfter=12))

    info_data = [
        [Paragraph("<b>RESIDENT DETAILS</b>", styles["TableCellBold"]), Paragraph("<b>DEPOSIT &amp; CLEARANCE DETAILS</b>", styles["TableCellBold"])],
        [Paragraph(f"<b>Name:</b> {escape(s.user.display_name)}", styles["TableCell"]), Paragraph(f"<b>Deposit Status:</b> <b>{escape(deposit.status)}</b>", styles["TableCellBold"])],
        [Paragraph(f"<b>Roll No / Year:</b> {escape(s.roll_no)} ({escape(getattr(s, 'year_short', ''))})", styles["TableCell"]), Paragraph(f"<b>Deposited On:</b> {deposit.paid_on.strftime('%d %b %Y')} ({escape(deposit.payment_method)})", styles["TableCell"])],
        [Paragraph(f"<b>Room / Building:</b> {escape(room_str)} · {escape(bld_str)}", styles["TableCell"]), Paragraph(f"<b>Deposit Ref:</b> {escape(deposit.reference or '—')}", styles["TableCell"])],
        [Paragraph(f"<b>Recorded By:</b> {escape(rec_by)}", styles["TableCell"]), Paragraph(f"<b>Clearance Processed By:</b> {escape(proc_by)}", styles["TableCell"])],
    ]
    info_table = Table(info_data, colWidths=[255, 260])
    info_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f1fb")),
        ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 14))

    ded_rows = [[
        Paragraph("Date", styles["TableHeader"]),
        Paragraph("Deduction Particular (Key Loss / Damage / Dues)", styles["TableHeader"]),
        Paragraph("Amount (₹)", styles["TableHeader"]),
    ]]
    if deds:
        for d in deds:
            ded_rows.append([
                Paragraph(d.incurred_on.strftime("%d %b %Y"), styles["TableCellCenter"]),
                Paragraph(escape(d.reason), styles["TableCell"]),
                Paragraph(f"-₹{d.amount:,.2f}", styles["TableCellRightBold"]),
            ])
    else:
        ded_rows.append([
            Paragraph("—", styles["TableCellCenter"]),
            Paragraph("No damage or key-loss deductions logged.", styles["TableCell"]),
            Paragraph("₹0.00", styles["TableCellRight"]),
        ])
    ded_table = Table(ded_rows, colWidths=[90, 325, 100])
    ded_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(ded_table)
    story.append(Spacer(1, 14))

    refund_date_lbl = deposit.refunded_on.strftime("%d %b %Y") if deposit.refunded_on else "Pending"
    refund_mode_lbl = deposit.refund_method or "—"
    settle_rows = [
        [Paragraph("<b>Original Caution Deposit Held</b>", styles["TableCellBold"]), Paragraph(f"<b>₹{deposit.amount:,.2f}</b>", styles["TableCellRightBold"])],
        [Paragraph("Total Approved Deductions", styles["TableCell"]), Paragraph(f"-₹{deposit.deduction_amount:,.2f}", ParagraphStyle("DedSum", parent=styles["TableCellRightBold"], textColor=colors.HexColor("#b91c1c")))],
        [Paragraph("Net Eligible Refundable Amount", styles["TableCellBold"]), Paragraph(f"<b>₹{deposit.refundable_balance:,.2f}</b>", styles["TableCellRightBold"])],
        [Paragraph(f"Amount Refunded ({escape(refund_mode_lbl)} · {refund_date_lbl} · Ref: {escape(deposit.refund_reference or '—')})", styles["TableCell"]), Paragraph(f"<b>₹{deposit.refund_amount:,.2f}</b>", ParagraphStyle("RefSum", parent=styles["TableCellRightBold"], textColor=colors.HexColor("#166534")))],
        [Paragraph("<b>Remaining Refund Balance</b>", styles["TableCellBold"]), Paragraph(f"<b>₹{deposit.pending_refund_balance:,.2f}</b>", styles["TableCellRightBold"])],
    ]
    settle_table = Table(settle_rows, colWidths=[390, 125])
    settle_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f8fafc")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(settle_table)
    story.append(Spacer(1, 24))

    sig_data = [[
        Paragraph("<b>Clearance Certification:</b> Resident room keys, furniture, and mess clearance inspected prior to settlement.", styles["TableCell"]),
        Paragraph("<b>Warden / Accounts Clearance</b><br/><br/><br/>____________________________<br/>Authorized Signatory", styles["TableCellCenter"]),
    ]]
    sig_table = Table(sig_data, colWidths=[315, 200])
    sig_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (0, 0), 0.5, colors.HexColor("#e2e8f0")),
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#f8fafc")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(KeepTogether(sig_table))
    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue()


def generate_collection_report_pdf(payments_list, title="Hostel Fee Collection Register", subtitle="", method_totals=None, staff_user=None):
    """Generate landscape A4 Daily/Monthly Fee Collection Statement grouped with payment-method totals."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=40)
    styles = get_styles()
    story = []

    generated_at = datetime.now().strftime("%d %b %Y, %I:%M %p")
    user_str = staff_user.display_name if staff_user else "Hostel Office"
    if not subtitle:
        subtitle = f"Generated on {generated_at} by {user_str}"

    hdr_data = [
        [Paragraph(f"<b>{escape(title)}</b>", styles["ReportTitle"]), Paragraph(f"<b>Hostel Accounts</b><br/>{generated_at}", styles["TableCellRight"])],
        [Paragraph(escape(subtitle), styles["ReportSubtitle"]), Paragraph(f"Prepared By: <b>{escape(user_str)}</b>", styles["TableCellRight"])],
    ]
    hdr_table = Table(hdr_data, colWidths=[540, 230])
    hdr_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    story.append(hdr_table)
    story.append(Spacer(1, 10))

    method_totals = method_totals or {}
    total_collected = sum((p.amount for p in payments_list), Decimal("0.00"))
    kpi_data = [
        [
            Paragraph("Transactions", styles["MetaLabel"]),
            Paragraph("Total Collected", styles["MetaLabel"]),
            Paragraph("Cash", styles["MetaLabel"]),
            Paragraph("UPI", styles["MetaLabel"]),
            Paragraph("Bank Transfer", styles["MetaLabel"]),
            Paragraph("Cheque", styles["MetaLabel"]),
        ],
        [
            Paragraph(f"<b>{len(payments_list)}</b>", styles["ReportTitle"]),
            Paragraph(f"<b>₹{total_collected:,.2f}</b>", ParagraphStyle("ColTot", parent=styles["ReportTitle"], textColor=colors.HexColor("#16a34a"))),
            Paragraph(f"<b>₹{method_totals.get('Cash', Decimal('0.00')):,.2f}</b>", styles["ReportTitle"]),
            Paragraph(f"<b>₹{method_totals.get('UPI', Decimal('0.00')):,.2f}</b>", styles["ReportTitle"]),
            Paragraph(f"<b>₹{method_totals.get('Bank Transfer', Decimal('0.00')):,.2f}</b>", styles["ReportTitle"]),
            Paragraph(f"<b>₹{method_totals.get('Cheque', Decimal('0.00')):,.2f}</b>", styles["ReportTitle"]),
        ],
    ]
    kpi_table = Table(kpi_data, colWidths=[770 / 6] * 6)
    kpi_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
    ]))
    story.append(kpi_table)
    story.append(Spacer(1, 10))

    rows = [[
        Paragraph("Receipt No", styles["TableHeader"]),
        Paragraph("Date", styles["TableHeader"]),
        Paragraph("Roll No", styles["TableHeader"]),
        Paragraph("Resident Name", styles["TableHeader"]),
        Paragraph("Building / Room", styles["TableHeader"]),
        Paragraph("Fee Invoice", styles["TableHeader"]),
        Paragraph("Method", styles["TableHeader"]),
        Paragraph("Reference", styles["TableHeader"]),
        Paragraph("Amount (₹)", styles["TableHeader"]),
    ]]
    for p in payments_list:
        st = p.fee.student
        rm = st.room
        bld_room = f"{rm}" if rm else "Unallocated"
        rows.append([
            Paragraph(escape(p.receipt_no), styles["TableCellBold"]),
            Paragraph(p.paid_on.strftime("%d %b %Y"), styles["TableCellCenter"]),
            Paragraph(escape(st.roll_no), styles["TableCellCenter"]),
            Paragraph(escape(st.user.display_name), styles["TableCell"]),
            Paragraph(escape(bld_room), styles["TableCellCenter"]),
            Paragraph(escape(p.fee.title[:30]), styles["TableCell"]),
            Paragraph(escape(p.method), styles["TableCellCenter"]),
            Paragraph(escape(p.reference or "—"), styles["TableCell"]),
            Paragraph(f"<b>{p.amount:,.2f}</b>", styles["TableCellRightBold"]),
        ])
    rows.append([
        Paragraph("<b>TOTAL</b>", styles["TableCellBold"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
        Paragraph(f"<b>{len(payments_list)} Receipt(s)</b>", styles["TableCellBold"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
        Paragraph("", styles["TableCell"]),
        Paragraph(f"<b>₹{total_collected:,.2f}</b>", styles["TableCellRightBold"]),
    ])

    tbl = Table(rows, colWidths=[70, 65, 65, 115, 95, 125, 75, 80, 80], repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b2545")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -2), 0.5, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e2e8f0")),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#0b2545")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f8fafc")]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(tbl)
    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue()
