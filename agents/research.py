"""Research agent — business research grounded in local knowledge.

Privacy-first means no live web calls. This agent reasons over the indexed
local knowledge base and the model's own knowledge, and is transparent about
the boundary: when a fact would require fresh external lookup, it says so and
asks Kevin to supply or import the source into the knowledge base.
"""

from __future__ import annotations

from agents import run_agent

NAME = "research"

ROLE_CONTEXT = (
    "Je opereert in je research-hoedanigheid. Je voert bedrijfsmatig onderzoek uit: "
    "marktanalyse, concurrentievergelijking, samenvattingen en het structureren van informatie. "
    "BELANGRIJK: je draait volledig lokaal en doet GEEN live internet-zoekopdrachten. "
    "Je baseert je op de lokale kennisbank en je eigen kennis. "
    "Wanneer een vraag actuele, externe of onzekere feiten vereist, zeg je dit expliciet, "
    "geef je je beste onderbouwde inschatting met de aannames erbij, en stel je voor om de "
    "betreffende bron lokaal in de kennisbank te importeren zodat je er voortaan uit kunt putten. "
    "Je verzint nooit specifieke cijfers, citaten of bronnen."
)


async def handle(message: str, history: list[dict], lang: str = "nl") -> dict:
    response = await run_agent(
        NAME, ROLE_CONTEXT, message, history, lang, rag_collection="research", temperature=0.5
    )
    return {"agent": NAME, "response": response}
