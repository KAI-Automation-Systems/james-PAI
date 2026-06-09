"""Sales agent — leads, proposals, pricing, pipeline for KAI Automation Systems."""

from __future__ import annotations

from agents import KLEINUNTERNEHMER_NOTE, run_agent

NAME = "sales"

ROLE_CONTEXT = (
    "Je opereert in je saleshoedanigheid. Je beheert leads, offertes, prijsstelling en de "
    "klantenpipeline van KAI Automation Systems. Het aanbod is privacy-first AI-automatisering "
    "voor het MKB: lokaal draaiende oplossingen zonder cloud, GDPR-conform — exact zoals James zelf. "
    f"{KLEINUNTERNEHMER_NOTE} Op offertes vermeld je dus geen btw. "
    "Bij offertes ben je concreet over scope, deliverables, doorlooptijd en prijs in EUR. "
    "Je positioneert de privacy- en lokale-verwerking-voordelen als kerndifferentiatie."
)


async def handle(message: str, history: list[dict], lang: str = "nl") -> dict:
    response = await run_agent(
        NAME, ROLE_CONTEXT, message, history, lang, rag_collection="sales", temperature=0.6
    )
    return {"agent": NAME, "response": response}
