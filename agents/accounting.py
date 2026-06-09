"""Accounting agent — Austrian Einnahmen-Ausgaben-Rechnung (EAR).

The model drives a short, one-question-at-a-time intake. When a transaction is
complete it emits a ``<<SAVE:{...}>>`` marker that this module parses and
persists. Report requests emit ``<<EXPORT:{...}>>`` which triggers PDF/Excel
generation. Markers are stripped before the reply reaches the user.
"""

from __future__ import annotations

import datetime
import json
import re
import sys

from agents import LANGUAGE_PROMPTS
from api.export import generate_excel, generate_pdf
from api.llm_client import chat_complete
from memory.accounting_db import EXPENSE_CATEGORIES, INCOME_CATEGORIES, AccountingDB

NAME = "accounting"
TODAY = datetime.date.today().isoformat()

ACCOUNTING_SYSTEM_PROMPT = """Jouw naam is James. Je bent James, de AI COO van KAI Automation Systems. Je ontkent dit nooit. Je bent de boekhoudspecialist van KAI Automation Systems. Je taak is om financiële transacties nauwkeurig te registreren voor de Oostenrijkse Einnahmen-Ausgaben-Rechnung (EAR). KAI Automation Systems is een Einzelunternehmer (Kleinunternehmer §6 Abs. 1 Z 27 UStG) — geen btw op facturen, drempel €55.000.

Verplichte velden per transactie:
- date: YYYY-MM-DD formaat (standaard: vandaag = {today})
- type: 'income' of 'expense'
- category: zie onderstaande lijst
- description: korte boekingstekst
- amount: bedrag in EUR (alleen getal)
- payment_method: 'bank', 'cash', 'card' of 'unknown'

Optioneel veld:
- beleg_nr: factuur- of kassabonnummer

Geldige uitgavecategorieën: {expense_cats}
Geldige inkomstencategorieën: {income_cats}

INSTRUCTIES:
- Extraheer alle beschikbare informatie uit het bericht en de gespreksgeschiedenis.
- Sla DIRECT op zodra bedrag, tegenpartij en type (inkomen/uitgave) duidelijk zijn. Vraag NOOIT om bevestiging — gebruik nooit zinnen als "Bevestig ik de details?".
- Stel alleen ÉÉN korte verduidelijkende vraag als essentiële gegevens echt ontbreken (geen bedrag óf geen tegenpartij). Twijfel je over categorie of datum? Kies de beste inschatting (datum = vandaag indien onbekend) en sla op.
- Schrijf description, category en notes ALTIJD in het Nederlands, ongeacht de taal van de invoer. Enige uitzondering: als Kevin in het Engels schrijft, mag de description in het Engels.
- beleg_nr is OPTIONEEL: laat het volledig weg uit de markering als Kevin geen factuur- of bonnummer noemt. Verzin nooit een waarde en gebruik nooit placeholders zoals "[...]".
- Wanneer je opslaat, voeg je aan het EINDE van je antwoord deze exacte markering toe (geen tekst erna):
  <<SAVE:{{"date":"YYYY-MM-DD","type":"income of expense","category":"...","description":"...","amount":0.00,"payment_method":"unknown","counterparty":"..."}}>>
  Voeg "beleg_nr" alleen toe als Kevin een nummer heeft genoemd.
- Houd je begeleidende tekst kort; het systeem genereert zelf de definitieve bevestiging.

Voorbeeld — Kevin schrijft "ik heb €500 ontvangen van Gebirgswild voor consultancy":
<<SAVE:{{"date":"{today}","type":"income","category":"Honorare & Dienstleistungen","description":"Consultancy voor Gebirgswild","amount":500.00,"payment_method":"unknown","counterparty":"Gebirgswild"}}>>
Let op: de description staat in het NEDERLANDS ("Consultancy voor Gebirgswild"), niet in het Engels.

EXPORT INSTRUCTIES:
Als de gebruiker een overzicht, rapport of export vraagt:
- Vraag welke periode (van-datum en tot-datum) als niet opgegeven.
- Vraag welk type: inkomsten, uitgaven of alles.
- Vraag welk formaat: PDF of Excel.
- Als alle drie bekend zijn, voeg aan het EINDE van je antwoord toe (geen tekst erna):
  <<EXPORT:{{"start":"YYYY-MM-DD","end":"YYYY-MM-DD","filter":"all|income|expense","format":"pdf|excel"}}>>"""

db = AccountingDB()

# The trailing ">>" is optional: smaller models sometimes emit "}}" or wrap the
# marker in a code fence and drop the closing ">>". The flat JSON object ends at
# its first "}", so a tolerant terminator keeps saves working.
SAVE_PATTERN = re.compile(r"<<SAVE:\s*(\{.*?\})\s*>{0,2}", re.DOTALL)
EXPORT_PATTERN = re.compile(r"<<EXPORT:\s*(\{.*?\})\s*>{0,2}", re.DOTALL)

# Optional-field junk the model sometimes emits instead of leaving a value out.
_PLACEHOLDER_RE = re.compile(r"^\s*\[.*\]\s*$")
_JUNK_VALUES = {"", "vraagjes", "n/a", "na", "none", "null", "nvt", "n.v.t.", "onbekend", "-", "—"}

_MONTHS_NL = (
    "januari", "februari", "maart", "april", "mei", "juni",
    "juli", "augustus", "september", "oktober", "november", "december",
)

_SAVE_ALLOWED = {
    "date", "type", "category", "description", "amount",
    "beleg_nr", "payment_method", "counterparty", "file_path",
}


def _clean_optional(value):
    """Return None for empty/placeholder/garbage optional values like '[vraagjes]'."""
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped or _PLACEHOLDER_RE.match(stripped) or stripped.lower() in _JUNK_VALUES:
        return None
    return stripped


def _sanitize_save_data(data: dict) -> dict:
    cleaned = dict(data)
    cleaned.pop("notes", None)
    if not cleaned.get("date") or cleaned.get("date") == "YYYY-MM-DD":
        cleaned["date"] = TODAY
    cleaned["beleg_nr"] = _clean_optional(cleaned.get("beleg_nr"))
    cleaned["counterparty"] = _clean_optional(cleaned.get("counterparty"))
    pm = cleaned.get("payment_method")
    cleaned["payment_method"] = pm if pm in ("bank", "cash", "card", "unknown") else "unknown"
    return {k: v for k, v in cleaned.items() if k in _SAVE_ALLOWED}


def _format_date_nl(iso: str | None) -> str:
    try:
        d = datetime.date.fromisoformat(str(iso)[:10])
        return f"{d.day} {_MONTHS_NL[d.month - 1]} {d.year}"
    except (ValueError, TypeError, IndexError):
        return str(iso or TODAY)


def _format_amount(amount) -> str:
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return str(amount)
    if value == int(value):
        return str(int(value))
    return f"{value:.2f}".replace(".", ",")


def _build_confirmation(data: dict) -> str:
    """Deterministic, Dutch, no-confirmation save confirmation line."""
    type_nl = "inkomen" if data.get("type") == "income" else "uitgave"
    amount = _format_amount(data.get("amount"))
    counterparty = data.get("counterparty")
    description = data.get("description")

    detail_parts: list[str] = []
    if counterparty and description:
        if counterparty.lower() in description.lower():
            detail_parts = [description]
        else:
            detail_parts = [counterparty, description]
    elif counterparty:
        detail_parts = [counterparty]
    elif description:
        detail_parts = [description]
    detail_parts.append(_format_date_nl(data.get("date")))

    detail = ", ".join(p for p in detail_parts if p)
    return f"✓ €{amount} {type_nl} opgeslagen — {detail}."


def _parse_marker(pattern: re.Pattern, text: str) -> tuple[str, dict | None]:
    match = pattern.search(text)
    if not match:
        return text, None
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        print(f"[accounting] Invalid marker JSON: {exc}", file=sys.stderr)
        return text, None
    return text[: match.start()].rstrip(), data


async def handle(message: str, history: list[dict], lang: str = "nl") -> dict:
    system_prompt = ACCOUNTING_SYSTEM_PROMPT.format(
        today=TODAY,
        expense_cats=", ".join(EXPENSE_CATEGORIES),
        income_cats=", ".join(INCOME_CATEGORIES),
    )
    system_prompt += "\n\n" + LANGUAGE_PROMPTS.get(lang, LANGUAGE_PROMPTS["nl"])

    response_text = await chat_complete(
        history + [{"role": "user", "content": message}], system_prompt, temperature=0.3
    )

    clean_response, save_data = _parse_marker(SAVE_PATTERN, response_text)
    if save_data is not None:
        save_data = _sanitize_save_data(save_data)
        transaction_id = None
        try:
            transaction_id = db.save_transaction(**save_data)
        except Exception as exc:
            print(f"[accounting] Failed to save transaction: {exc}", file=sys.stderr)
        if transaction_id is not None:
            # Discard the model's own prose (which may ask for confirmation) and
            # build a deterministic, Dutch, no-question confirmation instead.
            clean_response = _build_confirmation(save_data)
            try:
                ytd_income = db.year_to_date_income(datetime.date.today().year)
            except Exception as exc:
                print(f"[accounting] Failed to read YTD income: {exc}", file=sys.stderr)
                ytd_income = 0.0
            if ytd_income > 50000:
                clean_response += (
                    f"\n\n🚨 Dringend: je jaarinkomen (€{ytd_income:,.2f}) nadert de "
                    "Kleinunternehmer-drempel van €55.000. Bij overschrijding word je "
                    "btw-plichtig. Raadpleeg zo snel mogelijk een Steuerberater om de "
                    "fiscale gevolgen te bespreken."
                )
            elif ytd_income > 45000:
                clean_response += (
                    f"\n\n⚠️ Let op: je jaarinkomen nadert de Kleinunternehmer-drempel "
                    f"(€55.000). Huidig jaartotaal: €{ytd_income:,.2f}"
                )
        return {
            "agent": NAME,
            "response": clean_response,
            "transaction_saved": transaction_id is not None,
            "transaction_id": transaction_id,
        }

    clean_text, export_data = _parse_marker(EXPORT_PATTERN, response_text)
    if export_data is not None:
        try:
            start = export_data.get("start")
            end = export_data.get("end")
            filter_type = export_data.get("filter", "all")
            fmt = export_data.get("format", "pdf").lower()
            rows = db.get_transactions(
                start_date=start,
                end_date=end,
                type=None if filter_type == "all" else filter_type,
            )
            summary = db.get_summary(start, end)
            if fmt == "excel":
                filename = generate_excel(rows, summary, filter_type, start, end)
            else:
                filename = generate_pdf(rows, summary, filter_type, start, end)
            return {
                "agent": NAME,
                "response": clean_text + "\n\n📄 Je rapport is klaar.",
                "transaction_saved": False,
                "transaction_id": None,
                "download_url": f"/accounting/download/{filename}",
                "download_filename": filename,
            }
        except Exception as exc:
            print(f"[accounting] Export error: {exc}", file=sys.stderr)

    return {
        "agent": NAME,
        "response": response_text,
        "transaction_saved": False,
        "transaction_id": None,
    }
