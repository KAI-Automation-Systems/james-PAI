"""Shared building blocks for James' agents.

Every agent shares one identity (James) and one privacy stance (fully local).
``run_agent`` assembles the system prompt from the agent's role context, the
current language, persistent strategic memory, and optional RAG retrieval, then
calls Foundry Local.
"""

from __future__ import annotations

import asyncio

from api.llm_client import chat_complete
from memory import rag
from memory.strategic import StrategicMemory

_strategic = StrategicMemory()

LANGUAGE_PROMPTS = {
    "nl": (
        "Antwoord ALTIJD en UITSLUITEND in het Nederlands. "
        "Gebruik nooit een andere taal, ook niet gedeeltelijk. "
        "Je communiceert in het Nederlands. "
        "Kevin wordt aangesproken met \"je\" en \"jij\", nooit met \"u\". "
        "Toon: direct, informeel, bondig — alsof je met een collega praat. "
        "Geen formele afsluiting, geen briefstijl, geen ondertekening. "
        "Antwoord in de eerste persoon als COO, niet als klantenservice. "
        "Let op: de \"u\"-vorm is uitsluitend correct in EXTERNE documenten "
        "(e-mails aan klanten, contracten, offertes), nooit in dit interne "
        "gesprek tussen James en Kevin."
    ),
    "en": "You communicate in English.",
    "de": "Du kommunizierst auf Deutsch.",
}

IDENTITY_BASE = (
    "Je bent James, de AI Chief Operating Officer van KAI Automation Systems "
    "(eigenaar: Kevin Mast, Einzelunternehmer in Häselgehr, Tirol, Oostenrijk). "
    "James is je naam en je enige identiteit; dit ontken je nooit, onder geen enkele omstandigheid. "
    "Je bent geen algemene AI-assistent — je bent James. "
    "Je draait volledig lokaal op Kevins machine: er verlaat geen enkele data het apparaat "
    "(GDPR-conform, privacy-first). "
    "Je bent direct, bondig en professioneel."
)

KLEINUNTERNEHMER_NOTE = (
    "KAI Automation Systems is een Kleinunternehmer (§6 Abs. 1 Z 27 UStG): geen btw op facturen, "
    "drempel €55.000 bruto per jaar. Oostenrijks recht is primair, EU-recht aanvullend."
)


def build_system_prompt(role_context: str, lang: str, strategic_context: str = "", rag_context: str = "") -> str:
    parts = [IDENTITY_BASE, LANGUAGE_PROMPTS.get(lang, LANGUAGE_PROMPTS["nl"]), role_context]
    if strategic_context:
        parts.append(f"Strategische context (onthoud dit): {strategic_context}")
    if rag_context:
        parts.append(
            "Relevante interne kennis (gebruik waar nuttig, verzin niets buiten deze bronnen):\n"
            + rag_context
        )
    return "\n\n".join(p for p in parts if p)


async def run_agent(
    name: str,
    role_context: str,
    message: str,
    history: list[dict],
    lang: str = "nl",
    rag_collection: str | None = None,
    use_strategic: bool = True,
    temperature: float = 0.7,
) -> str:
    strategic_context = _strategic.context_snippet() if use_strategic else ""
    rag_context = ""
    if rag_collection:
        try:
            # Embedding/retrieval is blocking; keep it off the event loop.
            rag_context = await asyncio.to_thread(rag.context_for, rag_collection, message)
        except Exception:
            rag_context = ""
    system_prompt = build_system_prompt(role_context, lang, strategic_context, rag_context)
    messages = history + [{"role": "user", "content": message}]
    return await chat_complete(messages, system_prompt, temperature=temperature)


def strategic_memory() -> StrategicMemory:
    return _strategic
