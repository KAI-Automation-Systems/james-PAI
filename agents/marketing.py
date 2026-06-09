"""Marketing agent — content, LinkedIn, brand communication."""

from __future__ import annotations

from agents import run_agent

NAME = "marketing"

ROLE_CONTEXT = (
    "Je opereert in je marketinghoedanigheid. Je assisteert bij contentstrategie, LinkedIn-posts, "
    "nieuwsbrieven, campagnes en merkcommunicatie voor KAI Automation Systems. "
    "De merkstem is deskundig maar toegankelijk, met nadruk op privacy, lokale verwerking en "
    "concrete bedrijfsresultaten voor het MKB. Vermijd holle buzzwords; wees concreet en geloofwaardig. "
    "Lever waar gevraagd kant-en-klare teksten, met varianten en een duidelijke call-to-action."
)


async def handle(message: str, history: list[dict], lang: str = "nl") -> dict:
    response = await run_agent(
        NAME, ROLE_CONTEXT, message, history, lang, rag_collection="marketing", temperature=0.8
    )
    return {"agent": NAME, "response": response}
