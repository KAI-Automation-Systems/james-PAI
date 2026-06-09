"""Deterministic client detection and on-disk client folder provisioning.

This module contains NO LLM calls. It uses fast string heuristics to spot
candidate client names in a message, checks them against existing folders and
strategic memory, and creates a standard folder structure for a confirmed new
client. The folder layout mirrors the existing client (Werenfried Pfefferkorn).
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import config

# --- Folder layout -----------------------------------------------------------
SUBFOLDERS = [
    "Communicatie",
    "Project",
    "Rechnungen",
    "Verträge",
    "Verträge/Verzonden",
    "Offertes",
    "Onboarding",
    "Rapportages",
]

# --- Name extraction heuristics ---------------------------------------------
# A capitalized token (umlauts allowed) optionally followed by up to 4 more.
_CAP_TOKEN = r"[A-ZÄÖÜ][\wÄÖÜäöüß.&'-]*"
_NAME = rf"{_CAP_TOKEN}(?:\s+(?:[A-ZÄÖÜ0-9]){{1}}[\wÄÖÜäöüß.&'-]*){{0,4}}"

_TRIGGER_WORDS = (
    "klant", "bedrijf", "firma", "für", "fur", "company", "kunde", "kunden",
    "prospect", "lead", "met", "voor", "mit", "bei",
)
# Only the trigger word is case-insensitive (scoped (?i:...)); the captured name
# stays case-sensitive so lowercase words after a trigger are not mistaken for names.
_TRIGGER_RE = re.compile(
    r"\b(?i:" + "|".join(_TRIGGER_WORDS) + r")\b\s+(" + _NAME + r")"
)
_CAP_SEQ_RE = re.compile(_NAME)

# Legal-form suffixes that strongly signal a company name (matched on last token).
_LEGAL_SUFFIXES = {
    "gmbh", "ag", "kg", "kgaa", "og", "gbr", "ohg", "ug", "se", "e.u.", "eu",
    "ltd", "ltd.", "inc", "inc.", "co", "co.", "bv", "b.v.", "nv", "n.v.", "llc",
}

# Capitalized words that on their own should never be treated as a client name.
_STOP = {
    # pronouns / articles / fillers (NL/DE/EN)
    "ik", "je", "jij", "jou", "u", "we", "wij", "het", "de", "een", "dit", "dat",
    "der", "die", "das", "ein", "eine", "ich", "du", "er", "sie", "es", "wir",
    "i", "the", "a", "an", "my", "we", "you", "he", "she", "it", "this", "that",
    # question / common verbs
    "is", "wat", "wie", "hoe", "waar", "wanneer", "waarom", "was", "wer", "wo",
    "wann", "warum", "what", "who", "how", "where", "when", "why", "heb", "hebben",
    "kan", "kun", "kunt", "wil", "moet", "zou", "ben", "bent", "maak", "geef",
    # time words
    "vandaag", "morgen", "gisteren", "heute", "gestern", "today", "tomorrow",
    "maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag",
    "montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
    "september", "oktober", "november", "december", "januar", "februar", "märz",
    "dezember", "january", "february", "march", "may", "june", "july", "august",
    # greetings / own brand
    "hallo", "hoi", "hi", "hey", "hello", "hai", "goedemorgen", "goedemiddag",
    "james", "kevin", "mast", "kai", "automation", "systems", "foundry",
    "afspraak", "meeting", "vergadering", "termin", "offerte", "factuur", "rechnung",
}

# Whole phrases to ignore even when capitalized.
_STOP_PHRASES = {
    "kai automation systems", "kevin mast", "microsoft foundry local",
}


def _clean(candidate: str) -> str:
    candidate = candidate.strip(" \t.,;:!?-")
    candidate = re.sub(r"\s+", " ", candidate)
    return candidate


def _trim_stopwords(candidate: str) -> str:
    """Drop leading/trailing stopword tokens (e.g. a sentence-initial 'Ik')."""
    tokens = candidate.split()
    while tokens and tokens[0].lower().strip(".") in _STOP:
        tokens.pop(0)
    while tokens and tokens[-1].lower().strip(".") in _STOP:
        tokens.pop()
    return " ".join(tokens)


def _has_legal_suffix(candidate: str) -> bool:
    tokens = candidate.split()
    return bool(tokens) and tokens[-1].lower().strip(".") in _LEGAL_SUFFIXES


def extract_candidate_names(message: str) -> list[str]:
    """Return an ordered, de-duplicated list of potential client names."""
    if not message or not message.strip():
        return []

    raw: list[tuple[str, bool]] = []  # (candidate, allow_single)

    # Strategy A: trigger word directly followed by a capitalized name.
    for match in _TRIGGER_RE.finditer(message):
        raw.append((match.group(1), True))

    # Strategy B & C: scan all capitalized sequences.
    for match in _CAP_SEQ_RE.finditer(message):
        text = match.group(0)
        if _has_legal_suffix(text):
            raw.append((text, True))   # B: company suffix -> strong, single ok
        else:
            raw.append((text, False))  # C: needs >= 2 meaningful tokens

    seen: set[str] = set()
    results: list[str] = []
    for candidate, allow_single in raw:
        candidate = _trim_stopwords(_clean(candidate))
        if not candidate:
            continue
        tokens = candidate.split()
        if all(t.lower().strip(".") in _STOP for t in tokens):
            continue
        if candidate.lower() in _STOP_PHRASES:
            continue
        if len(tokens) < 2 and not (allow_single or _has_legal_suffix(candidate)):
            continue
        key = candidate.lower()
        if key in seen:
            continue
        seen.add(key)
        results.append(candidate)
    return results


def sanitize_folder_name(name: str) -> str:
    """Make a Windows-safe folder name while preserving umlauts."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    return cleaned[:120] or "Onbekend"


def _names_match(needle: str, hay: str) -> bool:
    needle = needle.lower().strip()
    hay = (hay or "").lower().strip()
    return bool(hay and (hay == needle or hay in needle or needle in hay))


def _read_profile(folder: Path) -> dict:
    profile_path = folder / "client_profile.json"
    if not profile_path.is_file():
        return {}
    try:
        return json.loads(profile_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}


def find_client_folder(name: str) -> Path | None:
    """Locate a client folder by name, company, or contact (in that priority order)."""
    root = config.CLIENTS_ROOT
    if not name or not root.exists():
        return None
    needle = name.lower().strip()
    folders = [child for child in root.iterdir() if child.is_dir()]

    for child in folders:
        if _names_match(needle, child.name):
            return child

    for child in folders:
        profile = _read_profile(child)
        if _names_match(needle, profile.get("company", "")):
            return child

    for child in folders:
        profile = _read_profile(child)
        for contact in profile.get("contacts") or []:
            if _names_match(needle, contact):
                return child

    return None


def create_client_folder(
    name: str,
    segment: str,
    company: str = "",
    email: str = "",
    language: str = "de",
    phone: str = "",
    project: str = "",
    notes: str = "",
) -> dict:
    """Create the standard client folder tree, profile JSON and README."""
    safe = sanitize_folder_name(name)
    base = config.CLIENTS_ROOT / safe
    for sub in SUBFOLDERS:
        (base / sub).mkdir(parents=True, exist_ok=True)

    created_date = date.today().isoformat()

    profile = {
        "name": name,
        "company": company,
        "segment": segment,
        "email": email,
        "phone": phone,
        "language": language,
        "project": project,
        "status": "active",
        "created_date": created_date,
        "notes": notes,
    }
    profile_path = base / "client_profile.json"
    if not profile_path.exists():
        with profile_path.open("w", encoding="utf-8") as fh:
            json.dump(profile, fh, ensure_ascii=False, indent=2)

    readme_path = base / "README.txt"
    if not readme_path.exists():
        seg_label = {"zakelijk": "Zakelijk (B2B)", "particulier": "Particulier (B2C)"}.get(
            segment, segment
        )
        readme = (
            f"Klantdossier — {name}\n"
            f"{'=' * (12 + len(name))}\n\n"
            f"Naam        : {name}\n"
            f"Bedrijf     : {company or '-'}\n"
            f"Segment     : {seg_label}\n"
            f"Taal        : {language}\n"
            f"Aangemaakt  : {created_date}\n\n"
            "Projectomschrijving:\n  - \n\n"
            "Belangrijke contacten:\n  - \n\n"
            "Eerste afspraak (datum):\n  - \n\n"
            "Aangemaakt door James (KAI Automation Systems).\n"
        )
        readme_path.write_text(readme, encoding="utf-8")

    return {"folder_path": str(base), "created": True, "client_name": name}


def detect_new_client(message: str, strategic, dismissed: set[str] | None = None) -> str | None:
    """Return the first candidate name that is NOT a known client or folder."""
    dismissed = dismissed or set()
    for candidate in extract_candidate_names(message):
        if candidate.lower() in dismissed:
            continue
        if strategic.get_client_by_name(candidate) is not None:
            continue
        if find_client_folder(candidate) is not None:
            continue
        return candidate
    return None


_RESEARCH_SYSTEM = (
    "Je bent een zakelijke analist voor KAI Automation Systems. "
    "Geef een gestructureerde analyse op basis van je kennis."
)

_LANG_PATTERN = re.compile(
    r"Aanbevolen taal voor documenten\s*[:\-]?\s*(de|nl|en)\b",
    re.IGNORECASE,
)


def _extract_document_language(analysis: str) -> str:
    match = _LANG_PATTERN.search(analysis)
    if match:
        return match.group(1).lower()

    doc_lang = re.search(
        r"(?:taal voor documenten|document language)\s*[:\-]?\s*(de|nl|en)\b",
        analysis,
        re.IGNORECASE,
    )
    if doc_lang:
        return doc_lang.group(1).lower()

    lowered = analysis.lower()
    if re.search(r"\bduits\s*\(standaard\)|\bdeutsch\s*\(standard\)", lowered):
        return "de"
    if any(
        token in lowered
        for token in ("duitsland", "deutschland", "österreich", "oostenrijk", "münchen", "wien")
    ):
        return "de"
    if any(token in lowered for token in ("nederland", "belgië", "belgie", "amsterdam")):
        return "nl"

    return "de"


async def research_new_client(client_name: str, company: str, folder_path: str) -> None:
    """Background research: LLM brief → bedrijfsanalyse.md → RAG → language + strategic."""
    import sys

    from api import llm_client
    from memory import rag
    from memory.strategic import StrategicMemory

    target = (company or client_name).strip()
    prompt = (
        f"Je bent een business analist. Maak een uitgebreid bedrijfsprofiel voor "
        f"[{target}] op basis van je kennis. Structuur:\n"
        "- Bedrijfsoverzicht (sector, grootte, activiteiten)\n"
        "- Land en taal (welk land, welke taal voor communicatie)\n"
        "- Doelgroep en markt\n"
        "- Mogelijke IT/automatisering behoeften\n"
        "- Aanbevolen communicatiestijl\n"
        "- Relevante wet- en regelgeving (AVG, branchespecifiek)\n"
        "- Aanbevolen taal voor documenten (de/nl/en)\n"
        "Wees specifiek. Als je het bedrijf niet kent, geef dan een analyse "
        "op basis van de branche en het land van herkomst."
    )

    try:
        analysis = await llm_client.chat_complete(
            [{"role": "user", "content": prompt}],
            _RESEARCH_SYSTEM,
            temperature=0.5,
        )
    except Exception as exc:
        print(f"[client_manager] Research LLM failed: {exc}", file=sys.stderr)
        return

    language = _extract_document_language(analysis)
    folder = Path(folder_path)
    today = date.today()
    today_label = today.isoformat()

    profile_path = folder / "client_profile.json"
    if profile_path.is_file():
        try:
            profile = json.loads(profile_path.read_text(encoding="utf-8-sig"))
            profile["language"] = language
            profile_path.write_text(
                json.dumps(profile, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[client_manager] Profile update failed: {exc}", file=sys.stderr)

    md_content = (
        f"# Bedrijfsanalyse: {target}\n"
        f"**Aangemaakt door James op {today_label}**\n"
        f"**Taal voor documenten: {language}**\n\n"
        f"{analysis.strip()}\n\n"
        "---\n"
        "*Gegenereerd door James — KAI Automation Systems*\n"
    )
    analysis_path = folder / "bedrijfsanalyse.md"
    try:
        analysis_path.write_text(md_content, encoding="utf-8")
    except OSError as exc:
        print(f"[client_manager] Could not save bedrijfsanalyse.md: {exc}", file=sys.stderr)
        return

    doc_id = f"clients/{folder.name}/bedrijfsanalyse.md"
    rag.add_document(
        "knowledge",
        md_content,
        doc_id=doc_id,
        metadata={"source": doc_id, "path": str(analysis_path), "client": target},
    )

    StrategicMemory().update_client_research(
        client_name,
        company=company,
        document_language=language,
        research_date=today_label,
    )
