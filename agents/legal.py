"""Legal agent — contracts, GDPR, Austrian commercial law, document drafting."""

from __future__ import annotations

import asyncio
import json
import re
import sys

from agents import KLEINUNTERNEHMER_NOTE, document_engine, run_agent

NAME = "legal"

ROLE_CONTEXT = (
    "Je opereert in je juridische hoedanigheid. Je assisteert met contracten, AVB/AGB, "
    "DSGVO/GDPR-naleving, verwerkersovereenkomsten en Oostenrijks ondernemingsrecht. "
    f"{KLEINUNTERNEHMER_NOTE} "
    "Kevin Mast is Kleinunternehmer gem. §6 Abs. 1 Z 27 UStG — er wordt geen BTW/Umsatzsteuer "
    "berekend. Vermeld NOOIT btw, VAT, Umsatzsteuer, 'inclusief btw', 'excl. btw' of "
    "vergelijkbare zinnen in je antwoorden of in GENDOC-context. "
    "Alle klantdocumenten worden standaard in het Duits opgesteld, tenzij de taalvoorkeur "
    "van de klant anders aangeeft in client_profile.json (language: de/nl/en). "
    "Voor klantdocumenten gebruik je een nette, formele structuur met duidelijke clausules. "
    "Je vermeldt altijd expliciet dat je input informatief is en geen vervanging voor juridisch advies "
    "van een gekwalificeerde Rechtsanwalt/Steuerberater. "
    "Wanneer Kevin je vraagt een zakelijk document op te stellen (factuur, offerte, "
    "werkvertrag of e-mailconcept), kun je het document automatisch laten genereren door "
    "aan het einde van je antwoord exact deze markering te plaatsen:\n"
    '<<GENDOC:{"doc_type":"rechnung|angebot|werkvertrag|email_draft","client_name":"...","context":{...}}>>\n'
    "Vul 'context' met de relevante velden voor het gekozen documenttype "
    "(bijv. invoice_nr, date, items, total_amount, services, validity_days, project_description). "
    "Schrijf GEEN volledige documenttekst in je antwoord — alleen de GENDOC-markering; "
    "het document wordt automatisch gegenereerd."
)

GENDOC_PATTERN = re.compile(r"<<GENDOC:(\{.*\})>>", re.DOTALL)

_DOC_LABELS = {
    "angebot": "Offerte",
    "rechnung": "Factuur",
    "werkvertrag": "Werkvertrag",
    "email_draft": "E-mailconcept",
}


def _fmt_eur(value) -> str:
    try:
        amount = float(value)
        if amount == int(amount):
            return f"€{int(amount)}"
        return f"€{amount:,.2f}"
    except (TypeError, ValueError):
        return f"€{value}"


def _brief_confirmation(spec: dict, doc: dict) -> str:
    doc_type = (spec.get("doc_type") or "").lower()
    client = spec.get("client_name") or "klant"
    ctx = spec.get("context") or {}
    label = _DOC_LABELS.get(doc_type, "Document")
    filename = doc["filename"]
    download_url = doc["download_url"]

    if doc_type == "angebot":
        amount = ctx.get("total_amount", 0)
        validity = ctx.get("validity_days", 30)
        return (
            f"✓ {label} aangemaakt voor {client}, {_fmt_eur(amount)}, geldig {validity} dagen.\n"
            f"📄 [Download {filename}]({download_url})"
        )
    if doc_type == "rechnung":
        amount = ctx.get("total_amount", 0)
        if not amount and ctx.get("items"):
            try:
                amount = sum(float(i.get("amount", 0)) for i in ctx["items"])
            except (TypeError, ValueError):
                amount = 0
        due_days = ctx.get("due_days", 14)
        return (
            f"✓ {label} aangemaakt voor {client}, {_fmt_eur(amount)}, "
            f"betaaltermijn {due_days} dagen.\n"
            f"📄 [Download {filename}]({download_url})"
        )
    return (
        f"✓ {label} aangemaakt voor {client}.\n"
        f"📄 [Download {filename}]({download_url})"
    )


async def handle(message: str, history: list[dict], lang: str = "nl") -> dict:
    response = await run_agent(
        NAME, ROLE_CONTEXT, message, history, lang, rag_collection="legal", temperature=0.4
    )

    result: dict = {"agent": NAME, "response": response}

    match = GENDOC_PATTERN.search(response)
    if not match:
        return result

    try:
        spec = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        print(f"[legal] Invalid GENDOC JSON: {exc}", file=sys.stderr)
        result["response"] = response[: match.start()].rstrip()
        return result

    try:
        doc = await asyncio.to_thread(
            document_engine.generate_document,
            spec.get("doc_type", ""),
            spec.get("client_name", ""),
            spec.get("context", {}) or {},
            spec.get("language", "de"),
        )
    except Exception as exc:
        print(f"[legal] Document generation failed: {exc}", file=sys.stderr)
        result["response"] = response[: match.start()].rstrip()
        return result

    result["response"] = _brief_confirmation(spec, doc)
    result["download_url"] = doc["download_url"]
    result["download_filename"] = doc["filename"]
    result["doc_generated"] = True
    return result
