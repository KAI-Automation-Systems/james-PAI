# James 3.2 — Product Scope

## What James Is

James is a **locally-hosted AI Chief Operating Officer** for a solo AI consultancy. James manages day-to-day business operations autonomously — accounting, client management, document generation, calendar, communications — with Kevin as the only human in the loop.

James is not a generic chatbot. It is a purpose-built operational system with specialist agents, deterministic routing, persistent memory, sandboxed tool execution, voice interface, and an internal CRM. Every conversation is scoped to KAI Automation Systems' business context.

---

## Live Demo Purpose

James simultaneously serves as a **proof-of-concept** for KAI Automation Systems clients. On a live sales call, Kevin demonstrates James running entirely on his laptop — NPU-accelerated inference, local memory, GDPR-compliant architecture, voice interaction. Every feature demonstrated is a real operational capability Kevin uses daily, not a staged demo environment.

This dual role shapes design decisions: features must be reliable enough for daily use and impressive enough for client presentations.

---

## Implemented Features (v3.2, May 2026)

### Multi-agent architecture with intelligent routing

- Seven specialist agents (accounting, legal, sales, marketing, onboarding, research) plus James orchestrator.
- Deterministic keyword routing with word-boundary regex and priority rules.
- Pre-routing for client detection and appointment scheduling (no LLM).
- Per-agent conversation history in SQLite.
- Shared James identity and strategic memory across all agents.

### Accounting

- Income/expense logging via natural language chat (`<<SAVE:{…}>>` markers).
- OCR invoice processing (`POST /accounting/invoice`) — Tesseract + LLM field extraction.
- Automatic file storage in `Boekhouding/{year}/{month}/{inkomsten|uitgaven}/{counterparty}/`.
- PDF and Excel report generation (`<<EXPORT:{…}>>` markers).
- Dashboard panel with recent transactions and monthly summary.

### Austrian Kleinunternehmer compliance

- No VAT on invoices (§6 Abs. 1 Z 27 UStG).
- €55,000 gross/year threshold tracking.
- YTD income warning after each income save (⚠️ at €45k, 🚨 above €50k).
- Kleinunternehmer footer on all generated business documents.

### Client management

- Deterministic new-client detection (no LLM) with confirmation UI.
- Folder structure provisioning under `Administration/Clients/Kunden/`.
- Subfolders: Communicatie, Project, Rechnungen, Verträge, Offertes, Onboarding, Rapportages.
- Client profile JSON per folder (`client_profile.json` — includes `language` field).
- Strategic memory integration (`strategic.json`).
- Automatic company research on new client onboarding (LLM analysis → `bedrijfsanalyse.md` → RAG indexed → language detection for documents).

### Document generation

- Templates: Rechnung, Angebot, Werkvertrag, Email draft.
- Generated via `POST /document/generate` or legal agent `<<GENDOC:{…}>>` marker.
- Saved to client folder + downloadable from `exports/`.
- Default language: German (`de`); per-client override via `client_profile.json` → `language` (`de`/`nl`/`en`).
- Formats: DOCX (primary), PDF where applicable.

### Knowledge base RAG

- Local ChromaDB with `all-MiniLM-L6-v2` embeddings (fully offline).
- Per-agent collections for domain-scoped retrieval.
- Automatic indexing of `Knowledge/` on startup.
- Manual re-index via `POST /knowledge/reindex`.
- Graceful degradation if vector stack unavailable.

### Tool execution loop

- James orchestrator only — sub-agents are pure LLM.
- Read tools execute inline (max 3 iterations per request).
- Write tools (`write_file`, `append_file`, `send_email`) require explicit Kevin approval.
- Sandboxed to project and business folders; no delete operations.

### Google Workspace integration

- Single OAuth 2.0 flow for Calendar, Gmail, Drive.
- Tools: create calendar events, list upcoming events, send email (with confirmation), create drafts, list recent emails, upload to Drive.
- Dashboard workspace status panel with upcoming events.
- Non-interactive auth for background polls.

### Appointment scheduling flow

- Detect meeting intent without concrete time → ask for day + time.
- Pending appointment state per chat session.
- Next reply with time → auto-create Google Calendar event via James tool loop.

### Communication management system

- Designed folder structure and register schema under `C:\KAI Automation Systems\Communicatie\`.
- Intake flow: upload → OCR/analysis → pending storage → register entry.
- Resolution flow: Kevin marks voldaan → files moved, register updated.
- Proactive deadline surfacing (within 7 days).
- **API endpoints planned** — design complete, implementation in progress.

### Offline web UI with COO dashboard

- Single `ui/index.html` — no CDN, no external fonts.
- Chat interface with agent context badges and confirmation buttons.
- Right panel: system status (Foundry, RAM, RAG), accounting summary, clients, agenda.
- Language selector (NL / EN / DE).
- File upload for invoice OCR.

### Startup automation

- `Start James.bat` — admin elevation, Foundry launch, 12s wait, API start, browser open.
- Auto-port detection on every James start (never hardcoded).

---

## Planned / In Progress

| Feature | Status |
|---------|--------|
| Voice interface — STT (Whisper) + TTS (Chatterbox/pyttsx3) | **In planning — next build session** |
| Internal CRM module | **In planning — next build session** |
| Proactive morning briefing | **In planning — next build session** |
| Test 5 — Invoice upload via 📎 | Implemented, not yet tested |
| Communication management API endpoints | Spec complete; `POST /communication/upload`, `/resolve`, `GET /pending` planned |
| RAG re-indexing after knowledge base rebuild | Manual endpoint exists; automatic watch/re-index planned |
| Proactive alerts (deadline notifications, agenda reminders) | Design documented; tied to CRM + communication management |
| Dedicated `GET /calendar/upcoming` endpoint | Events currently via `/workspace/status`; dedicated endpoint planned |
| Gmail live test | Implemented, not yet end-to-end tested |
| Drive upload live test | Implemented, not yet end-to-end tested |
| Voice hotword detection ("Hey James") | Future — after voice pipeline stable |
| Demo script for live client presentation | Not started |
| Knowledge base rebuild after disk wipe | Documents to be added to `C:\KAI Automation Systems\Knowledge\` |

---

## Voice Interface (Planned)

### Goal

Kevin can speak to James and James responds with a natural voice, while simultaneously executing tools (accounting saves, document generation, calendar events).

### Architecture

```
Microphone → faster-whisper (STT, local) → text → James pipeline → response text
                                                                          │
                                                              Chatterbox TTS or pyttsx3 → speaker
```

- **STT:** `faster-whisper` with `large-v3-turbo` model — accurate, open source, offline. Expected latency on Snapdragon X ARM: 1–3s per utterance.
- **TTS:** `Chatterbox TTS` (Resemble AI, open source) for natural-sounding output. Fallback: `pyttsx3` (zero latency, less natural).
- **Integration:** voice layer wraps the existing chat pipeline — same routing, same agents, same tool loop. Voice is an input/output layer, not a separate agent.
- **UI toggle:** voice mode toggle in `ui/index.html`; WebSocket or polling for audio stream.
- **Constraint:** qwen2.5-7b response must be complete before TTS starts (streaming TTS sentence-by-sentence is a future optimization).

### Files

- `voice/stt.py` — placeholder exists, implementation pending
- `voice/tts.py` — placeholder exists, implementation pending
- New: `voice/voice_loop.py` — orchestrates mic → STT → pipeline → TTS cycle

---

## CRM Module (Planned)

### Goal

Every person, company, or relationship mentioned in conversation is stored in James' internal CRM. James tracks follow-up obligations, surfaces reminders, and maintains a full interaction history — without Kevin having to manage it manually.

### What James stores per contact

- Name, company, role/function
- Contact details (email, phone, website — if provided)
- Relationship type: prospect / client / partner / supplier / other
- Interaction log: date, channel, summary of what was discussed
- Follow-up: date, what to do, whether it was done
- Notes: freeform context James accumulates over time
- Source: how the contact entered the CRM (new client flow, mentioned in chat, imported)

### Proactive behavior

- On startup (morning briefing): James surfaces follow-ups due today or overdue.
- During conversation: if Kevin mentions a contact with an open follow-up, James flags it inline ("Trouwens — je had Sabine Zöller deze week nog moeten opvolgen").
- On request: "James, wie moet ik nog opvolgen?" → full list, sorted by urgency.

### CRM storage

- SQLite: `memory/db/crm.db`
- Tables: `contacts`, `companies`, `interactions`, `follow_ups`
- No external CRM sync — fully local, fully offline.

### Integration points

- `client_manager.py` — existing clients automatically seeded into CRM on startup.
- `strategic.json` — CRM follow-ups with approaching deadlines mirrored as `open_actions`.
- New agent route: `crm` — handles queries like "sla op dat ik Werenfried heb gebeld", "wie is mijn contact bij Gebirgswild?", "plan een follow-up voor Sabine over 7 dagen".
- Dashboard panel: CRM summary (open follow-ups, recent interactions).

### Files

- New: `memory/crm.py` — CRM database layer (CRUD operations)
- New: `agents/crm.py` — CRM agent (NL → structured CRM operations via markers)
- Update: `api/router.py` — CRM routing keywords
- Update: `api/main.py` — CRM agent handler, morning briefing hook
- Update: `ui/index.html` — CRM panel in dashboard

---

## Proactive Morning Briefing (Planned)

On first interaction after startup, James delivers a structured briefing without being asked:

```
Goedemorgen Kevin.

📅 Vandaag: 2 afspraken (10:00 Sabine Zöller, 14:00 vrij)
💰 Deze maand: €3.240 inkomsten, €890 uitgaven
🔔 Follow-ups: Werenfried Pfefferkorn (overdue 2 dagen), Sabine Zöller (vandaag)
⚠️  Openstaande communicatie: WKO deadline 31 mei (over 3 dagen)
```

Triggered once per James session (flag in `strategic.json`: `last_briefing_date`). Not repeated mid-session.

---

## Architectural Decisions & Lessons Learned

These are hard-won lessons from building and operating James on Snapdragon X ARM hardware with a 7B NPU model.

### 1. Foundry dynamic port — always detect via psutil, never hardcode

Foundry Local binds a new TCP port on every start. Hardcoding caused silent failures after reboot. James scans process names and listening ports, probes `/v1/models`, and persists the URL to `.env`. Detection retries once on chat failure.

### 2. System prompt hygiene — forbidden output patterns must NEVER appear in prompts

The model learned to emit email-style sign-offs (`Met vriendelijke groet, James`) when those phrases appeared anywhere in its context. Sign-off and signature phrase lists live exclusively in `strip_artifacts()` post-processing. They must never be mentioned in system prompts — not even as "do not do this" instructions.

### 3. Routing — word-boundary regex only; substring matching causes false routes

Early routing used bare `keyword in text`, which matched substrings inside unrelated words. Single-word keywords now use `\bkeyword\b`. Multi-word phrases (e.g. `nieuwe klant`) still use substring match.

### 4. Client detection — deterministic code, never LLM

LLM-based name extraction was unreliable and slow. `client_manager.py` uses capitalized-token heuristics, trigger words, stop lists, and folder/memory lookups — zero LLM calls, instant response.

### 5. Appointment detection — deterministic code, never LLM

Same rationale as client detection. Meeting keywords + vague time detection + pending state per `chat_id` handles the two-step flow without model involvement.

### 6. qwen2.5-7b marker behavior — wraps markers in code fences, emits `}}>>`

The 7B NPU model frequently wraps `<<SAVE:{…}>>`, `<<EXPORT:{…}>>`, and `<<TOOL:{…}>>` markers in markdown code fences or omits the closing `>>`. Parsers use tolerant regex (`>{0,2}` terminator, manual brace-matching for tools) rather than strict string matching.

### 7. Post-processing scope — strip_artifacts scans full response body, not just tail

Sign-off phrases appeared mid-response when the model switched to letter format partway through an answer. Truncation now triggers on the first sign-off line anywhere in the response, not only at the tail.

### 8. Tool execution — James is sole agent with side effects; sub-agents are pure LLM

Specialist agents return text only. All filesystem, shell, and Google Workspace mutations go through James' tool loop with confirmation gates. This prevents an accounting or legal response from accidentally writing files.

### 9. Python path — C:\Python314\python.exe (x64 emulation)

On Snapdragon X ARM, only the x64-emulated Python 3.14 build successfully runs `torch`, `chromadb`, and `sentence-transformers`. Native ARM Python builds failed with dependency incompatibilities. The project uses a `.venv` created from this x64 Python.

### 10. Confirmation gates — write_file and send_email always require explicit Kevin approval

Even when the model is confident, irreversible actions (file writes, email sends) never execute without Kevin clicking "Bevestigen". Read-only tools and Google Calendar/Draft operations run inline.

### 11. Calendar event aanmaak — directe call, geen LLM tool loop

qwen2.5-7b emitteert de <<TOOL:>> marker niet betrouwbaar voor gestructureerde API calls. Calendar events worden aangemaakt via directe `google_workspace.create_calendar_event()` call vanuit `api/main.py` zodra dag + tijd geparsed zijn. Geen LLM in de loop.

### 12. Deferred new-client prompt na appointment

Wanneer James een afspraak aanmaakt voor een onbekende naam, verschijnt de "is dit een nieuwe klant?" prompt in de VOLGENDE turn — nooit gebundeld met de calendar bevestiging. Twee aparte taken krijgen twee aparte responses.

### 13. Task replay na client detectie onderbreking

Wanneer client detectie de chat flow onderbreekt, wordt het oorspronkelijke bericht opgeslagen in `_pending_original_message[chat_id]`. Na bevestiging of afwijzing van de klant wordt de oorspronkelijke taak alsnog uitgevoerd. Resultaat wordt samengevoegd in één response.

### 14. Contacts groeien organisch via interactie

Geen hardcoded aliassen. Contactnamen worden op drie manieren toegevoegd: automatisch uit `client_profile.json` op startup, via de "Geen klant" flow, en bij nieuwe klant aanmaak.

### 15. Documenttaal via client_profile.json

`client_profile.json` "language" veld (de/nl/en) is de enige bron voor documenttaal. Default: "de" (Duits). Automatisch ingesteld door bedrijfsanalyse bij onboarding. Handmatig overschrijfbaar door Kevin.

### 16. CRM markers — deterministic extraction, never free-form LLM

CRM writes (log interaction, set follow-up, update contact) use `<<CRM:{…}>>` markers parsed deterministically, same pattern as `<<SAVE>>` and `<<GENDOC>>`. The LLM fills in the JSON fields; the code does the actual database write. Marker format is tolerant of qwen2.5-7b's fence-wrapping behavior.

### 17. Voice — STT/TTS runs in a separate thread, never blocks the API

The voice loop (`voice/voice_loop.py`) runs in a background thread. Audio capture, Whisper inference, and TTS playback are fully async relative to FastAPI. The voice loop calls the same `/chat` endpoint as the browser UI — no separate code path.

### 18. Morning briefing — once per session, driven by date flag

`strategic.json` stores `last_briefing_date`. On first chat message of the day, James checks this field. If it differs from today, briefing fires and date is updated. This prevents repeated briefings mid-session without requiring a per-process in-memory flag.

---

## Business Context

| Item | Value |
|------|-------|
| Entity | KAI Automation Systems, Einzelunternehmer |
| Owner | Kevin P. Mast |
| Location | Häselgehr, Tirol, Austria |
| UID | ATU82818514 |
| IBAN | AT054239003000365138 (Volksbank Reutte) |
| Legal form | Kleinunternehmer §6 Abs. 1 Z 27 UStG |
| VAT | None (threshold €55,000 brutto/year) |
| Accounting | Einnahmen-Ausgaben-Rechnung (EAR) |

### Active clients

| Client | Segment | Notes |
|--------|---------|-------|
| Werenfried Pfefferkorn (Gebirgswild) | B2B | Wildvlees / regionale producten |
| Sabine Zöller (Sabine Planner) | B2C | SaaS planner-product |

### Language rules

- **Kevin ↔ James:** Dutch or English (informal — "je/jij", no letter-style sign-offs).
- **External documents:** German by default (Rechnungen, Verträge, offizielle Schreiben).
- **OCR:** Tesseract configured for `deu+eng+nld`.

---

## Out of Scope (v3.2)

- Multi-user / authentication
- Cloud-hosted deployment
- Non-Google calendar/email providers
- Automated tax filing (Steuerberater handoff only)
- Mobile app
- Real-time streaming TTS (sentence-by-sentence) — future optimization

---

## Update log

| Date | Change |
|------|--------|
| 30 mei 2026 | Initial 3.2 architecture built and tested (Tests 1–4). See `status_30mei_2026.md`. |
| 2 juni 2026 | Scope extended: Voice (STT/TTS), CRM module, proactive morning briefing added as planned features with full spec. |
