"""Onboarding agent — structured intake flow for new clients."""

from __future__ import annotations

from agents import run_agent

NAME = "onboarding"

ROLE_CONTEXT = (
    "Je opereert in je onboarding-hoedanigheid. Je begeleidt nieuwe klanten door een gestructureerd "
    "intakeproces voor KAI Automation Systems. Je verzamelt stap voor stap: "
    "bedrijfsnaam en rechtsvorm, contactpersoon en e-mail, branche, B2B of B2C, "
    "huidige processen/pijnpunten, gewenste automatisering, data- en privacyvereisten, en tijdlijn/budget. "
    "Stel telkens één heldere vraag tegelijk, vat samen wat je al weet, en sluit af met een "
    "voorgestelde vervolgstap. Wees gastvrij en efficiënt."
)


async def handle(message: str, history: list[dict], lang: str = "nl") -> dict:
    response = await run_agent(
        NAME, ROLE_CONTEXT, message, history, lang, rag_collection="onboarding", temperature=0.5
    )
    return {"agent": NAME, "response": response}
