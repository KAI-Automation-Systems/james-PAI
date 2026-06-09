"""Document generation: accounting reports (PDF/Excel) and business documents (PDF/Word).

All output is written to the local ``exports/`` folder and served back through
the API. Branding (logo + company footer) is applied automatically when the
configured logo file is present.
"""

from __future__ import annotations

import datetime
import os
import re
from pathlib import Path

from docx import Document
from docx.shared import Pt, RGBColor
from fpdf import FPDF, XPos, YPos
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

import config

EXPORTS_DIR = config.EXPORTS_DIR

PDF_COL_WIDTHS = (25, 20, 65, 40, 25, 15)
PDF_HEADERS = ("Datum", "Belegnr", "Omschrijving", "Categorie", "Bedrag", "Type")

GREEN_RGB = (34, 197, 94)
RED_RGB = (239, 68, 68)
MUTED_RGB = (102, 102, 102)
HEADER_BG_RGB = (26, 26, 26)
ALT_ROW_RGB = (249, 249, 249)


def _safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")[:80] or "document"


def _setup_pdf_font(pdf: FPDF, style: str = "", size: int = 10) -> None:
    """Use Arial on Windows for € support; fall back to Helvetica + EUR prefix."""
    windir = Path(os.environ.get("WINDIR", "C:/Windows"))
    arial = windir / "Fonts" / "arial.ttf"
    arial_bold = windir / "Fonts" / "arialbd.ttf"
    if arial.exists():
        if not getattr(pdf, "_james_unicode_font", False):
            pdf.add_font("JamesArial", "", str(arial))
            pdf.add_font("JamesArial", "B", str(arial_bold if arial_bold.exists() else arial))
            pdf._james_unicode_font = True
        pdf.set_font("JamesArial", style, size)
        return
    pdf.set_font("Helvetica", style, size)


def _pdf_amount(amount: float, pdf: FPDF | None = None) -> str:
    if pdf is not None and getattr(pdf, "_james_unicode_font", False):
        return f"€ {amount:.2f}"
    return f"EUR {amount:.2f}"


def _truncate(text: str | None, max_len: int) -> str:
    if not text:
        return ""
    text = str(text)
    return text if len(text) <= max_len else text[: max_len - 1] + "..."


def _pdf_draw_rule(pdf: FPDF, y: float) -> float:
    pdf.set_draw_color(200, 200, 200)
    pdf.set_line_width(0.2)
    pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
    return y + 4


def _pdf_logo(pdf: FPDF, y: float) -> float:
    logo = config.LOGO_PATH
    try:
        if Path(logo).is_file():
            pdf.image(str(logo), x=pdf.w - pdf.r_margin - 28, y=y, w=28)
    except Exception:
        pass
    return y


def _company_footer(pdf: FPDF) -> None:
    pdf.set_y(-15)
    _setup_pdf_font(pdf, "", 7)
    pdf.set_text_color(*MUTED_RGB)
    c = config.COMPANY
    footer = (
        f"{c['name']} · {c['owner']} · UID {c['uid']} · IBAN {c['iban']} ({c['bank']}) · "
        f"Gegenereerd door James · {datetime.date.today().isoformat()}"
    )
    pdf.cell(0, 5, footer, align="C", new_x=XPos.LMARGIN, new_y=YPos.NEXT)


# --- Accounting report (PDF) -------------------------------------------------
def generate_pdf(transactions, summary, filter_type, start_date, end_date) -> str:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    pdf.set_margins(10, 10, 10)

    y = pdf.get_y()
    _pdf_logo(pdf, y)
    _setup_pdf_font(pdf, "B", 14)
    pdf.set_text_color(0, 0, 0)
    pdf.set_xy(pdf.l_margin, y)
    pdf.cell(0, 8, config.COMPANY["name"], new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    _setup_pdf_font(pdf, "", 9)
    pdf.set_text_color(*MUTED_RGB)
    pdf.cell(0, 5, "Einzelunternehmer · Tirol, Österreich · Kleinunternehmer §6 Abs. 1 Z 27 UStG",
             new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(0, 0, 0)
    pdf.cell(0, 5, "Einnahmen-Ausgaben-Rechnung", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.cell(0, 5, f"Periode: {start_date} t/m {end_date}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y = _pdf_draw_rule(pdf, pdf.get_y() + 2)

    row_h = 7
    _setup_pdf_font(pdf, "B", 8)
    pdf.set_fill_color(*HEADER_BG_RGB)
    pdf.set_text_color(255, 255, 255)
    pdf.set_xy(pdf.l_margin, y)
    for header, width in zip(PDF_HEADERS, PDF_COL_WIDTHS):
        pdf.cell(width, row_h, header, border=0, align="R" if header == "Bedrag" else "L", fill=True)
    y = pdf.get_y() + row_h

    _setup_pdf_font(pdf, "", 8)
    for idx, tx in enumerate(transactions):
        if y + row_h > pdf.h - 40:
            pdf.add_page()
            y = pdf.get_y()
        fill = idx % 2 == 1
        pdf.set_fill_color(*(ALT_ROW_RGB if fill else (255, 255, 255)))
        amount = float(tx.get("amount") or 0)
        tx_type = tx.get("type", "")
        type_char = "I" if tx_type == "income" else "U"
        type_color = GREEN_RGB if tx_type == "income" else RED_RGB
        cells = [
            (str(tx.get("date", ""))[:10], "L", (0, 0, 0)),
            (tx.get("beleg_nr") or "-", "L", (0, 0, 0)),
            (_truncate(tx.get("description"), 35), "L", (0, 0, 0)),
            (_truncate(tx.get("category"), 22), "L", (0, 0, 0)),
            (_pdf_amount(amount, pdf), "R", (0, 0, 0)),
            (type_char, "C", type_color),
        ]
        pdf.set_xy(pdf.l_margin, y)
        for (text, align, color), width in zip(cells, PDF_COL_WIDTHS):
            pdf.set_text_color(*color)
            pdf.cell(width, row_h, text, border=0, align=align, fill=fill)
        y += row_h

    y += 4
    _setup_pdf_font(pdf, "B", 9)
    pdf.set_text_color(0, 0, 0)
    total_income = float(summary.get("total_income", 0))
    total_expenses = float(summary.get("total_expenses", 0))
    net = float(summary.get("net", 0))
    pdf.set_xy(pdf.l_margin, y)
    pdf.cell(0, 6, f"Totaal inkomsten: {_pdf_amount(total_income, pdf)}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.cell(0, 6, f"Totaal uitgaven:  {_pdf_amount(total_expenses, pdf)}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*(GREEN_RGB if net >= 0 else RED_RGB))
    pdf.cell(0, 6, f"Netto:            {_pdf_amount(net, pdf)}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    _company_footer(pdf)
    filename = f"boekhouding_{filter_type}_{start_date}_{end_date}.pdf"
    pdf.output(str(EXPORTS_DIR / filename))
    return filename


# --- Accounting report (Excel) ----------------------------------------------
def generate_excel(transactions, summary, filter_type, start_date, end_date) -> str:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws_tx = wb.active
    ws_tx.title = "Transacties"
    ws_sum = wb.create_sheet("Samenvatting")

    header_fill = PatternFill("solid", fgColor="2D2D2D")
    header_font = Font(bold=True, color="FFFFFF")
    thin = Side(style="thin", color="DDDDDD")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws_tx.merge_cells("A1:F1")
    ws_tx["A1"] = f"{config.COMPANY['name']} — Einnahmen-Ausgaben-Rechnung"
    ws_tx["A1"].font = Font(bold=True, size=13)
    ws_tx.merge_cells("A2:F2")
    ws_tx["A2"] = f"Periode: {start_date} t/m {end_date}"
    ws_tx["A2"].font = Font(italic=True, size=10)

    headers = ("Datum", "Belegnr", "Omschrijving", "Categorie", "Bedrag (€)", "Type")
    for col, label in enumerate(headers, start=1):
        cell = ws_tx.cell(row=4, column=col, value=label)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    income_fill = PatternFill("solid", fgColor="DCFCE7")
    expense_fill = PatternFill("solid", fgColor="FEE2E2")
    for row_idx, tx in enumerate(transactions, start=5):
        amount = float(tx.get("amount") or 0)
        tx_type = tx.get("type", "")
        values = (
            str(tx.get("date", ""))[:10],
            tx.get("beleg_nr") or "-",
            tx.get("description") or "",
            tx.get("category") or "",
            amount,
            "Inkomen" if tx_type == "income" else "Uitgave",
        )
        for col, value in enumerate(values, start=1):
            cell = ws_tx.cell(row=row_idx, column=col, value=value)
            cell.border = border
            if col == 5:
                cell.number_format = "#,##0.00"
                cell.alignment = Alignment(horizontal="right")
            elif col == 6:
                cell.fill = income_fill if tx_type == "income" else expense_fill
                cell.alignment = Alignment(horizontal="center")

    for col_letter, width in {"A": 14, "B": 12, "C": 40, "D": 28, "E": 14, "F": 12}.items():
        ws_tx.column_dimensions[col_letter].width = width
    ws_tx.freeze_panes = "A5"

    ws_sum["A1"] = "Samenvatting"
    ws_sum["A1"].font = Font(bold=True, size=12)
    ws_sum["A2"] = f"Periode: {start_date} t/m {end_date}"
    ws_sum["A4"], ws_sum["A5"], ws_sum["A6"] = "Totaal inkomsten", "Totaal uitgaven", "Netto"
    ws_sum["B4"] = float(summary.get("total_income", 0))
    ws_sum["B5"] = float(summary.get("total_expenses", 0))
    net = float(summary.get("net", 0))
    ws_sum["B6"] = net
    for row in (4, 5, 6):
        ws_sum.cell(row=row, column=2).number_format = '#,##0.00 "€"'
    ws_sum["B6"].font = Font(color="16A34A" if net >= 0 else "DC2626", bold=True)
    ws_sum.column_dimensions["A"].width = 22
    ws_sum.column_dimensions["B"].width = 16

    filename = f"boekhouding_{filter_type}_{start_date}_{end_date}.xlsx"
    wb.save(EXPORTS_DIR / filename)
    return filename


# --- Business document (PDF) -------------------------------------------------
def generate_document_pdf(title: str, body: str, filename: str | None = None, subtitle: str = "") -> str:
    """Render a branded A4 document from light markdown (#, ##, -, blank lines)."""
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=20)
    pdf.add_page()
    pdf.set_margins(20, 18, 20)

    width = pdf.epw  # effective page width; avoids w=0 ambiguity after cells

    def _block(text: str, size: int, height: float, bold: str, color: tuple) -> None:
        _setup_pdf_font(pdf, bold, size)
        pdf.set_text_color(*color)
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(width, height, text)

    y = pdf.get_y()
    _pdf_logo(pdf, y)
    _block(title, 16, 9, "B", (0, 0, 0))
    if subtitle:
        _block(subtitle, 10, 6, "", MUTED_RGB)
    _pdf_draw_rule(pdf, pdf.get_y() + 2)
    pdf.ln(2)

    for raw_line in body.split("\n"):
        line = raw_line.rstrip()
        if not line:
            pdf.ln(3)
            continue
        if line.startswith("## "):
            _block(line[3:], 12, 7, "B", (0, 0, 0))
        elif line.startswith("# "):
            _block(line[2:], 14, 8, "B", (0, 0, 0))
        elif line.startswith(("- ", "* ")):
            _block(f"  •  {line[2:]}", 11, 6, "", (20, 20, 20))
        else:
            _block(line, 11, 6, "", (20, 20, 20))

    _company_footer(pdf)
    filename = filename or f"{_safe_name(title)}.pdf"
    if not filename.endswith(".pdf"):
        filename += ".pdf"
    pdf.output(str(EXPORTS_DIR / filename))
    return filename


# --- Business document (Word) ------------------------------------------------
def generate_docx(title: str, body: str, filename: str | None = None, subtitle: str = "") -> str:
    """Render an editable .docx from the same light markdown as generate_document_pdf."""
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    doc = Document()

    heading = doc.add_heading(title, level=0)
    if subtitle:
        sub = doc.add_paragraph(subtitle)
        sub.runs[0].italic = True
        sub.runs[0].font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    for raw_line in body.split("\n"):
        line = raw_line.rstrip()
        if not line:
            continue
        if line.startswith("## "):
            doc.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            doc.add_heading(line[2:], level=1)
        elif line.startswith(("- ", "* ")):
            doc.add_paragraph(line[2:], style="List Bullet")
        else:
            doc.add_paragraph(line)

    c = config.COMPANY
    footer = doc.add_paragraph()
    run = footer.add_run(
        f"{c['name']} · {c['owner']} · UID {c['uid']} · IBAN {c['iban']} ({c['bank']})"
    )
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)

    filename = filename or f"{_safe_name(title)}.docx"
    if not filename.endswith(".docx"):
        filename += ".docx"
    doc.save(EXPORTS_DIR / filename)
    return filename
