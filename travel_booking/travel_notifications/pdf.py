"""Generate a branded PDF booking confirmation / e-ticket.

ReportLab is used directly (no HTML-to-PDF browser dependency). The QR code
points at a token-protected verification URL served by Django.
"""
import io
from decimal import Decimal

import qrcode
from django.conf import settings
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

GREEN_DARK = colors.HexColor("#00261a")
GREEN = colors.HexColor("#2c694e")
GREEN_LIGHT = colors.HexColor("#edf6ef")
GREY = colors.HexColor("#414944")
LINE = colors.HexColor("#c0c8c3")


def _money(value):
    try:
        amount = Decimal(str(value or 0))
    except Exception:
        amount = Decimal("0")
    return "$" + f"{amount:,.2f}"


def _date(value):
    if not value:
        return "—"
    try:
        return value.strftime("%d %b %Y")
    except Exception:
        return str(value)


def _display_booking_dates(booking):
    service = booking.service_type or booking.item_type
    start = booking.travel_date or booking.check_in
    end = booking.return_date or booking.check_out
    if service in ("stay", "car_rental", "bike_rental", "multi_city"):
        if start and end:
            return f"{_date(start)} → {_date(end)}"
        return _date(start)
    return _date(start)


def _passenger_lines(booking):
    raw = (booking.passenger_details or "").strip()
    if not raw:
        return []
    lines = []
    for part in raw.replace("\r", "\n").split("\n"):
        part = part.strip()
        if part:
            lines.append(part[:200])
    return lines[:8]


def _styles():
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="TwTitle",
            parent=styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=24,
            leading=28,
            textColor=colors.white,
            spaceAfter=2,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TwSub",
            parent=styles["Normal"],
            fontName="Helvetica",
            fontSize=9,
            leading=13,
            textColor=colors.HexColor("#aeeecb"),
        )
    )
    styles.add(
        ParagraphStyle(
            name="TwH2",
            parent=styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=12,
            leading=16,
            textColor=GREEN_DARK,
            spaceBefore=10,
            spaceAfter=5,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TwBody",
            parent=styles["Normal"],
            fontName="Helvetica",
            fontSize=9,
            leading=13,
            textColor=GREY,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TwSmall",
            parent=styles["Normal"],
            fontName="Helvetica",
            fontSize=7.5,
            leading=11,
            textColor=GREY,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TwRef",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=14,
            leading=18,
            textColor=GREEN_DARK,
        )
    )
    return styles


def _section_title(text, styles):
    return Paragraph(text, styles["TwH2"])


def _kv_table(rows, styles, widths=(58 * mm, 110 * mm)):
    data = []
    for label, value in rows:
        data.append(
            [
                Paragraph(f"<b>{label}</b>", styles["TwBody"]),
                Paragraph(str(value or "—"), styles["TwBody"]),
            ]
        )
    table = Table(data, colWidths=list(widths))
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e7f0e9")),
            ]
        )
    )
    return table


def _qr_image(url):
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=4, border=2)
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#00261a", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    # ReportLab's Image flowable accepts file-like objects, not ImageReader.
    return buffer


def build_booking_pdf(booking):
    """Return PDF bytes for a booking confirmation."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=f"Tripway Booking {booking.booking_reference}",
        author="Tripway",
    )
    styles = _styles()
    story = []

    # Header band
    header = Table(
        [
            [
                Paragraph("TRIPWAY", styles["TwTitle"]),
                Paragraph(
                    "WILDERNESS &amp; STAYS<br/>BOOKING CONFIRMATION",
                    styles["TwSub"],
                ),
            ]
        ],
        colWidths=[105 * mm, 60 * mm],
    )
    header.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), GREEN_DARK),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 14),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 14),
                ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ]
        )
    )
    story.append(header)
    story.append(Spacer(1, 8 * mm))

    # Reference + status
    status_text = (booking.status or "pending").upper()
    ref_data = [
        [
            Paragraph("Booking ID", styles["TwSmall"]),
            Paragraph("Payment status", styles["TwSmall"]),
            Paragraph("Travel status", styles["TwSmall"]),
        ],
        [
            Paragraph(booking.booking_reference, styles["TwRef"]),
            Paragraph(f"<b>{booking.payment_status}</b>", styles["TwBody"]),
            Paragraph(f"<b>{status_text}</b>", styles["TwBody"]),
        ],
    ]
    ref_table = Table(ref_data, colWidths=[70 * mm, 48 * mm, 47 * mm])
    ref_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), GREEN_LIGHT),
                ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.append(ref_table)
    story.append(Spacer(1, 6 * mm))

    # Customer + service
    user = getattr(booking, "user", None)
    user_name = f"{user.first_name} {user.last_name}".strip() if user else ""
    user_email = getattr(user, "email", "") if user else ""
    user_phone = getattr(user, "phone_number", "") if user else ""
    customer_rows = [
        ("Customer name", booking.guest_name or user_name or "Valued Guest"),
        ("Email", booking.guest_email or user_email or "—"),
        ("Phone", booking.guest_phone or user_phone or "—"),
        ("Guests / travellers", booking.guests or 1),
    ]
    service_rows = [
        ("Service type", booking.service_label),
        ("Experience", booking.item_name),
        ("Destination", booking.destination or booking.location),
        ("Travel / stay dates", _display_booking_dates(booking)),
        ("Partner", booking.partner_name or "Tripway verified partner"),
    ]

    two_col = Table(
        [
            [
                [_section_title("Traveller details", styles), _kv_table(customer_rows, styles, (40 * mm, 38 * mm))],
                [_section_title("Service details", styles), _kv_table(service_rows, styles, (40 * mm, 38 * mm))],
            ]
        ],
        colWidths=[87 * mm, 87 * mm],
    )
    two_col.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.append(two_col)

    passengers = _passenger_lines(booking)
    if passengers:
        story.append(_section_title("Passenger information", styles))
        for line in passengers:
            story.append(Paragraph("• " + line, styles["TwBody"]))

    # Payment
    story.append(_section_title("Payment summary", styles))
    payment_rows = [
        ["Subtotal", _money(booking.subtotal or booking.total_amount)],
        ["Taxes", _money(booking.taxes)],
        ["Fees", _money(booking.fees)],
        ["Total amount", _money(booking.total_amount)],
        ["Payment status", booking.payment_status],
        ["Payment reference", booking.payment_reference or "—"],
        ["Payment method", booking.payment_method or "—"],
        ["Paid on", _date(booking.paid_at) if booking.paid_at else "—"],
    ]
    payment_table = Table(
        [[Paragraph(f"<b>{label}</b>", styles["TwBody"]), Paragraph(str(value), styles["TwBody"])] for label, value in payment_rows],
        colWidths=[58 * mm, 110 * mm],
    )
    payment_table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e7f0e9")),
                ("BACKGROUND", (0, 3), (-1, 3), GREEN_LIGHT),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(payment_table)

    # QR + verification
    verify_url = f"{settings.SITE_URL.rstrip('/')}/booking/verify/{booking.verification_token}/"
    qr = Image(_qr_image(verify_url), width=30 * mm, height=30 * mm)
    verify_block = Table(
        [
            [
                qr,
                Paragraph(
                    "<b>Verify this booking</b><br/>"
                    "Scan the QR code or open the secure link below to verify this "
                    "booking with Tripway. The link is unique to this reservation.<br/><br/>"
                    f"<font color='#2c694e'>{verify_url}</font>",
                    styles["TwSmall"],
                ),
            ]
        ],
        colWidths=[46 * mm, 122 * mm],
    )
    verify_block.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BACKGROUND", (0, 0), (-1, -1), GREEN_LIGHT),
                ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.append(Spacer(1, 5 * mm))
    story.append(verify_block)

    # Instructions + cancellation policy
    story.append(_section_title("Important travel instructions", styles))
    instructions = [
        "Carry a government-issued photo ID and this booking confirmation (printed or on your phone).",
        "Arrive at the meeting point or property at least 20 minutes before the scheduled start.",
        "Check the local weather forecast and carry the gear recommended by your partner.",
        "For treks and adventure activities, follow all guide safety instructions and disclose medical conditions.",
        "Contact Tripway support immediately if your travel plans change or you need assistance.",
    ]
    for item in instructions:
        story.append(Paragraph("• " + item, styles["TwSmall"]))

    story.append(_section_title("Cancellation policy", styles))
    story.append(Paragraph(booking.cancellation_policy or "Contact Tripway support for cancellation terms.", styles["TwSmall"]))

    # Footer/support
    story.append(Spacer(1, 5 * mm))
    support = Table(
        [
            [
                Paragraph("<b>Tripway Support</b>", styles["TwBody"]),
                Paragraph(
                    f"support@tripway.example &nbsp;|&nbsp; +1 (800) 412-TREK<br/>"
                    f"24/7 concierge for active travellers<br/>Generated {timezone.now().strftime('%d %b %Y %H:%M')} UTC",
                    styles["TwSmall"],
                ),
            ]
        ],
        colWidths=[40 * mm, 128 * mm],
    )
    support.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f3fcf4")),
                ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(support)

    def _footer(canvas, doc_):
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.4)
        canvas.line(18 * mm, 12 * mm, A4[0] - 18 * mm, 12 * mm)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(GREY)
        canvas.drawString(18 * mm, 8 * mm, "Tripway Inc. — Handcrafted expeditions, serene retreats, alpine sanctuaries.")
        canvas.drawRightString(A4[0] - 18 * mm, 8 * mm, f"Booking {booking.booking_reference} · Page {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buffer.getvalue()


def build_booking_pdf_filename(booking):
    safe_ref = "".join(ch for ch in (booking.booking_reference or "booking") if ch.isalnum() or ch in "-_")
    return f"Tripway-Booking-{safe_ref}.pdf"


def build_booking_invoice_pdf(booking):
    """Payment invoice PDF for My Bookings → Download Invoice."""
    buffer = io.BytesIO()
    doc = runtime_doc = None
    from reportlab.platypus import SimpleDocTemplate as _SDT

    doc = _SDT(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=f"Tripway Invoice {booking.booking_reference}",
        author="Tripway",
    )
    styles = _styles()
    story = []
    header = Table(
        [
            [
                Paragraph("TRIPWAY", styles["TwTitle"]),
                Paragraph("WILDERNESS &amp; STAYS<br/>PAYMENT INVOICE", styles["TwSub"]),
            ]
        ],
        colWidths=[105 * mm, 60 * mm],
    )
    header.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), GREEN_DARK),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 14),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 14),
                ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ]
        )
    )
    story.append(header)
    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph("Invoice", styles["TwH2"]))
    story.append(Paragraph(f"Booking ID: <b>{booking.booking_reference}</b>", styles["TwBody"]))
    story.append(Spacer(1, 4 * mm))
    user = getattr(booking, "user", None)
    user_email = getattr(user, "email", "") if user else ""
    user_phone = getattr(user, "phone_number", "") if user else ""
    customer_rows = [
        ("Billed to", booking.guest_name or user_email or "Valued Guest"),
        ("Email", booking.guest_email or user_email or "—"),
        ("Phone", booking.guest_phone or user_phone or "—"),
        ("Experience", booking.item_name or "Tripway Booking"),
        ("Service", booking.service_label or "Experience"),
        ("Travel dates", _display_booking_dates(booking)),
    ]
    story.append(_kv_table(customer_rows, styles, (58 * mm, 110 * mm)))
    story.append(Spacer(1, 6 * mm))
    story.append(_section_title("Payment summary", styles))
    payment_rows = [
        ["Subtotal", _money(booking.subtotal or booking.total_amount)],
        ["Taxes", _money(booking.taxes)],
        ["Fees", _money(booking.fees)],
        ["Total amount", _money(booking.total_amount)],
        ["Payment status", booking.payment_status],
        ["Payment reference", booking.payment_reference or "—"],
        ["Payment method", booking.payment_method or "—"],
        ["Paid on", _date(booking.paid_at) if booking.paid_at else "—"],
    ]
    payment_table = Table(
        [[Paragraph(f"<b>{label}</b>", styles["TwBody"]), Paragraph(str(value), styles["TwBody"])] for label, value in payment_rows],
        colWidths=[58 * mm, 110 * mm],
    )
    payment_table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e7f0e9")),
                ("BACKGROUND", (0, 3), (-1, 3), GREEN_LIGHT),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(payment_table)
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph("Thank you for booking with Tripway. Keep this invoice for your records.", styles["TwSmall"]))

    def _footer(canvas, doc_):
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.4)
        canvas.line(18 * mm, 12 * mm, A4[0] - 18 * mm, 12 * mm)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(GREY)
        canvas.drawString(18 * mm, 8 * mm, "Tripway Inc. — Handcrafted expeditions, serene retreats, alpine sanctuaries.")
        canvas.drawRightString(A4[0] - 18 * mm, 8 * mm, f"Invoice {booking.booking_reference} · Page {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buffer.getvalue()


def build_booking_invoice_filename(booking):
    safe_ref = "".join(ch for ch in (booking.booking_reference or "booking") if ch.isalnum() or ch in "-_")
    return f"Tripway-Invoice-{safe_ref}.pdf"
