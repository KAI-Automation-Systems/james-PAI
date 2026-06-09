"""Keyword-based agent routing.

Cheap, deterministic, fully local: scores the message against per-agent keyword
sets (Dutch primary, with German/English synonyms) and returns the best match.
Ties or no match fall back to the James orchestrator.
"""

from __future__ import annotations

import re

VALID_AGENTS = ("james", "accounting", "legal", "sales", "marketing", "onboarding", "research", "crm")

# A concrete money reference: a currency symbol next to a number, or an amount
# followed by euro/eur. Used to give accounting priority over sales when money
# actually changes hands.
_MONEY_RE = re.compile(
    r"(?:[€$£]\s*\d|\d[\d.,]*\s*(?:euro|eur)\b|\beur\b)",
    re.IGNORECASE,
)

# Client communication / pipeline actions — checked before document keywords.
_SALES_ACTION_PHRASES = (
    "stuur een offerte",
    "stuur de offerte",
    "verstuur een offerte",
    "verstuur de offerte",
    "deel een offerte",
    "voorstel sturen",
    "klant benaderen",
    "bel de prospect",
    "pitch",
)

# Document drafting / generation — checked before accounting money override.
_DOC_CREATION_PHRASES = (
    "maak een offerte",
    "maak een factuur",
    "genereer een offerte",
    "genereer een factuur",
    "stel een werkvertrag op",
    "stel een contract op",
    "factuur opstellen",
    "rechnung erstellen",
)

# CRM — contact history, follow-ups, relationship tracking.
_CRM_PHRASES = (
    "contact",
    "opvolgen",
    "follow-up",
    "follow up",
    "herinner me",
    "wie is mijn contact",
    "sla op dat",
    "gebeld",
    "gesproken",
    "bellen",
    "vergadering gehad",
)

AGENT_KEYS: dict[str, list[str]] = {
    "accounting": [
        "factuur", "rekening", "boekhouding", "uitgave", "uitgaven", "inkomen", "inkomsten",
        "betaling", "kosten", "belasting", "btw", "winst", "verlies", "budget", "declaratie",
        "bon", "bonnetje", "beleg", "transactie", "saldo", "omzet", "ear", "invoice", "expense", "income",
        "rechnung", "buchhaltung", "steuer", "ausgabe", "einnahme",
        # Income / expense vocabulary (an event with money moving in or out is
        # an accounting matter, even when a counterparty or service is named).
        "ontvangen", "betaald", "betaald gekregen", "factuur betaald", "heeft betaald",
        "betaling ontvangen", "overgemaakt", "overboeking", "heb betaald", "heb gekocht",
        "heb aangeschaft", "gekocht", "aangeschaft", "consultancy",
    ],
    "legal": [
        "contract", "juridisch", "recht", "overeenkomst", "aansprakelijkheid", "gdpr", "avg",
        "dsgvo", "privacy", "wetgeving", "clausule", "voorwaarden", "agb", "verwerkersovereenkomst",
        "nda", "geheimhouding", "legal", "vertrag", "datenschutz",
        # Document generation (drafting, not sending).
        "offerte", "angebot", "maak een offerte", "opstellen", "werkvertrag",
        "factuur opstellen", "rechnung erstellen",
    ],
    "sales": [
        "lead", "prospect", "voorstel", "deal", "acquisitie", "pipeline", "crm",
        "prijs", "prijsstelling", "tarief", "quote", "proposal", "verkoop", "preis",
        "stuur een offerte", "klant benaderen", "pitch", "voorstel sturen", "follow-up",
    ],
    "crm": [
        "contact",
        "contactpersoon",
        "crm",
        "opvolgen",
        "follow-up",
        "follow up",
        "herinner",
        "herinner me",
        "bel",
        "bellen",
        "gebeld",
        "gesproken",
        "gesprek gehad",
        "meeting gehad",
        "vergadering",
        "vergadering gehad",
        "sla op dat",
        "noteer dat",
        "zet een follow-up",
        "wie is mijn contact",
    ],
    "marketing": [
        "campagne", "content", "social", "advertentie", "seo", "branding", "post", "nieuwsbrief",
        "linkedin", "marketing", "merk", "tekst", "copy", "newsletter", "werbung",
    ],
    "onboarding": [
        "onboarding", "nieuwe klant", "nieuw klant", "intake", "welkom", "opstart", "kickoff",
        "aanmelden", "introductie", "kennismaking",
    ],
    "research": [
        "onderzoek", "research", "markt", "marktanalyse", "concurrent", "concurrentie", "analyse",
        "opzoeken", "uitzoeken", "informatie over", "trend", "benchmark", "vergelijking",
        "studie", "recherche", "marktonderzoek",
    ],
}


def route(message: str) -> str:
    text = message.lower()

    if any(phrase in text for phrase in _SALES_ACTION_PHRASES):
        return "sales"

    if any(phrase in text for phrase in _DOC_CREATION_PHRASES):
        return "legal"

    if any(phrase in text for phrase in _CRM_PHRASES):
        return "crm"

    scores: dict[str, int] = {}
    for agent, keywords in AGENT_KEYS.items():
        count = 0
        for keyword in keywords:
            if " " in keyword:
                if keyword in text:
                    count += 1
            elif re.search(r"\b" + re.escape(keyword) + r"\b", text):
                count += 1
        scores[agent] = count

    # Priority rule: a real money amount combined with income/expense vocabulary
    # is an accounting event, even when sales keywords (prijs, ...) also matched.
    # Document-creation phrases are handled above and always route to legal.
    if scores.get("accounting", 0) > 0 and _MONEY_RE.search(message):
        return "accounting"

    best = max(scores.values(), default=0)
    if best == 0:
        return "james"
    winners = [agent for agent, count in scores.items() if count == best]
    if len(winners) == 1:
        return winners[0]
    # Tie-break: accounting beats sales; legal beats sales for document overlap.
    if "accounting" in winners and "sales" in winners:
        return "accounting"
    if "legal" in winners and "sales" in winners:
        return "legal"
    return "james"
