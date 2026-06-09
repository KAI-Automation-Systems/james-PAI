"""Business document generation for KAI Automation Systems.

Wraps the rendering primitives in :mod:`api.export` (``generate_docx`` and
``generate_document_pdf``) with concrete business-document templates: invoices
(Rechnung), offers (Angebot), service contracts (Werkvertrag) and e-mail drafts.

Documents belong to the client: they are written into the client's folder under
``CLIENTS_ROOT`` and a copy is placed in ``EXPORTS_DIR`` so the download endpoint
can serve them. No PDF/Word rendering logic is duplicated here — it lives in
:mod:`api.export`.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
from pathlib import Path

import config
from api.export import EXPORTS_DIR, generate_docx
from memory import client_manager

# doc_type -> client subfolder (mirrors client_manager.SUBFOLDERS).
SUBFOLDERS = {
    "rechnung": "Rechnungen",
    "angebot": "Offertes",
    "werkvertrag": "Verträge",
    "email_draft": "Communicatie",
}

KLEINUNTERNEHMER_FOOTER = (
    "Kleinunternehmer gem. §6 Abs. 1 Z 27 UStG — Es wird keine Umsatzsteuer berechnet."
)

_MONTHS = {
    "de": (
        "Januar", "Februar", "März", "April", "Mai", "Juni",
        "Juli", "August", "September", "Oktober", "November", "Dezember",
    ),
    "nl": (
        "januari", "februari", "maart", "april", "mei", "juni",
        "juli", "augustus", "september", "oktober", "november", "december",
    ),
    "en": (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ),
}

_LABELS = {
    "de": {
        "contact": "Kontakt",
        "recipient": "Empfänger",
        "angebot_title": "Angebot",
        "angebot_data": "Angebotsdaten",
        "date": "Datum",
        "offer_nr": "Angebotsnummer",
        "valid_until": "Gültig bis",
        "valid_for": "Gültig für",
        "days": "Tage",
        "services": "Leistungen",
        "investment": "Investition",
        "payment_terms": "Zahlungsbedingungen",
        "next_steps": "Nächste Schritte",
        "next_steps_text": (
            "Bei Zusage genügt eine kurze Bestätigung per E-Mail; anschließend "
            "erhalten Sie den Werkvertrag und wir vereinbaren den Projektstart."
        ),
        "notes": "Anmerkungen",
        "rechnung_title": "Rechnung Nr.",
        "invoice_data": "Rechnungsdaten",
        "invoice_nr": "Rechnungsnummer",
        "due_by": "Fällig bis",
        "amount": "Rechnungsbetrag",
        "werkvertrag": "Werkvertrag",
        "parties": "Vertragsparteien",
        "contractor": "Auftragnehmer",
        "client": "Auftraggeber",
        "project_desc": "Projektbeschreibung",
        "scope": "Leistungsumfang",
        "duration": "Laufzeit",
        "start": "Beginn",
        "end": "Ende",
        "fee": "Vergütung",
        "applicable_law": "Anwendbares Recht",
        "austrian_law": "Es gilt ausschließlich Österreichisches Recht.",
        "email_draft": "E-Mail Entwurf",
        "subject": "Betreff",
        "tone": "Ton",
        "content": "Inhalt",
    },
    "nl": {
        "contact": "Contact",
        "recipient": "Ontvanger",
        "angebot_title": "Offerte",
        "angebot_data": "Offertegegevens",
        "date": "Datum",
        "offer_nr": "Offertenummer",
        "valid_until": "Geldig tot",
        "valid_for": "Geldig voor",
        "days": "dagen",
        "services": "Diensten",
        "investment": "Investering",
        "payment_terms": "Betalingsvoorwaarden",
        "next_steps": "Volgende stappen",
        "next_steps_text": (
            "Bij akkoord volstaat een korte bevestiging per e-mail; daarna ontvangt u "
            "het werkcontract en plannen we de projectstart."
        ),
        "notes": "Opmerkingen",
        "rechnung_title": "Factuur nr.",
        "invoice_data": "Factuurgegevens",
        "invoice_nr": "Factuurnummer",
        "due_by": "Vervaldatum",
        "amount": "Factuurbedrag",
        "werkvertrag": "Werkcontract",
        "parties": "Contractpartijen",
        "contractor": "Opdrachtnemer",
        "client": "Opdrachtgever",
        "project_desc": "Projectbeschrijving",
        "scope": "Werkomvang",
        "duration": "Looptijd",
        "start": "Start",
        "end": "Einde",
        "fee": "Vergoeding",
        "applicable_law": "Toepasselijk recht",
        "austrian_law": "Oostenrijks recht is van toepassing.",
        "email_draft": "E-mailconcept",
        "subject": "Onderwerp",
        "tone": "Toon",
        "content": "Inhoud",
    },
    "en": {
        "contact": "Contact",
        "recipient": "Recipient",
        "angebot_title": "Quotation",
        "angebot_data": "Quotation details",
        "date": "Date",
        "offer_nr": "Quotation no.",
        "valid_until": "Valid until",
        "valid_for": "Valid for",
        "days": "days",
        "services": "Services",
        "investment": "Investment",
        "payment_terms": "Payment terms",
        "next_steps": "Next steps",
        "next_steps_text": (
            "To proceed, a brief confirmation by e-mail is sufficient; you will then "
            "receive the service contract and we will schedule the project start."
        ),
        "notes": "Notes",
        "rechnung_title": "Invoice no.",
        "invoice_data": "Invoice details",
        "invoice_nr": "Invoice number",
        "due_by": "Due by",
        "amount": "Invoice amount",
        "werkvertrag": "Service contract",
        "parties": "Parties",
        "contractor": "Contractor",
        "client": "Client",
        "project_desc": "Project description",
        "scope": "Scope of work",
        "duration": "Term",
        "start": "Start",
        "end": "End",
        "fee": "Fee",
        "applicable_law": "Applicable law",
        "austrian_law": "Austrian law applies exclusively.",
        "email_draft": "E-mail draft",
        "subject": "Subject",
        "tone": "Tone",
        "content": "Content",
    },
}


def _labels(lang: str) -> dict:
    return _LABELS.get(lang, _LABELS["de"])


def _resolve_language(profile: dict, language_param: str = "de") -> str:
    """client_profile.json ``language`` is the single source of truth."""
    lang = (profile.get("language") or language_param or "de").strip().lower()
    return lang if lang in ("de", "nl", "en") else "de"


def _format_date(lang: str = "de") -> str:
    today = datetime.date.today()
    months = _MONTHS.get(lang, _MONTHS["de"])
    return f"{today.day} {months[today.month - 1]} {today.year}"


def _offer_number() -> str:
    now = datetime.datetime.now()
    return f"KAI-{now.year}-{now:%m%d}-{now:%H%M}"


def _today_iso() -> str:
    return datetime.date.today().isoformat()


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")
    return cleaned[:80] or "document"


def _clean_text(value) -> str:
    """Strip bracket placeholders and empty tokens from context values."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text or text in ("—", "-", "–"):
        return ""
    if re.fullmatch(r"\[[^\]]+\]", text):
        return ""
    return re.sub(r"\[[^\]]+\]", "", text).strip()


def _load_client_profile(client_name: str) -> tuple[Path | None, dict]:
    """Locate the client folder and load its profile JSON (if any)."""
    folder = client_manager.find_client_folder(client_name)
    if folder is None:
        candidate = config.CLIENTS_ROOT / client_manager.sanitize_folder_name(client_name)
        folder = candidate if candidate.exists() else None
    profile: dict = {}
    if folder is not None:
        profile_path = folder / "client_profile.json"
        if profile_path.is_file():
            try:
                profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                profile = {}
    return folder, profile


def _client_address_lines(profile: dict) -> list[str]:
    """Return address lines present in the profile; omit missing fields entirely."""
    lines: list[str] = []
    company = _clean_text(profile.get("company") or profile.get("client_company"))
    name = _clean_text(profile.get("name"))
    if company:
        lines.append(company)
    if name and name != company:
        lines.append(name)

    address = _clean_text(profile.get("address"))
    if address:
        lines.append(address)
    else:
        street = _clean_text(profile.get("street") or profile.get("strasse"))
        if street:
            lines.append(street)
        plz = _clean_text(profile.get("postal_code") or profile.get("plz"))
        city = _clean_text(profile.get("city") or profile.get("ort"))
        if plz and city:
            lines.append(f"{plz} {city}")
        elif city:
            lines.append(city)

    country = _clean_text(profile.get("country") or profile.get("land"))
    if country:
        lines.append(country)

    email = _clean_text(profile.get("email"))
    if email:
        lines.append(email)

    return lines


def _company_footer_section(lang: str) -> str:
    lb = _labels(lang)
    c = config.COMPANY
    lines = [f"## {lb['contact']}", f"- {c['name']}", f"- {c['owner']}"]
    if c.get("uid"):
        lines.append(f"- UID: {c['uid']}")
    if c.get("iban"):
        iban_line = f"- IBAN: {c['iban']}"
        if c.get("bank"):
            iban_line += f" ({c['bank']})"
        lines.append(iban_line)
    if c.get("email"):
        lines.append(f"- {c['email']}")
    return "\n".join(lines)


def _fmt_amount(value) -> str:
    try:
        return f"EUR {float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def _append_kleinunternehmer(sections: list) -> None:
    sections += [KLEINUNTERNEHMER_FOOTER, ""]


def _build_rechnung(ctx: dict, client_name: str, lang: str) -> tuple[str, str, str]:
    lb = _labels(lang)
    company_name = config.COMPANY["name"]
    client_company = _clean_text(ctx.get("client_company") or ctx.get("company")) or client_name
    invoice_nr = _clean_text(ctx.get("invoice_nr")) or _offer_number().replace("KAI-", "R-")
    inv_date = _clean_text(ctx.get("date")) or _format_date(lang)
    due_days = int(ctx.get("due_days", 14) or 14)
    try:
        base = datetime.date.fromisoformat(str(inv_date)[:10])
        due_date = (base + datetime.timedelta(days=due_days)).strftime("%d %m %Y")
    except ValueError:
        today = datetime.date.today()
        due_date = (today + datetime.timedelta(days=due_days)).strftime("%d %m %Y")

    items = ctx.get("items") or []
    total = 0.0
    item_lines = []
    for item in items:
        desc = _clean_text(item.get("description"))
        if not desc:
            continue
        amount = item.get("amount", 0)
        try:
            total += float(amount)
        except (TypeError, ValueError):
            pass
        item_lines.append(f"- {desc}: {_fmt_amount(amount)}")
    if not item_lines:
        item_lines.append("- —")

    title = f"{lb['rechnung_title']} {invoice_nr}".strip()
    subtitle = f"{company_name} — {client_company}"

    sections: list[str] = []
    addr = _client_address_lines(ctx)
    if addr:
        sections += [f"## {lb['recipient']}", *[f"- {line}" for line in addr], ""]

    sections += [
        f"## {lb['invoice_data']}",
        f"- {lb['date']}: {inv_date}",
        f"- {lb['invoice_nr']}: {invoice_nr}",
        f"- {lb['due_by']}: {due_date}",
        "",
        f"## {lb['services']}",
        *item_lines,
        "",
        f"## {lb['amount']}: {_fmt_amount(total)}",
        "",
    ]
    notes = _clean_text(ctx.get("notes"))
    if notes:
        sections += [f"## {lb['notes']}", notes, ""]
    _append_kleinunternehmer(sections)
    sections.append(_company_footer_section(lang))
    return title, subtitle, "\n".join(sections)


def _build_angebot(ctx: dict, client_name: str, lang: str) -> tuple[str, str, str]:
    lb = _labels(lang)
    offer_date = _clean_text(ctx.get("date")) or _format_date(lang)
    offer_nr = _clean_text(ctx.get("offer_nr")) or _offer_number()
    validity_days = int(ctx.get("validity_days", 30) or 30)
    try:
        base = datetime.date.today()
        valid_until = (base + datetime.timedelta(days=validity_days)).strftime("%d %m %Y")
    except ValueError:
        valid_until = ""

    services = ctx.get("services") or []
    service_lines = [f"- {_clean_text(s)}" for s in services if _clean_text(s)]
    if not service_lines:
        fallback = _clean_text(ctx.get("description") or ctx.get("project_description"))
        if fallback:
            service_lines = [f"- {fallback}"]

    title = lb["angebot_title"]
    subtitle = f"{config.COMPANY['name']} — {client_name}"

    sections: list[str] = []
    addr = _client_address_lines(ctx)
    if addr:
        sections += [f"## {lb['recipient']}", *[f"- {line}" for line in addr], ""]

    sections += [
        f"## {lb['angebot_data']}",
        f"- {lb['date']}: {offer_date}",
        f"- {lb['offer_nr']}: {offer_nr}",
        f"- {lb['valid_until']}: {valid_until}",
        f"- {lb['valid_for']}: {validity_days} {lb['days']}",
        "",
        f"## {lb['services']}",
        *(service_lines or ["- —"]),
        "",
        f"## {lb['investment']}: {_fmt_amount(ctx.get('total_amount', 0))}",
        "",
    ]
    payment = _clean_text(ctx.get("payment_terms"))
    if payment:
        sections += [f"## {lb['payment_terms']}", payment, ""]
    sections += [
        f"## {lb['next_steps']}",
        f"- {lb['next_steps_text']}",
        "",
    ]
    notes = _clean_text(ctx.get("notes"))
    if notes:
        sections += [f"## {lb['notes']}", notes, ""]
    _append_kleinunternehmer(sections)
    sections.append(_company_footer_section(lang))
    return title, subtitle, "\n".join(sections)


def _build_werkvertrag(ctx: dict, client_name: str, lang: str) -> tuple[str, str, str]:
    lb = _labels(lang)
    c = config.COMPANY
    title = lb["werkvertrag"]
    subtitle = f"{c['name']} — {client_name}"

    scope = ctx.get("scope") or []
    scope_lines = [f"- {_clean_text(s)}" for s in scope if _clean_text(s)]

    sections: list[str] = []
    addr = _client_address_lines(ctx)
    if addr:
        sections += [f"## {lb['recipient']}", *[f"- {line}" for line in addr], ""]

    sections += [
        f"## {lb['parties']}",
        f"- {lb['contractor']}: {c['name']}, {c['owner']} ({c.get('location', '')})".rstrip(" ()"),
        f"- {lb['client']}: {client_name}",
        "",
        f"## {lb['project_desc']}",
        _clean_text(ctx.get("project_description")) or "—",
        "",
        f"## {lb['scope']}",
        *(scope_lines or ["- —"]),
        "",
        f"## {lb['duration']}",
        f"- {lb['start']}: {_clean_text(ctx.get('start_date')) or '—'}",
        f"- {lb['end']}: {_clean_text(ctx.get('end_date')) or '—'}",
        "",
        f"## {lb['fee']}: {_fmt_amount(ctx.get('total_amount', 0))}",
        "",
        f"## {lb['payment_terms']}",
        _clean_text(ctx.get("payment_terms")) or "—",
        "",
        f"## {lb['applicable_law']}",
        f"- {lb['austrian_law']}",
        "",
    ]
    _append_kleinunternehmer(sections)
    sections.append(_company_footer_section(lang))
    return title, subtitle, "\n".join(sections)


def _build_email_draft(ctx: dict, client_name: str, lang: str) -> tuple[str, str, str]:
    lb = _labels(lang)
    title = lb["email_draft"]
    subtitle = client_name
    subject = _clean_text(ctx.get("subject"))
    tone = _clean_text(ctx.get("tone")) or "formal"
    body_points = ctx.get("body_points") or []
    point_lines = [f"- {_clean_text(p)}" for p in body_points if _clean_text(p)]

    sections = [
        f"## {lb['subject']}",
        subject or "—",
        "",
        f"## {lb['tone']}",
        f"- {tone}",
        "",
        f"## {lb['content']}",
        *(point_lines or ["- —"]),
        "",
    ]
    _append_kleinunternehmer(sections)
    sections.append(_company_footer_section(lang))
    return title, subtitle, "\n".join(sections)


_BUILDERS = {
    "rechnung": _build_rechnung,
    "angebot": _build_angebot,
    "werkvertrag": _build_werkvertrag,
    "email_draft": _build_email_draft,
}


def generate_document(
    doc_type: str,
    client_name: str,
    context: dict,
    language: str = "de",
) -> dict:
    """Render a business document and return its path, filename and download URL.

    The document is written into the client's folder (under ``CLIENTS_ROOT``) when
    that folder exists and additionally copied to ``EXPORTS_DIR`` for download. If
    the client folder does not exist, the document is saved to ``EXPORTS_DIR`` only.

    Document language is determined by ``client_profile.json`` → ``language`` field
    (de/nl/en). Default is German when not set.
    """
    doc_type = (doc_type or "").strip().lower()
    builder = _BUILDERS.get(doc_type)
    if builder is None:
        raise ValueError(f"Onbekend documenttype: {doc_type!r}")

    folder, profile = _load_client_profile(client_name)
    lang = _resolve_language(profile, language)
    merged: dict = {**profile, **(context or {})}

    title, subtitle, body = builder(merged, client_name, lang)

    safe_client = _safe_filename(client_name)
    filename = f"{doc_type}_{safe_client}_{_today_iso()}.docx"

    generate_docx(title, body, filename=filename, subtitle=subtitle)
    exports_path = EXPORTS_DIR / filename

    final_path = exports_path
    if folder is not None:
        subfolder = SUBFOLDERS.get(doc_type, "Communicatie")
        dest_dir = folder / subfolder
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            client_path = dest_dir / filename
            shutil.copyfile(exports_path, client_path)
            final_path = client_path
        except OSError:
            final_path = exports_path

    return {
        "file_path": str(final_path),
        "filename": filename,
        "download_url": f"/document/download/{filename}",
    }
