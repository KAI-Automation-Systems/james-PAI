"""James v3.0 — FastAPI application.

Wires together routing, the seven agents, memory, RAG, OCR, and document
export behind a single local HTTP server. On startup it auto-detects Foundry
Local, ensures data folders exist, and (if a knowledge base is present) indexes
it in the background.
"""

from __future__ import annotations

import io
import json
import re
import sys
import asyncio
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import psutil
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import config
from agents import accounting, crm, document_engine, james, legal, marketing, onboarding, research, sales
from agents import strategic_memory
from api import llm_client
from api.export import EXPORTS_DIR
from api.router import VALID_AGENTS, route
from memory import client_manager, rag
from memory.accounting_db import AccountingDB
from memory.communicatie import CommunicatieRegister
from memory.crm import CRMDB, ensure_ready as crm_ensure_ready
from memory.memory_manager import MemoryManager
from tools import google_workspace, system_tools

# Voice is an optional, additive I/O layer. If its dependencies are missing
# (faster-whisper / sounddevice / pyttsx3), James must still start normally.
try:
    from voice import voice_loop as _voice_loop
except Exception as _voice_exc:  # ImportError or any init-time failure
    _voice_loop = None
    print(f"[startup] Voice layer unavailable: {_voice_exc}", file=sys.stderr)

UI_DIR = config.PROJECT_ROOT / "ui"

AGENT_HANDLERS = {
    "james": james.handle,
    "accounting": accounting.handle,
    "legal": legal.handle,
    "sales": sales.handle,
    "marketing": marketing.handle,
    "onboarding": onboarding.handle,
    "research": research.handle,
    "crm": crm.handle,
}

memory = MemoryManager()
strategic = strategic_memory()
comm_register = CommunicatieRegister()

# --- CRM marker parsing (tolerant, qwen2.5-7b-friendly) ----------------------
_CRM_LOG_RE = re.compile(r"<<CRM_LOG:\s*(\{.*?\})\s*>{0,2}", re.DOTALL)
_CRM_FOLLOWUP_RE = re.compile(r"<<CRM_FOLLOWUP:\s*(\{.*?\})\s*>{0,2}", re.DOTALL)
_CRM_DONE_RE = re.compile(r"<<CRM_DONE:\s*(\{.*?\})\s*>{0,2}", re.DOTALL)


def _extract_json(text: str) -> dict | None:
    """Best-effort JSON dict extraction from a marker payload.

    Handles code fences and extra whitespace; returns None on parse failure.
    """
    if not text:
        return None
    candidate = text.strip()
    # Strip common fence wrappers.
    candidate = re.sub(r"^\s*```(?:json)?\s*", "", candidate, flags=re.IGNORECASE)
    candidate = re.sub(r"\s*```\s*$", "", candidate)
    # If the model included extra text, pull the first {...}.
    m = re.search(r"\{.*\}", candidate, re.DOTALL)
    if m:
        candidate = m.group(0)
    try:
        obj = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _coerce_due_date(raw: str | None) -> str:
    """Convert relative NL due_date to absolute ISO date."""
    today = date.today()
    s = (raw or "").strip().lower()
    if not s:
        return today.isoformat()
    # ISO already?
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        pass

    if "vandaag" in s or "today" in s:
        return today.isoformat()
    if "overmorgen" in s:
        return (today + timedelta(days=2)).isoformat()
    if "morgen" in s:
        return (today + timedelta(days=1)).isoformat()
    if "volgende week" in s:
        return (today + timedelta(days=7)).isoformat()

    m = re.search(r"\bover\s+(\d{1,3})\s+dag", s)
    if m:
        return (today + timedelta(days=int(m.group(1)))).isoformat()

    # Fallback: attempt DD-MM-YYYY or DD/MM/YYYY.
    dm = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b", s)
    if dm:
        d, mo, y = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            return today.isoformat()

    return today.isoformat()


def _mirror_follow_up_to_open_actions(contact: str, due_date: str, description: str) -> None:
    """Mirror urgent CRM follow-ups into strategic.json open_actions (<= 7 days)."""
    try:
        due = date.fromisoformat(str(due_date)[:10])
    except ValueError:
        return
    days = (due - date.today()).days
    if days < 0 or days > 7:
        return

    label = f"CRM: follow-up {contact} — {description}".strip()
    existing = [
        a
        for a in (strategic.state().get("open_actions") or [])
        if not a.get("done") and (a.get("description") or "").strip().lower() == label.lower()
    ]
    if existing:
        return
    strategic.add_action(label, owner="Kevin", due=due.isoformat(), priority="normal")


def _execute_crm_markers(text: str) -> tuple[str, dict]:
    """Parse and execute CRM markers deterministically; return (clean_text, meta)."""
    if not text:
        return text, {"crm_updated": False}

    updated = False
    clean = text

    def _consume(pattern: re.Pattern, handler):
        nonlocal clean, updated
        while True:
            m = pattern.search(clean)
            if not m:
                break
            payload = _extract_json(m.group(1))
            if payload:
                try:
                    handler(payload)
                    updated = True
                except Exception as exc:
                    print(f"[crm] marker execution failed: {exc}", file=sys.stderr)
            clean = (clean[: m.start()] + clean[m.end() :]).strip()

    def _handle_log(p: dict) -> None:
        contact = (p.get("contact") or "").strip()
        company = (p.get("company") or "").strip()
        channel = (p.get("channel") or "other").strip()
        summary = (p.get("summary") or "").strip()
        if not contact or not summary:
            return
        company_id = CRMDB.upsert_company_by_name(company) if company else None
        contact_id = CRMDB.upsert_contact_by_name(contact, company_id=company_id, relationship_type="other")
        if not contact_id:
            return
        CRMDB.log_interaction(
            int(contact_id),
            date_iso=date.today().isoformat(),
            channel=channel,
            summary=summary,
            created_by="james",
        )

    def _handle_followup(p: dict) -> None:
        contact = (p.get("contact") or "").strip()
        company = (p.get("company") or "").strip()
        raw_due = (p.get("due_date") or "").strip()
        description = (p.get("description") or "").strip()
        if not contact or not description:
            return
        due_iso = _coerce_due_date(raw_due)
        company_id = CRMDB.upsert_company_by_name(company) if company else None
        contact_id = CRMDB.upsert_contact_by_name(contact, company_id=company_id, relationship_type="other")
        if not contact_id:
            return
        CRMDB.create_follow_up(int(contact_id), due_date=due_iso, description=description)
        _mirror_follow_up_to_open_actions(contact, due_iso, description)

    def _handle_done(p: dict) -> None:
        contact = (p.get("contact") or "").strip()
        hint = (p.get("description_hint") or "").strip()
        if not contact:
            return
        CRMDB.complete_follow_up_by_hint(contact, hint)

    _consume(_CRM_LOG_RE, _handle_log)
    _consume(_CRM_FOLLOWUP_RE, _handle_followup)
    _consume(_CRM_DONE_RE, _handle_done)

    # Strip any stray code-fence wrappers the model used around markers.
    clean = re.sub(r"```(?:json)?\s*", "", clean, flags=re.IGNORECASE).replace("```", "").strip()
    return clean, {"crm_updated": updated}


def _read_comm_register_items() -> list[dict]:
    """Best-effort read of communicatie_register.json if present."""
    candidates = [
        Path(r"C:\KAI Automation Systems\Communicatie\communicatie_register.json"),
        config.PROJECT_ROOT / "communicatie_register.json",
        config.DB_DIR / "communicatie_register.json",
    ]
    path = next((p for p in candidates if p.is_file()), None)
    if not path:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []

    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    if isinstance(data, dict):
        items = data.get("items") or data.get("pending") or data.get("entries") or []
        return [d for d in items if isinstance(d, dict)] if isinstance(items, list) else []
    return []


def _comm_items_due_within(days_ahead: int = 7) -> list[dict]:
    today = date.today()
    limit = today + timedelta(days=days_ahead)
    results: list[dict] = []
    for item in _read_comm_register_items():
        raw_deadline = item.get("deadline") or item.get("due_date") or item.get("due") or ""
        if not raw_deadline:
            continue
        try:
            d = date.fromisoformat(str(raw_deadline)[:10])
        except ValueError:
            continue
        if d < today or d > limit:
            continue
        done = item.get("done") or item.get("resolved") or item.get("status") in ("done", "resolved", "closed")
        if done:
            continue
        results.append(item | {"_deadline": d.isoformat()})
    results.sort(key=lambda x: x.get("_deadline") or "")
    return results


def _build_morning_briefing() -> str:
    today = date.today()

    # Calendar (today only)
    events_today: list[dict] = []
    try:
        if google_workspace.is_configured() and google_workspace.is_authorized():
            events = google_workspace.list_upcoming_events(days_ahead=7, max_results=10) or []
            for ev in events:
                start = (ev.get("start") or "")[:10]
                if start == today.isoformat():
                    events_today.append(ev)
    except Exception:
        events_today = []

    # Accounting (this month)
    start_month = today.replace(day=1).isoformat()
    acc = AccountingDB().get_summary(start_month, today.isoformat())

    # CRM follow-ups (today + overdue)
    crm_overdue = CRMDB.get_overdue_follow_ups()
    crm_due_today = CRMDB.get_due_follow_ups(0)
    crm_items = crm_overdue + [f for f in crm_due_today if f not in crm_overdue]

    # Communication items (<= 7 days)
    comm_due = _comm_items_due_within(7)

    lines: list[str] = []
    lines.append("Goedemorgen Kevin.\n")

    if events_today:
        lines.append(f"📅 Vandaag: {len(events_today)} afspraak/afspraken")
        for ev in events_today[:3]:
            label = (ev.get('summary') or '(geen titel)').strip()
            start = (ev.get("start") or "")[:16].replace("T", " ")
            lines.append(f"- {start}: {label}")
    else:
        lines.append("📅 Vandaag: geen afspraken (of agenda niet gekoppeld)")

    lines.append(
        f"💰 Deze maand: €{acc.get('total_income', 0):,.2f} inkomsten, €{acc.get('total_expenses', 0):,.2f} uitgaven".replace(
            ",", "X"
        ).replace(".", ",").replace("X", ".")
    )

    if crm_items:
        lines.append(f"🔔 CRM follow-ups (vandaag/overdue): {len(crm_items)}")
        for fu in crm_items[:5]:
            lines.append(f"- {fu.get('contact')}: {fu.get('due_date')} — {fu.get('description')}")
    else:
        lines.append("🔔 CRM follow-ups (vandaag/overdue): geen")

    if comm_due:
        lines.append(f"⚠️ Communicatie (deadline ≤ 7 dagen): {len(comm_due)}")
        for it in comm_due[:3]:
            title = (it.get("title") or it.get("subject") or it.get("description") or "item").strip()
            lines.append(f"- {it.get('_deadline')}: {title}")
    else:
        lines.append("⚠️ Communicatie (deadline ≤ 7 dagen): geen")

    return "\n".join(lines).strip() + "\n\n"


def _crm_context_snippet() -> str:
    """Compact CRM context injected into the CRM agent prompt via user message."""
    try:
        overdue = CRMDB.get_overdue_follow_ups()
        due_7 = CRMDB.get_due_follow_ups(7)
        urgent = overdue + [f for f in due_7 if f not in overdue]
        urgent = urgent[:10]
        recent = CRMDB.recent_interactions(limit=6)
    except Exception:
        urgent = []
        recent = []

    parts: list[str] = []
    if urgent:
        parts.append("Open CRM follow-ups (meest urgent):")
        for fu in urgent:
            parts.append(f"- {fu.get('contact')}: {fu.get('due_date')} — {fu.get('description')}")
    else:
        parts.append("Open CRM follow-ups: geen")

    if recent:
        parts.append("\nRecente interacties:")
        for it in recent:
            parts.append(f"- {it.get('date')} ({it.get('channel')}): {it.get('contact')} — {it.get('summary')}")
    return "\n".join(parts).strip()

# Names the user explicitly marked as "not a client" this session, so James
# does not re-prompt for them on every following message.
_dismissed_clients: set[str] = set()

# Appointments awaiting a concrete day + time, keyed by chat_id. When Kevin
# mentions a meeting without a precise time, we park the counterparty here and
# ask a follow-up; his next reply (with a time) resolves it into a calendar event.
_pending_appointments: dict[str, dict] = {}

# After a calendar event is created for an UNKNOWN counterparty, we defer the
# "is this a new client?" prompt to the NEXT chat turn (so it never piggybacks
# on the calendar confirmation). Keyed by chat_id -> counterparty name.
_pending_new_client_prompt: dict[str, str] = {}

# Original user message parked while the new-client confirmation flow runs.
_pending_original_message: dict[str, str] = {}

# Candidate name awaiting a "contact at existing client?" follow-up (chat_id -> name).
_pending_contact_link: dict[str, str] = {}

# Dutch weekday / month names for human-readable appointment confirmations
# (locale-independent so it works regardless of the OS locale).
_NL_WEEKDAYS = ("maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag")
_NL_MONTHS = (
    "januari", "februari", "maart", "april", "mei", "juni",
    "juli", "augustus", "september", "oktober", "november", "december",
)


def _format_appointment_readable(iso_start: str, iso_end: str) -> str:
    """Render an ISO start/end pair as e.g. 'maandag 1 juni, 14:00–15:00'."""
    try:
        start = datetime.fromisoformat(iso_start)
        end = datetime.fromisoformat(iso_end)
    except ValueError:
        return f"{iso_start} – {iso_end}"
    weekday = _NL_WEEKDAYS[start.weekday()]
    month = _NL_MONTHS[start.month - 1]
    return f"{weekday} {start.day} {month}, {start:%H:%M}–{end:%H:%M}"


def _new_client_prompt(candidate: str) -> dict:
    """Standard 'is this a new client?' confirmation payload."""
    return {
        "agent": "james",
        "response": f"Ik zie een naam die ik niet ken: **{candidate}**. Is dit een nieuwe klant?",
        "requires_confirmation": True,
        "confirmation_type": "new_client",
        "client_name": candidate,
        "buttons": [
            {"label": "Zakelijk", "value": "zakelijk", "action": "new_client_type"},
            {"label": "Particulier", "value": "particulier", "action": "new_client_type"},
            {"label": "Geen klant", "value": "skip", "action": "new_client_type"},
        ],
    }


def _is_unknown_client(name: str) -> bool:
    """True if ``name`` is not dismissed, not in strategic memory, and has no folder."""
    if not name or name.lower() in _dismissed_clients:
        return False
    if strategic.get_client_by_name(name) is not None:
        return False
    if client_manager.find_client_folder(name) is not None:
        return False
    return True


# Instruction injected ahead of a voice request so James answers tersely and
# without markdown — spoken output must sound like a person, not a document.
_VOICE_MODE_INSTRUCTION = (
    "[VOICE MODE: Antwoord in maximaal 2 zinnen. Geen opsommingen, geen markdown, "
    "geen nummering. Spreek als een persoon, niet als een document.]"
)

_VOICE_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE)
_VOICE_NUMBERED_RE = re.compile(r"^\s*\d+[.)]\s+", re.MULTILINE)
_VOICE_BULLET_RE = re.compile(r"^\s*[-*+•▸]\s+", re.MULTILINE)
_VOICE_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_VOICE_ITALIC_RE = re.compile(r"\*([^*\n]+)\*")
_VOICE_MAX_CHARS = 400


def _strip_for_voice(text: str) -> str:
    """Flatten markdown to plain spoken prose and cap length for TTS."""
    if not text:
        return ""
    s = text
    s = _VOICE_HEADING_RE.sub("", s)
    s = _VOICE_NUMBERED_RE.sub("", s)
    s = _VOICE_BULLET_RE.sub("", s)
    s = _VOICE_BOLD_RE.sub(r"\1", s)
    s = _VOICE_ITALIC_RE.sub(r"\1", s)
    s = s.replace("*", "").replace("#", "")
    s = re.sub(r"\s*\n+\s*", " ", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    if len(s) > _VOICE_MAX_CHARS:
        s = s[:_VOICE_MAX_CHARS].rstrip()
    return s


async def _process_chat_message(
    message: str,
    chat_id: str,
    force_agent: str | None = None,
    language: str = "nl",
    is_voice: bool = False,
) -> dict:
    """Route a message through the normal agent pipeline (post-interceptors)."""
    agent = force_agent if force_agent in AGENT_HANDLERS else route(message)
    history = memory.get_history(agent, chat_id, limit=20)
    handler = AGENT_HANDLERS.get(agent, james.handle)
    if agent == "crm":
        crm_ctx = _crm_context_snippet()
        if crm_ctx:
            message = f"{crm_ctx}\n\nVraag van Kevin:\n{message}"
    # Voice requests get a brevity/no-markdown instruction prepended for the
    # agent only; the stored history keeps the user's original message.
    agent_message = f"{_VOICE_MODE_INSTRUCTION} {message}" if is_voice else message
    result = await handler(agent_message, history, language)
    response_raw = strip_artifacts(result.get("response", ""))
    response_clean, crm_meta = _execute_crm_markers(response_raw)
    if is_voice:
        response_clean = _strip_for_voice(response_clean)
    result["response"] = response_clean
    if crm_meta.get("crm_updated"):
        result["crm_updated"] = True
    memory.add_message(agent, "user", message, chat_id)
    memory.add_message(agent, "assistant", result.get("response", ""), chat_id)
    result.setdefault("agent", agent)
    return result


def _append_replay(base: dict, replay: dict) -> dict:
    """Merge a replayed agent result into a client-confirm response."""
    base_text = (base.get("response") or "").rstrip()
    replay_text = (replay.get("response") or "").strip()
    if replay_text:
        base["response"] = f"{base_text}\n\n{replay_text}" if base_text else replay_text
    for key in ("download_url", "download_filename", "doc_generated", "event_created", "event_url"):
        if replay.get(key):
            base[key] = replay[key]
    if replay.get("agent") and replay.get("agent") != "james":
        base["agent"] = replay["agent"]
    return base


async def _replay_pending_message(chat_id: str, language: str = "nl") -> dict | None:
    """Run the parked original message after client flow completes."""
    pending_msg = _pending_original_message.pop(chat_id, None)
    if not pending_msg:
        return None
    return await _process_chat_message(pending_msg, chat_id, language=language)


_CONTACT_YES = ("ja", "yes", "jep", "jawel", "klopt", "inderdaad", "is het")
_CONTACT_NO = ("nee", "no", "nein", "niet", "geen contact", "is niet")


def _resolve_contact_link(message: str) -> tuple[str, dict | None]:
    """Parse a contact-link follow-up. Returns ('pending'|'linked'|'skipped', client|None)."""
    lowered = message.lower().strip()
    has_yes = any(w in lowered for w in _CONTACT_YES)
    has_no = any(w in lowered for w in _CONTACT_NO)

    matched: dict | None = None
    for client in strategic.list_clients():
        for field in (client.get("company", ""), client.get("name", "")):
            field = (field or "").strip()
            if field and field.lower() in lowered:
                matched = client
                break
        if matched:
            break

    if matched:
        return "linked", matched
    if has_no and not has_yes:
        return "skipped", None
    if has_yes and not matched:
        return "pending", None
    if matched is None and not has_yes and not has_no:
        return "pending", None
    return "skipped", None


# --- Appointment detection (deterministic, no LLM) ---------------------------
_MEETING_WORDS = (
    "afspraak", "meeting", "vergadering", "gesprek", "bellen",
    "call", "termin", "treffen",
)
_VAGUE_TIME_PHRASES = (
    "volgende week", "binnenkort", "snel", "deze week",
    "morgen", "overmorgen",
)
# A concrete clock time: "14:00", "14.00" or "14 uur".
_SPECIFIC_TIME_RE = re.compile(r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s*uur\b", re.IGNORECASE)

# Weekday names (NL / DE / EN) -> Python weekday index (Mon=0 .. Sun=6).
_WEEKDAYS = {
    "maandag": 0, "montag": 0, "monday": 0,
    "dinsdag": 1, "dienstag": 1, "tuesday": 1,
    "woensdag": 2, "mittwoch": 2, "wednesday": 2,
    "donderdag": 3, "donnerstag": 3, "thursday": 3,
    "vrijdag": 4, "freitag": 4, "friday": 4,
    "zaterdag": 5, "samstag": 5, "saturday": 5,
    "zondag": 6, "sonntag": 6, "sunday": 6,
}


def _has_specific_time(message: str) -> bool:
    return bool(_SPECIFIC_TIME_RE.search(message))


def _is_appointment_intent(message: str) -> bool:
    """True when a meeting is mentioned but the time is vague or missing."""
    lowered = message.lower()
    if not any(word in lowered for word in _MEETING_WORDS):
        return False
    # A concrete clock time means it's not vague — let normal routing handle it.
    if _has_specific_time(message):
        return False
    return True


def _resolve_appointment_datetime(message: str) -> tuple[str, str]:
    """Parse a day + time out of ``message`` into ISO 8601 start/end (1h slot)."""
    lowered = message.lower()
    today = date.today()
    target = today

    # Relative days first ("overmorgen" must be checked before "morgen").
    if "overmorgen" in lowered or "übermorgen" in lowered:
        target = today + timedelta(days=2)
    elif "morgen" in lowered:
        target = today + timedelta(days=1)
    elif any(w in lowered for w in ("vandaag", "heute", "today")):
        target = today
    else:
        for name, idx in _WEEKDAYS.items():
            if re.search(rf"\b{name}\b", lowered):
                days_ahead = (idx - today.weekday()) % 7
                if days_ahead == 0:  # same weekday -> use next week
                    days_ahead = 7
                target = today + timedelta(days=days_ahead)
                break

    hour, minute = 9, 0
    hm = re.search(r"\b(\d{1,2})[:.](\d{2})\b", message)
    if hm:
        hour, minute = int(hm.group(1)), int(hm.group(2))
    else:
        uur = re.search(r"\b(\d{1,2})\s*uur\b", lowered)
        if uur:
            hour, minute = int(uur.group(1)), 0

    start = datetime(target.year, target.month, target.day, hour, minute)
    end = start + timedelta(hours=1)
    return start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")


# --- Response post-processing ------------------------------------------------
# Sign-off / signature lines that occasionally leak from the model. These lists
# live ONLY here (post-processing) and must never appear in any agent system
# prompt. Matching is done on the lowercased, stripped start of a line.

# Closing salutations. The moment one of these appears ANYWHERE in the response
# (not just the tail), everything from that line onward is a letter-style
# sign-off block and gets truncated.
_SIGNOFF_PHRASES = (
    "met vriendelijke groet",
    "met hartelijke groet",
    "vriendelijke groeten",
    "liebe grüße",
    "viele grüße",
    "kind regards",
    "met dank",
    "hoogachtend",
    "yours sincerely",
    "yours faithfully",
)

# Signature-remnant prefixes: standalone lines that are leftovers of a signature
# block (name, role, company, contact details, template placeholders). These are
# trimmed from the tail after any sign-off truncation.
_SIGNATURE_PREFIXES = (
    "james",
    "kevin mast",
    "chief operating officer",
    "coo",
    "kai automation systems",
    "kevin@",
    "+43",
    "uw trouwe",
    "[adres]",
    "[telnummer]",
    "[emailadres]",
)

_SIGNOFF_RE = re.compile(
    r"^\s*(?:" + "|".join(re.escape(p) for p in _SIGNOFF_PHRASES) + r")\b[\s,.!:-]*",
    re.IGNORECASE,
)
# A horizontal-rule line (--- / ***) immediately followed by a name.
_RULE_NAME_RE = re.compile(r"^\s*(?:-{3,}|\*{3,})\s*[A-ZÄÖÜ].*$")
# A bare e-mail address on its own line.
_EMAIL_LINE_RE = re.compile(r"^\s*[\w.+-]+@[\w-]+\.[\w.-]+\s*$")


def _is_signature_remnant(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    lowered = stripped.lower()
    if any(lowered.startswith(prefix) for prefix in _SIGNATURE_PREFIXES):
        return True
    if _RULE_NAME_RE.match(stripped):
        return True
    if _EMAIL_LINE_RE.match(stripped):
        return True
    return False


def strip_artifacts(text: str) -> str:
    """Remove e-mail sign-offs / signatures from an agent response.

    Scans the ENTIRE response (not just the tail): as soon as a closing
    salutation is found, the response is truncated at that line. Any leftover
    signature lines at the tail are then trimmed as well.
    """
    if not text:
        return text
    lines = text.split("\n")

    # 1. Truncate at the first sign-off salutation, wherever it appears.
    for i, line in enumerate(lines):
        if _SIGNOFF_RE.match(line):
            lines = lines[:i]
            break

    # 2. Trim trailing signature remnants / blank lines.
    while lines and _is_signature_remnant(lines[-1]):
        lines.pop()

    return "\n".join(lines).rstrip()


def _warm_and_index() -> None:
    """Pre-load the embedding model (slow, once) off the request path, then
    index the knowledge base if any files are present."""
    try:
        if rag.warmup():
            print("[startup] Embedding backend ready.", file=sys.stderr)
        root = config.KNOWLEDGE_ROOT
        if root.exists() and (list(root.rglob("*.md")) or list(root.rglob("*.txt"))):
            result = rag.index_knowledge_base()
            print(f"[startup] Knowledge base indexed: {result}", file=sys.stderr)
    except Exception as exc:
        print(f"[startup] Knowledge warmup/indexing skipped: {exc}", file=sys.stderr)


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    detected = llm_client.get_base_url()
    print(f"[startup] Foundry endpoint: {detected or 'NOT FOUND (will retry on demand)'}", file=sys.stderr)
    try:
        crm_ensure_ready()
        CRMDB.seed_from_clients(strategic.list_clients())
    except Exception as exc:
        print(f"[startup] CRM init/seed skipped: {exc}", file=sys.stderr)
    threading.Thread(target=_warm_and_index, daemon=True).start()
    if _voice_loop is not None and _voice_loop.is_enabled():
        try:
            _voice_loop.start_voice_loop()
        except Exception as exc:
            print(f"[startup] Voice loop failed to start: {exc}", file=sys.stderr)
    else:
        print("[startup] Voice loop not started (disabled or unavailable).", file=sys.stderr)
    yield
    if _voice_loop is not None:
        try:
            _voice_loop.stop_voice_loop()
        except Exception:
            pass
    await llm_client.aclose()


app = FastAPI(title="James", version="3.0.0", lifespan=lifespan)


class ChatRequest(BaseModel):
    message: str
    chat_id: str = "default"
    force_agent: str | None = None
    language: str = "nl"
    is_voice: bool = False


# Headers that force the browser to always re-fetch index.html from disk.
# Without these, FileResponse/StaticFiles let the browser cache the page, so a
# freshly edited UI keeps showing the old version even after a server restart.
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _serve_index() -> Response | JSONResponse:
    """Serve ui/index.html, read FRESH from disk on every request.

    Starlette's FileResponse/StaticFiles stat and cache file content, so a
    replaced index.html is not picked up until the server restarts. Reading the
    bytes directly with open().read() on each call bypasses all server-side
    caching, so edits to the file are reflected immediately without a restart.
    """
    index = UI_DIR / "index.html"
    if index.is_file():
        with open(index, "rb") as fh:
            content = fh.read()
        return Response(content=content, media_type="text/html", headers=_NO_CACHE_HEADERS)
    return JSONResponse({"status": "James 3.0 online", "ui": "missing"})


@app.get("/")
def root():
    return _serve_index()


# Dedicated, no-cache routes for the UI entry point. These are registered before
# the StaticFiles mount at the bottom of the file, so they take priority over it
# and guarantee the browser always receives the current index.html.
@app.get("/ui/")
@app.get("/ui/index.html")
def ui_index():
    return _serve_index()


@app.get("/status")
def status():
    h = llm_client.health()
    vm = psutil.virtual_memory()
    return {
        "james": "online",
        "version": "3.0.0",
        "model": h["model"],
        "foundry_online": h["online"],
        "foundry_url": h["base_url"] or "—",
        "cpu_percent": psutil.cpu_percent(interval=0.1),
        "ram_used_gb": round(vm.used / 1e9, 2),
        "ram_total_gb": round(vm.total / 1e9, 2),
        "ram_percent": vm.percent,
        "rag_available": rag.available(),
    }


@app.get("/agents")
def agents_list():
    return {"agents": list(VALID_AGENTS)}


@app.get("/workspace/status")
def workspace_status():
    """Google Workspace status for the dashboard. Never crashes.

    Note: if configured, fetching events may trigger the one-time OAuth browser
    flow on the very first call (no token yet). All errors degrade to
    ``configured: false`` so the dashboard stays responsive.
    """
    try:
        if not google_workspace.is_configured():
            return {"configured": False, "events": []}
        # Non-interactive gate: a background poll must never open a browser. Until
        # Kevin authorizes once (via a James calendar/mail action), treat as not
        # linked so the panel shows a calm "niet gekoppeld" instead of hanging.
        if not google_workspace.is_authorized():
            return {"configured": False, "events": []}
        events = google_workspace.list_upcoming_events(days_ahead=7, max_results=3)
        return {"configured": True, "events": events}
    except Exception:
        return {"configured": False, "events": []}


# --- Voice interface ---------------------------------------------------------
@app.get("/voice/status")
def voice_status():
    """Current voice-layer state for the UI indicator. Never crashes."""
    if _voice_loop is None:
        return {"enabled": False, "running": False, "available": False, "engine": "none"}
    try:
        status = _voice_loop.voice_status()
        status["available"] = True
        return status
    except Exception:
        return {"enabled": False, "running": False, "available": False, "engine": "none"}


class VoiceToggleIn(BaseModel):
    enabled: bool | None = None


@app.post("/voice/toggle")
def voice_toggle(body: VoiceToggleIn):
    """Enable/disable the voice loop, persist VOICE_ENABLED to .env, (re)start it.

    If ``enabled`` is omitted the current state is flipped. Returns the new
    voice status.
    """
    if _voice_loop is None:
        raise HTTPException(status_code=503, detail="Voice layer niet beschikbaar (dependencies ontbreken).")
    target = body.enabled
    if target is None:
        target = not _voice_loop.is_enabled()
    return _voice_loop.set_voice_enabled(bool(target))


@app.post("/chat")
async def chat(body: ChatRequest):
    today = date.today().isoformat()
    needs_briefing = strategic.get_last_briefing_date() != today
    briefing = ""
    if needs_briefing:
        try:
            briefing = _build_morning_briefing()
            strategic.set_last_briefing_date(today)
        except Exception as exc:
            print(f"[briefing] Failed to build/update briefing: {exc}", file=sys.stderr)
            briefing = ""

    def _prepend(payload: dict) -> dict:
        if briefing and payload.get("response"):
            payload["response"] = briefing + str(payload["response"])
            payload["briefing_included"] = True
        return payload

    # Contact-link follow-up after "Geen klant" or existing-company confirmation.
    contact_candidate = _pending_contact_link.get(body.chat_id)
    if contact_candidate:
        status, matched_client = _resolve_contact_link(body.message)
        if status == "pending":
            return _prepend({
                "agent": "james",
                "response": (
                    f"Bij welke bestaande klant hoort **{contact_candidate}**? "
                    "Noem de bedrijfsnaam."
                ),
                "confirmation_type": "contact_link",
            })
        _pending_contact_link.pop(body.chat_id, None)
        if status == "linked" and matched_client:
            label = matched_client.get("company") or matched_client.get("name")
            strategic.add_contact(
                matched_client.get("id") or label or "",
                contact_candidate,
            )
            base = {
                "agent": "james",
                "response": (
                    f"Genoteerd — **{contact_candidate}** staat nu bij **{label}** "
                    "als contactpersoon."
                ),
                "contact_linked": True,
            }
        else:
            base = {
                "agent": "james",
                "response": f"Oké, **{contact_candidate}** koppel ik niet aan een klant.",
                "contact_linked": False,
            }
        replay = await _replay_pending_message(body.chat_id, body.language)
        if replay:
            return _prepend(_append_replay(base, replay))
        memory.add_message("james", "user", body.message, body.chat_id)
        memory.add_message("james", "assistant", base.get("response", ""), body.chat_id)
        return _prepend(base)

    # A new-client prompt deferred from a previous calendar confirmation fires
    # FIRST on the next turn (so it never shares a response with the event).
    deferred = _pending_new_client_prompt.pop(body.chat_id, None)
    if deferred and _is_unknown_client(deferred):
        return _prepend(_new_client_prompt(deferred))

    # --- Appointment flow (deterministic, no LLM) ----------------------------
    # Checked BEFORE new-client detection: a meeting mention must not be hijacked
    # by a "new client?" prompt for the counterparty. The event is created first;
    # any new-client question is deferred to the next turn (see below).
    #
    # 1. A pending appointment + a concrete time in this reply is created
    #    DIRECTLY via the Google Workspace connector. The LLM tool loop is
    #    bypassed here because qwen2.5-7b cannot reliably emit <<TOOL:>> markers
    #    for structured API calls; the data (counterparty + ISO start/end) is
    #    already fully parsed, so no model reasoning is needed.
    pending = _pending_appointments.get(body.chat_id)
    if pending and _has_specific_time(body.message):
        iso_start, iso_end = _resolve_appointment_datetime(body.message)
        counterparty = pending.get("counterparty") or "onbekend"
        _pending_appointments.pop(body.chat_id, None)

        try:
            result = google_workspace.create_calendar_event(
                summary=f"Afspraak met {counterparty}",
                start_datetime=iso_start,
                end_datetime=iso_end,
            )
        except google_workspace.GoogleWorkspaceNotConfigured as exc:
            return _prepend({"agent": "james", "response": f"Fout: {exc}", "event_created": False})

        if not result.get("created"):
            return _prepend({
                "agent": "james",
                "response": (
                    f"Het aanmaken van de afspraak met **{counterparty}** is mislukt: "
                    f"{result.get('error', 'onbekende fout')}"
                ),
                "event_created": False,
            })

        readable = _format_appointment_readable(iso_start, iso_end)
        event_url = result.get("event_url", "")
        response_text = f"✓ Afspraak met **{counterparty}** aangemaakt — {readable}."
        if event_url:
            response_text += f" [Open in agenda]({event_url})"

        # If the counterparty is not yet a known client, defer the new-client
        # prompt to the NEXT turn (kept separate from this confirmation).
        if _is_unknown_client(counterparty):
            _pending_new_client_prompt[body.chat_id] = counterparty

        memory.add_message("james", "user", body.message, body.chat_id)
        memory.add_message("james", "assistant", response_text, body.chat_id)
        return _prepend({
            "agent": "james",
            "response": response_text,
            "event_created": True,
            "event_url": event_url,
        })

    # 2. A vague/missing-time meeting mention parks the counterparty and asks
    #    for a precise day + time.
    elif _is_appointment_intent(body.message):
        names = client_manager.extract_candidate_names(body.message)
        counterparty = names[0] if names else ""
        _pending_appointments[body.chat_id] = {"counterparty": counterparty}
        return _prepend({
            "agent": "james",
            "response": "Met wie is de afspraak en wanneer precies — dag en tijdstip?",
            "confirmation_type": "appointment_details",
        })

    # Deterministic new-client detection BEFORE routing (no LLM call).
    candidate = client_manager.detect_new_client(body.message, strategic, _dismissed_clients)
    if candidate:
        _pending_original_message[body.chat_id] = body.message
        return _prepend(_new_client_prompt(candidate))

    return _prepend(await _process_chat_message(
        body.message, body.chat_id, body.force_agent, body.language, body.is_voice
    ))


# --- CRM ---------------------------------------------------------------------
@app.get("/crm/summary")
def crm_summary():
    try:
        crm_ensure_ready()
        return {
            "open_follow_ups": CRMDB.open_follow_up_count(),
            "urgent": CRMDB.urgent_follow_ups(limit=3),
        }
    except Exception:
        return {"open_follow_ups": 0, "urgent": []}


# --- Tool confirmation -------------------------------------------------------
class ToolConfirmIn(BaseModel):
    pending_tool: dict | None = None
    decision: str  # confirm | cancel
    chat_id: str = "default"


@app.post("/tool/confirm")
def tool_confirm(body: ToolConfirmIn):
    """Execute (or cancel) a write tool James proposed. No LLM call here —
    this only runs the already-approved write_file/append_file action."""
    if body.decision == "cancel":
        return {"agent": "james", "response": "Oké, ik heb de schrijfactie geannuleerd."}

    pending = body.pending_tool or {}
    name = pending.get("name")
    args = pending.get("args", {}) or {}

    if name not in ("write_file", "append_file", "send_email"):
        return {
            "agent": "james",
            "response": "Fout: onbekende of niet-toegestane actie.",
            "tool_executed": False,
        }

    if name == "send_email":
        try:
            result = google_workspace.send_email(
                to=args.get("to", ""),
                subject=args.get("subject", ""),
                body=args.get("body", ""),
                cc=args.get("cc", ""),
            )
        except google_workspace.GoogleWorkspaceNotConfigured as exc:
            return {"agent": "james", "response": f"Fout: {exc}", "tool_executed": False}
        if result.get("sent"):
            return {
                "agent": "james",
                "response": f"✓ Email verstuurd aan {args.get('to', '')}.",
                "tool_executed": True,
                "tool_name": name,
            }
        return {
            "agent": "james",
            "response": f"Fout bij versturen: {result.get('error', 'onbekende fout')}",
            "tool_executed": False,
        }

    path = args.get("path", "")
    content = args.get("content", "") or ""
    try:
        if name == "write_file":
            saved_path = system_tools.write_file(path, content)
        else:
            saved_path = system_tools.append_file(path, content)
        return {
            "agent": "james",
            "response": f"✓ Bestand opgeslagen: {saved_path}",
            "tool_executed": True,
            "tool_name": name,
        }
    except system_tools.ToolError as exc:
        return {"agent": "james", "response": f"Fout: {exc}", "tool_executed": False}


# --- Accounting --------------------------------------------------------------
@app.get("/accounting/recent")
def accounting_recent(limit: int = 10):
    db = AccountingDB()
    return {"transactions": db.get_transactions()[:limit]}


@app.get("/accounting/summary")
def accounting_summary(start_date: str | None = None, end_date: str | None = None):
    db = AccountingDB()
    start = start_date or date.today().replace(day=1).isoformat()
    end = end_date or date.today().isoformat()
    summary = db.get_summary(start, end)
    summary["ytd_income"] = db.year_to_date_income(date.today().year)
    summary["vat_threshold"] = config.COMPANY["vat_threshold_eur"]
    return summary


@app.get("/accounting/download/{filename}")
def download_export(filename: str):
    filepath = EXPORTS_DIR / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Bestand niet gevonden")
    media_type = (
        "application/pdf"
        if filename.endswith(".pdf")
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return FileResponse(path=str(filepath), filename=filename, media_type=media_type)


_INVOICE_EXTRACT_SYSTEM = (
    "You are a data extractor. Extract fields from invoice/receipt OCR text. "
    "Respond ONLY with valid JSON, no other text. "
    "Keys: date (YYYY-MM-DD or null), amount (float or null), "
    "counterparty (string or null), type (income or expense), "
    "category (string or null), description (string or null)"
)

_INVOICE_REQUIRED = ("date", "amount", "counterparty", "type", "category", "description")


def _ocr_invoice_bytes(raw: bytes, filename: str, content_type: str) -> tuple[str, str | None]:
    """Run Tesseract OCR over image or PDF bytes. Returns (text, error)."""
    import pytesseract
    from PIL import Image
    from pytesseract import Output

    pytesseract.pytesseract.tesseract_cmd = str(config.TESSERACT_PATH)
    lang = "deu+eng+nld"
    is_pdf = filename.lower().endswith(".pdf") or "pdf" in (content_type or "")

    if is_pdf:
        try:
            from pdf2image import convert_from_bytes
        except ImportError:
            return "", (
                "PDF-verwerking is niet beschikbaar (pdf2image/poppler ontbreekt). "
                "Upload een JPEG- of PNG-afbeelding van het document."
            )
        pages = convert_from_bytes(raw)
        texts = [
            pytesseract.image_to_string(page, lang=lang, output_type=Output.STRING)
            for page in pages
        ]
        return "\n\n".join(texts).strip(), None

    image = Image.open(io.BytesIO(raw))
    text = pytesseract.image_to_string(image, lang=lang, output_type=Output.STRING)
    return text.strip(), None


@app.post("/accounting/invoice")
async def accounting_invoice(
    file: UploadFile = File(...),
    counterparty_hint: str = Form(""),
):
    raw = await file.read()
    original_filename = file.filename or "document"

    # 1. OCR ------------------------------------------------------------------
    try:
        ocr_text, ocr_error = _ocr_invoice_bytes(raw, original_filename, file.content_type or "")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"OCR mislukt: {exc}")
    if ocr_error:
        return {
            "agent": "accounting",
            "response": ocr_error,
            "transaction_saved": False,
            "transaction_id": None,
            "file_saved_to": None,
            "extracted_data": {},
            "ocr_confidence": "low",
        }

    # 2. LLM extraction (direct, NOT through the accounting agent) -------------
    extraction = await llm_client.chat_complete(
        [{"role": "user", "content": ocr_text[:2000]}],
        _INVOICE_EXTRACT_SYSTEM,
        temperature=0.1,
    )

    # 3. Parse JSON -----------------------------------------------------------
    extracted: dict | None = None
    try:
        match = re.search(r"\{.*\}", extraction, re.DOTALL)
        extracted = json.loads(match.group(0) if match else extraction)
        if not isinstance(extracted, dict):
            extracted = None
    except (json.JSONDecodeError, AttributeError, TypeError):
        extracted = None

    if extracted is None:
        return {
            "agent": "accounting",
            "response": (
                "Ik kon de gegevens niet automatisch uit dit document lezen. "
                "Hieronder de ruwe OCR-tekst — voer de transactie handmatig in via de chat:\n\n"
                f"{ocr_text}"
            ),
            "transaction_saved": False,
            "transaction_id": None,
            "file_saved_to": None,
            "extracted_data": {"raw_ocr_text": ocr_text},
            "ocr_confidence": "low",
        }

    # Track which required fields the model could not read.
    null_fields = [k for k in _INVOICE_REQUIRED if not extracted.get(k)]

    tx_type = extracted.get("type")
    tx_type = tx_type if tx_type in ("income", "expense") else "expense"

    counterparty = extracted.get("counterparty") or ""
    if not counterparty and counterparty_hint.strip():
        counterparty = counterparty_hint.strip()
        if "counterparty" in null_fields:
            null_fields.remove("counterparty")

    # 4. Build the Boekhouding file path --------------------------------------
    raw_date = extracted.get("date")
    try:
        tx_date = date.fromisoformat(str(raw_date)[:10]) if raw_date else date.today()
    except ValueError:
        tx_date = date.today()

    flow_folder = "inkomsten" if tx_type == "income" else "uitgaven"
    safe_counterparty = client_manager.sanitize_folder_name(counterparty or "Onbekend")
    dest_dir = (
        config.BOEKHOUDING_ROOT
        / f"{tx_date.year:04d}"
        / f"{tx_date.month:02d}"
        / flow_folder
        / safe_counterparty
    )
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / original_filename

    # 5. Save the uploaded file -----------------------------------------------
    with dest_path.open("wb") as fh:
        fh.write(raw)

    try:
        relative_path = str(dest_path.relative_to(config.BOEKHOUDING_ROOT))
    except ValueError:
        relative_path = str(dest_path)

    # 6. Save the transaction (fill required NOT NULL columns with fallbacks) --
    default_category = "Sonstige Einnahmen" if tx_type == "income" else "Sonstige Betriebsausgaben"
    try:
        amount = float(extracted.get("amount")) if extracted.get("amount") is not None else 0.0
    except (TypeError, ValueError):
        amount = 0.0

    transaction_id = None
    try:
        transaction_id = AccountingDB().save_transaction(
            date=tx_date.isoformat(),
            type=tx_type,
            category=extracted.get("category") or default_category,
            description=extracted.get("description") or f"Factuur: {original_filename}",
            amount=amount,
            counterparty=counterparty or None,
            file_path=relative_path,
        )
    except Exception as exc:
        print(f"[invoice] Failed to save transaction: {exc}", file=sys.stderr)

    # 7. Build the response ---------------------------------------------------
    ocr_confidence = "low" if null_fields else "ok"
    response_text = "Factuur verwerkt en opgeslagen."
    if ocr_confidence == "low":
        response_text += (
            f"\n\n⚠️ Sommige velden konden niet automatisch worden gelezen: "
            f"{', '.join(null_fields)}. Controleer de transactie via de boekhouding."
        )

    return {
        "agent": "accounting",
        "response": response_text,
        "transaction_saved": transaction_id is not None,
        "transaction_id": transaction_id,
        "file_saved_to": str(dest_path),
        "extracted_data": extracted,
        "ocr_confidence": ocr_confidence,
    }


# --- OCR ---------------------------------------------------------------------
@app.post("/ocr")
async def ocr(file: UploadFile = File(...), lang: str = Form("deu+eng+nld")):
    try:
        import io

        import pytesseract
        from PIL import Image

        pytesseract.pytesseract.tesseract_cmd = str(config.TESSERACT_PATH)
        image = Image.open(io.BytesIO(await file.read()))
        text = pytesseract.image_to_string(image, lang=lang)
        return {"filename": file.filename, "text": text.strip()}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"OCR mislukt: {exc}")


# --- Communication management ------------------------------------------------
_COMM_ANALYSIS_SYSTEM = (
    "Je analyseert zakelijke correspondentie (brieven, officiële berichten, facturen, "
    "overheids- en kamer-van-koophandel-post) voor KAI Automation Systems. Je leest de "
    "OCR-tekst van één document en bepaalt wat het is, wie het stuurde en of Kevin actie "
    "moet ondernemen. "
    "Antwoord UITSLUITEND met geldige JSON, zonder enige andere tekst, zonder code fences. "
    "Gebruik exact deze sleutels:\n"
    "- afzender: string of null — de organisatie/afzender (bv. 'WKO', 'Finanzamt').\n"
    "- samenvatting: string — 2 tot 3 zinnen in het Nederlands.\n"
    "- actie_vereist: boolean — moet Kevin iets doen?\n"
    "- actie_omschrijving: string of null — wat Kevin concreet moet doen.\n"
    "- actie_deadline: string in YYYY-MM-DD of null — uiterste datum, null als er geen is."
)


def _comm_analysis_prompt(ocr_text: str, afzender_hint: str) -> str:
    hint = ""
    if afzender_hint.strip():
        hint = f"Mogelijke afzender (hint van Kevin): {afzender_hint.strip()}\n\n"
    return f"{hint}OCR-tekst van het document:\n\n{ocr_text[:2500]}"


def _comm_clean_optional(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in ("null", "none", "geen", "n/a", "nvt"):
        return None
    return s


def _comm_normalize_deadline(raw) -> str | None:
    cleaned = _comm_clean_optional(raw)
    if cleaned is None:
        return None
    try:
        return date.fromisoformat(cleaned[:10]).isoformat()
    except ValueError:
        return None


def _comm_format_date_nl(iso: str | None) -> str:
    try:
        d = date.fromisoformat(str(iso)[:10])
    except (ValueError, TypeError):
        return str(iso or "")
    return f"{d.day} {_NL_MONTHS[d.month - 1]} {d.year}"


def _comm_month_label_nl(iso: str | None) -> str:
    try:
        d = date.fromisoformat(str(iso)[:10])
    except (ValueError, TypeError):
        return ""
    return f"{_NL_MONTHS[d.month - 1]} {d.year}"


def _build_comm_intake_response(entry: dict, dest_dir: Path) -> str:
    lines = ["📄 Document ontvangen", ""]
    lines.append(f"Afzender: {entry.get('afzender') or 'onbekend'}")
    samenvatting = (entry.get("james_samenvatting") or "").strip()
    if samenvatting:
        lines.append(f"Samenvatting: {samenvatting}")
    lines.append(f"Actie vereist: {'ja' if entry.get('actie_vereist') else 'nee'}")
    actie = (entry.get("actie_omschrijving") or "").strip()
    if entry.get("actie_vereist") and actie:
        lines.append(f"Actie: {actie}")
    if entry.get("actie_deadline"):
        lines.append(f"Deadline: {_comm_format_date_nl(entry.get('actie_deadline'))}")
    lines.append(f"Opgeslagen in: {dest_dir}\\")
    return "\n".join(lines)


@app.post("/communication/upload")
async def communication_upload(
    file: UploadFile = File(...),
    afzender_hint: str = Form(""),
):
    """Intake a communication document: OCR -> LLM analysis -> store -> register."""
    raw = await file.read()
    original_filename = file.filename or "document"

    # 1. OCR (reuses the same Tesseract path as accounting invoices) -----------
    try:
        ocr_text, ocr_error = _ocr_invoice_bytes(raw, original_filename, file.content_type or "")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"OCR mislukt: {exc}")
    if ocr_error:
        return {
            "agent": "james",
            "response": ocr_error,
            "register_entry": None,
            "file_saved_to": None,
        }

    # 2. LLM analysis ----------------------------------------------------------
    analysis_raw = await llm_client.chat_complete(
        [{"role": "user", "content": _comm_analysis_prompt(ocr_text, afzender_hint)}],
        _COMM_ANALYSIS_SYSTEM,
        temperature=0.2,
    )
    analysis = _extract_json(analysis_raw) or {}

    # 3. Determine afzender ----------------------------------------------------
    afzender = (_comm_clean_optional(analysis.get("afzender")) or afzender_hint.strip())
    if not afzender:
        return {
            "agent": "james",
            "response": (
                "📄 Document ontvangen, maar ik kon de afzender niet automatisch bepalen.\n\n"
                "Van wie is dit document? Upload het opnieuw met de afzender erbij, dan sla ik "
                "het meteen op."
            ),
            "register_entry": None,
            "file_saved_to": None,
            "needs_afzender": True,
        }

    # 4. Save the file in Communicatie/{Afzender}/pending/{YYYY-MM}/ -----------
    today = date.today()
    received_month = f"{today.year:04d}-{today.month:02d}"
    afzender_folder = client_manager.sanitize_folder_name(afzender)
    dest_dir = config.COMMUNICATIE_ROOT / afzender_folder / "pending" / received_month
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / original_filename
        with dest_path.open("wb") as fh:
            fh.write(raw)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Opslaan mislukt: {exc}")

    relative_path = f"{afzender_folder}/pending/{received_month}/{original_filename}"

    # 5. Create the register entry --------------------------------------------
    entry = comm_register.add_entry(
        afzender=afzender,
        bestanden=[relative_path],
        map_pad=str(dest_dir),
        james_samenvatting=_comm_clean_optional(analysis.get("samenvatting")) or "",
        actie_vereist=bool(analysis.get("actie_vereist")),
        actie_omschrijving=_comm_clean_optional(analysis.get("actie_omschrijving")),
        actie_deadline=_comm_normalize_deadline(analysis.get("actie_deadline")),
        ontvangen=today.isoformat(),
    )

    # 6. Respond with a structured summary ------------------------------------
    return {
        "agent": "james",
        "response": _build_comm_intake_response(entry, dest_dir),
        "register_entry": {
            "id": entry["id"],
            "status": entry["status"],
            "actie_vereist": entry["actie_vereist"],
            "actie_deadline": entry["actie_deadline"],
        },
        "file_saved_to": str(dest_path),
    }


class CommResolveIn(BaseModel):
    entry_id: str | None = None
    afzender: str | None = None
    period: str | None = None


@app.post("/communication/resolve")
def communication_resolve(body: CommResolveIn):
    """Mark a communication item resolved by entry_id or fuzzy (afzender + period)."""
    entry_id = (body.entry_id or "").strip() or None

    if entry_id is None:
        afzender = (body.afzender or "").strip()
        if not afzender:
            raise HTTPException(
                status_code=400,
                detail="Geef een entry_id, of een afzender (optioneel met period).",
            )
        matches = comm_register.find_pending_matches(afzender, body.period)
        if not matches:
            return {
                "agent": "james",
                "response": (
                    f"Ik vond geen openstaande communicatie van **{afzender}**"
                    + (f" voor {body.period}" if body.period else "")
                    + "."
                ),
                "resolved": False,
            }
        if len(matches) > 1:
            return {
                "agent": "james",
                "response": (
                    f"Ik vond {len(matches)} openstaande items van **{afzender}**. "
                    "Welke bedoel je? Noem de periode of het entry_id."
                ),
                "resolved": False,
                "candidates": [
                    {
                        "id": m["id"],
                        "afzender": m.get("afzender"),
                        "ontvangen": m.get("ontvangen"),
                        "james_samenvatting": m.get("james_samenvatting"),
                    }
                    for m in matches
                ],
            }
        entry_id = matches[0]["id"]
    elif comm_register.get_by_id(entry_id) is None:
        raise HTTPException(status_code=404, detail=f"Geen item gevonden met id {entry_id}.")

    updated = comm_register.resolve(entry_id)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Geen item gevonden met id {entry_id}.")

    month_label = _comm_month_label_nl(updated.get("ontvangen"))
    confirmation = f"✓ {updated.get('afzender')}"
    if month_label:
        confirmation += f" {month_label}"
    confirmation += " gemarkeerd als voldaan."

    return {
        "agent": "james",
        "response": confirmation,
        "entry_id": updated["id"],
        "status": updated["status"],
        "opgelost_op": updated["opgelost_op"],
        "resolved": True,
    }


@app.get("/communication/pending")
def communication_pending(deadline_within_days: int | None = None):
    """List all pending communication items, optionally filtered by deadline."""
    items = comm_register.pending_items(deadline_within_days)
    return {"pending": items, "count": len(items)}


# --- Strategic memory --------------------------------------------------------
@app.get("/strategic")
def strategic_state():
    return strategic.state()


class ActionIn(BaseModel):
    description: str
    owner: str = "Kevin"
    due: str = ""
    priority: str = "normal"


@app.post("/strategic/action")
def add_action(body: ActionIn):
    return strategic.add_action(body.description, body.owner, body.due, body.priority)


@app.post("/strategic/action/{action_id}/done")
def complete_action(action_id: str):
    return {"updated": strategic.complete_action(action_id)}


class ClientIn(BaseModel):
    name: str
    company: str = ""
    email: str = ""
    segment: str = ""
    notes: str = ""


@app.post("/strategic/client")
def add_client(body: ClientIn):
    return strategic.add_client(**body.model_dump())


class ClientConfirmIn(BaseModel):
    client_name: str
    type: str  # zakelijk | particulier | skip
    company: str = ""
    email: str = ""
    language: str = "de"
    chat_id: str = "default"


@app.post("/client/confirm")
async def client_confirm(body: ClientConfirmIn):
    name = body.client_name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="client_name ontbreekt")

    if body.type == "skip":
        _dismissed_clients.add(name.lower())
        _pending_contact_link[body.chat_id] = name
        return {
            "created": False,
            "skipped": True,
            "client_name": name,
            "agent": "james",
            "response": (
                f"Begrepen — ik beschouw **{name}** niet als klant.\n\n"
                f"Is **{name}** een contactpersoon bij een bestaande klant?"
            ),
            "confirmation_type": "contact_link",
        }

    if body.type not in ("zakelijk", "particulier"):
        raise HTTPException(status_code=400, detail="type moet zakelijk, particulier of skip zijn")

    company = body.company.strip()
    existing = strategic.get_client_by_name(company) if company else None
    if existing:
        label = existing.get("company") or existing.get("name")
        _pending_contact_link[body.chat_id] = name
        return {
            "created": False,
            "existing_client": True,
            "client_name": name,
            "agent": "james",
            "response": (
                f"**{label}** ken ik al als klant. "
                f"Is **{name}** een contactpersoon bij **{label}**?"
            ),
            "confirmation_type": "contact_link",
        }

    folder = client_manager.create_client_folder(
        name=name,
        segment=body.type,
        company=company,
        email=body.email,
        language=body.language,
    )
    segment_label = {"zakelijk": "B2B", "particulier": "B2C"}[body.type]
    client = strategic.add_client(
        name=name,
        company=company,
        email=body.email,
        segment=segment_label,
        notes=f"Aangemaakt via James ({body.type}). Voorkeurstaal: {body.language}.",
    )

    def _run_research() -> None:
        asyncio.run(client_manager.research_new_client(name, company, folder["folder_path"]))

    threading.Thread(target=_run_research, daemon=True).start()

    result = {
        "created": True,
        "client_name": name,
        "segment": body.type,
        "folder_path": folder["folder_path"],
        "client": client,
        "agent": "james",
        "response": (
            f"Klant **{name}** is aangemaakt ({segment_label}). "
            f"De mapstructuur staat klaar in:\n`{folder['folder_path']}`"
        ),
    }
    replay = await _replay_pending_message(body.chat_id, body.language)
    if replay:
        result = _append_replay(result, replay)
    return result


# --- Knowledge / RAG ---------------------------------------------------------
class SearchIn(BaseModel):
    query: str
    collection: str = "knowledge"
    k: int = 4


@app.post("/knowledge/search")
def knowledge_search(body: SearchIn):
    return {"results": rag.search(body.collection, body.query, body.k)}


@app.post("/knowledge/reindex")
def knowledge_reindex():
    return rag.index_knowledge_base()


# --- Document generation -----------------------------------------------------
class DocumentIn(BaseModel):
    doc_type: str
    client_name: str
    context: dict = {}
    language: str = "de"


@app.post("/document/generate")
def document_generate(body: DocumentIn):
    try:
        result = document_engine.generate_document(
            doc_type=body.doc_type,
            client_name=body.client_name,
            context=body.context,
            language=body.language,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Documentgeneratie mislukt: {exc}")
    return {
        "file_path": result["file_path"],
        "download_url": result["download_url"],
        "filename": result["filename"],
        "doc_type": body.doc_type,
        "client_name": body.client_name,
    }


@app.get("/document/download/{filename}")
def document_download(filename: str):
    filepath = EXPORTS_DIR / filename
    if not filepath.exists():
        raise HTTPException(status_code=404, detail="Document niet gevonden.")
    media_type = (
        "application/pdf"
        if filename.endswith(".pdf")
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    return FileResponse(path=str(filepath), filename=filename, media_type=media_type)


# Serve any additional UI assets (offline only).
if UI_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(UI_DIR), html=True), name="ui")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=config.JAMES_PORT)
