# James 3.2 — System Architecture

## Overview

James is a **local-first AI Chief Operating Officer** for **KAI Automation Systems** (Kevin Mast, Häselgehr, Tirol, Austria). It serves two purposes simultaneously:

1. **Operational tool** — day-to-day business management for a solo AI consultancy (accounting, clients, documents, calendar, communications).
2. **Live client demo** — every feature shown on a sales call is a real capability, not a mock-up.

**Privacy positioning:** at runtime, all inference, memory, embeddings, OCR, and document generation stay on Kevin's machine. No business data is sent to external LLM APIs. The sole optional exception is **Google Workspace** (Calendar, Gmail, Drive), which Kevin explicitly configures via OAuth.

**Hardware:** Acer Swift SFG14-01 · Snapdragon X Plus (8 Oryon cores) · 16 GB RAM · Hexagon NPU 45 TOPS · Windows 11 ARM.

```
┌─────────────────────────────────────────────────────────────────────────┐
│  Browser (ui/index.html) — offline, no CDN                              │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │ HTTP (127.0.0.1:8080)
                                ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  FastAPI  (api/main.py)                                                 │
│  Pre-routing: client detection · appointment detection                  │
│  Post-processing: strip_artifacts() on every agent response             │
└───────┬─────────────────────────────────────────────────────────────────┘
        │ route(message)                    │ AGENT_HANDLERS
        ▼                                   ▼
┌───────────────────┐              ┌────────────────────────────────────┐
│  api/router.py    │              │  agents/                           │
│  keyword scoring  │              │  james (orchestrator + tools)      │
│  word-boundary    │              │  accounting · legal · sales ·        │
│  regex            │              │  marketing · onboarding · research │
└───────────────────┘              └───────────┬────────────────────────┘
                                               │
        ┌──────────────────────────────────────┼──────────────────────────┐
        ▼                                      ▼                          ▼
  api/llm_client.py                    memory/                      tools/
  Foundry auto-port (psutil)           SQLite · ChromaDB · JSON    system_tools
        │                              strategic · RAG              google_workspace
        ▼
  Microsoft Foundry Local
  qwen2.5-7b-instruct-qnn-npu:2 (NPU / QNN)
  OpenAI-compatible /v1 endpoint
```

---

## LLM Runtime

| Setting | Value |
|---------|-------|
| Runtime | Microsoft Foundry Local |
| Model | `qwen2.5-7b-instruct-qnn-npu:2` |
| Acceleration | Hexagon NPU via QNN backend |
| API | OpenAI-compatible (`/v1/chat/completions`, `/v1/models`) |
| Port | **Dynamic** — detected on every start via `psutil` |
| Client | `api/llm_client.py` (`httpx`) |

Foundry binds a new localhost TCP port each time it starts. James never hardcodes the port:

1. Read `FOUNDRY_BASE_URL` from `.env` (empty by default).
2. If absent or unreachable, scan running processes for Foundry-like names (`foundry`, `inference.service`, `onnxruntime`, …), collect listening ports, probe `/v1/models`.
3. Cache the verified URL in memory and persist to `.env`.
4. Retry detection once on connection failure during a chat request.

All LLM traffic stays on `127.0.0.1`.

---

## Stack

| Layer | Technology |
|-------|------------|
| Backend | FastAPI (Python 3.14 x64 under emulation on ARM — see lessons learned) |
| HTTP server | Uvicorn |
| LLM transport | `httpx` → Foundry Local |
| Process inspection | `psutil` (Foundry port detection) |
| Database | SQLite — conversation history + accounting transactions |
| Vector store | ChromaDB + `sentence-transformers` `all-MiniLM-L6-v2` (local, offline) |
| OCR | Tesseract (`deu+eng+nld`) via `pytesseract`; PDF scans via `pdf2image` |
| Document generation | `python-docx`, `fpdf2`, `openpyxl` |
| Google integration | `google-api-python-client` + OAuth 2.0 (opt-in) |
| Frontend | Single offline `ui/index.html` — system-ui fonts, no CDN |

Environment flags in `config.py` force offline embeddings: `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`.

---

## Directory Structure

```
James 3.2/
├── api/
│   ├── main.py           FastAPI app, all HTTP endpoints, pre/post-routing
│   ├── router.py         Deterministic keyword routing
│   ├── llm_client.py     Foundry client + dynamic port detection
│   └── export.py         PDF / Excel / DOCX rendering primitives
├── agents/
│   ├── __init__.py       Shared identity, build_system_prompt, run_agent()
│   ├── james.py          Orchestrator — tool loop, TOOLS_MANIFEST
│   ├── accounting.py     EAR transactions — SAVE/EXPORT markers
│   ├── legal.py          Contracts, GDPR — GENDOC marker
│   ├── sales.py          Leads, pipeline, pricing
│   ├── marketing.py      Content, campaigns, LinkedIn
│   ├── onboarding.py     New-client intake
│   ├── research.py       Market analysis, benchmarks
│   └── document_engine.py Business document templates (Rechnung, Angebot, …)
├── memory/
│   ├── memory_manager.py SQLite conversation history (per agent, per chat_id)
│   ├── accounting_db.py  SQLite transactions (Austrian EAR)
│   ├── strategic.py      strategic.json — clients, projects, open_actions, decisions
│   ├── client_manager.py Deterministic client detection + folder provisioning
│   ├── rag.py            ChromaDB RAG (per-agent collections)
│   ├── db/               james_memory.db · accounting.db · strategic.json
│   └── chroma/           ChromaDB persistent store
├── tools/
│   ├── system_tools.py   Sandboxed read/write/list + safe execute_command
│   └── google_workspace.py Calendar, Gmail, Drive via OAuth 2.0
├── voice/
│   ├── stt.py            Speech-to-text placeholder
│   └── tts.py            Text-to-speech placeholder
├── ui/
│   └── index.html        Offline COO dashboard + chat
├── docs/                 Project documentation
├── credentials/
│   ├── google_credentials.json   OAuth client (one-time setup)
│   └── google_token.json         Token cache (auto-refresh)
├── exports/              Generated PDF/Excel/DOCX downloads
├── config.py             Central paths + business identity
├── .env                  Runtime configuration (FOUNDRY_BASE_URL, paths, …)
├── .env.example          Template for new installs
├── requirements.txt      Pinned dependencies
├── Start James.bat       Launcher: Foundry + API + browser
└── README.md             Quick-start guide
```

**External business data** (configured in `config.py`, auto-created on first run):

| Path | Purpose |
|------|---------|
| `C:\KAI Automation Systems\Boekhouding\` | Invoice/receipt file storage (accounting) |
| `C:\KAI Automation Systems\Administration\Clients\Kunden\` | Client folder trees |
| `C:\KAI Automation Systems\Knowledge\` | Knowledge base for RAG indexing |
| `C:\KAI Automation Systems\Communicatie\` | Communication management (see below) |
| `C:\KAI Automation Systems\Images\Logo\kai_logo.png` | Company logo for documents |

There is no `data/` folder inside the project; runtime state lives in `memory/` and `exports/`.

---

## Agent Architecture

Seven specialist agents plus one orchestrator. All agents share the James identity (`agents/__init__.py` → `IDENTITY_BASE`) and receive strategic memory context. Sub-agents are **pure LLM** — no side effects. Only **james** executes tools.

### james (orchestrator)

- Default route when no specialist keyword wins.
- Injects `TOOLS_MANIFEST` into the system prompt.
- Runs a bounded **tool loop** (max 3 iterations per request).
- Handles Google Workspace tools inline (read-only) or via confirmation (write).
- Uses RAG collection `knowledge`.

### accounting

- Austrian **Einnahmen-Ausgaben-Rechnung** (EAR) for Kleinunternehmer.
- Parses `<<SAVE:{…}>>` markers → persists to `accounting.db`.
- Parses `<<EXPORT:{…}>>` markers → generates PDF/Excel reports in `exports/`.
- **Kleinunternehmer rules:** no VAT, €55,000 gross/year threshold.
- **YTD warning:** after each income save, checks year-to-date total; warns at €45k, urgent alert above €50k.
- Tolerant marker parsing (model may wrap markers in code fences or omit closing `>>`).

### legal

- Contracts, GDPR/DSGVO, Austrian commercial law.
- Parses `<<GENDOC:{…}>>` marker → calls `document_engine.generate_document()`.
- Document types: `rechnung`, `angebot`, `werkvertrag`, `email_draft`.
- Chat response after GENDOC: brief Dutch confirmation + download link (no full document body).
- RAG collection: `legal`.

---

## Client Management

### Folder structure

Each client under `CLIENTS_ROOT` (`Administration/Clients/Kunden/{ClientName}/`):

| Path | Purpose |
|------|---------|
| `client_profile.json` | Name, company, segment, email, **`language`** (de/nl/en), contacts |
| `bedrijfsanalyse.md` | Auto-generated company research brief (on onboarding) |
| `README.txt` | Human-readable dossier summary |
| `Offertes/` | Generated quotations (Angebot) |
| `Rechnungen/` | Invoices |
| `Verträge/` | Contracts |
| `Communicatie/` | E-mail drafts and correspondence |
| `Project/`, `Onboarding/`, `Rapportages/` | Project artefacts |

### New-client onboarding research flow

Triggered in `POST /client/confirm` when type is `zakelijk` or `particulier` (background thread, non-blocking):

```
Kevin confirms new client
    → create_client_folder() + strategic.add_client()
    → threading.Thread → research_new_client()
           1. LLM structured company brief (offline knowledge)
           2. Parse "Aanbevolen taal voor documenten" → de/nl/en
           3. Update client_profile.json → language
           4. Save bedrijfsanalyse.md in client folder
           5. rag.add_document() → knowledge collection (ChromaDB)
           6. strategic.update_client_research() → research_completed, research_date, document_language
    → HTTP response returns immediately to Kevin
```

### Document language determination chain

```
bedrijfsanalyse.md (LLM) ──► client_profile.json "language"
                                      │
                                      ▼
                         document_engine.generate_document()
                         (_resolve_language: profile is source of truth)
                                      │
                         de (default) │ nl │ en
```

- If `language` is missing or `de`: all template headings and body copy are German.
- `nl` or `en`: Dutch or English labels via `document_engine._LABELS`.
- Kleinunternehmer footer (German legal text) appears on **every** generated document regardless of language.

### Client folder resolution

`client_manager.find_client_folder(name)` searches `CLIENTS_ROOT` in order:

1. Folder name matches (case-insensitive partial)
2. `client_profile.json` → `company` field matches
3. `client_profile.json` → `contacts` list contains a match

Used by `document_engine` when saving generated files to the correct client subfolder.

---

### sales, marketing, onboarding, research

- Content specialists via shared `run_agent()` helper.
- Each has a role-specific `ROLE_CONTEXT` and optional RAG collection:
  - sales → `sales`
  - marketing → `marketing`
  - onboarding → `onboarding`
  - research → `knowledge`
- Return `{agent, response}` only — no markers, no tools.

---

## Routing

Implemented in `api/router.py`. Fully deterministic — no LLM call.

1. **Pre-routing** (in `api/main.py`, before `route()`):
   - **Client detection** — `client_manager.detect_new_client()` scans for unknown names; returns confirmation UI if found.
   - **Appointment detection** — meeting keywords without a concrete time → ask for day + time; pending state per `chat_id`; next reply with time → create the Google Calendar event **directly** (no LLM) and return the confirmation with an event link. Unknown counterparties trigger a deferred new-client prompt on the following turn.

2. **Keyword routing** — score message against per-agent keyword sets (NL primary, DE/EN synonyms):
   - Multi-word keywords: substring match.
   - Single-word keywords: **word-boundary regex** (`\bkeyword\b`).
   - **Priority rule:** money amount (`€`, `eur`, …) + accounting keyword → accounting wins over sales.
   - **Tie-break:** accounting beats sales; otherwise fall back to james.

3. **Override:** `force_agent` in the request body bypasses routing.

---

## Memory Layers

| Layer | Storage | Scope |
|-------|---------|-------|
| 1. Conversation history | SQLite (`memory/db/james_memory.db`) | Per agent, per `chat_id`, last 20 turns in context |
| 2. Accounting transactions | SQLite (`memory/db/accounting.db`) | All income/expense records |
| 3. Strategic memory | JSON (`memory/db/strategic.json`) | Clients, projects, open_actions, decisions |
| 4. ChromaDB RAG | `memory/chroma/` | Per-agent collections; knowledge base indexed on startup |
| 5. Communicatie register | `C:\KAI Automation Systems\Communicatie\communicatie_register.json` | Pending/resolved incoming documents |

RAG indexing runs in a background thread at startup (`_warm_and_index()`). ChromaDB degrades gracefully — James continues without retrieval if the vector stack is unavailable.

---

## Post-Processing

`strip_artifacts()` in `api/main.py` runs on **every** agent response before it reaches the UI or conversation memory.

- Scans the **full response body** (not just the tail).
- Truncates at the first closing salutation (`met vriendelijke groet`, `kind regards`, `viele Grüße`, …).
- Trims trailing signature remnants (name, role, company, email, template placeholders).
- The sign-off and signature phrase lists exist **only** in post-processing code — they must never appear in any system prompt.

---

## Tool Execution (James orchestrator only)

James emits `<<TOOL:{"name": "...", "args": {...}}>>` markers. A manual brace-matcher parses JSON (handles braces inside string values).

| Category | Tools | Behaviour |
|----------|-------|-----------|
| Read-only (no confirmation) | `read_file`, `list_dir`, `execute_command`, `create_calendar_event`, `create_draft`, `list_upcoming_events`, `list_recent_emails`, `upload_to_drive` | Execute inline; result injected as `[tool_result: …]` |
| Write (confirmation required) | `write_file`, `append_file`, `send_email` | Return confirmation UI; executed via `POST /tool/confirm` |
| Blocked | `delete`, `rm`, `del`, `format`, `Remove-Item`, redirects, … | Refused in `system_tools.execute_command()`; no delete function exists |

Loop guard: maximum **3 tool executions** per request, plus one final pass for the natural-language answer.

File access is sandboxed to allowed roots: project directory, `C:\KAI Automation Systems\`, and configured business paths.

---

## Google Workspace Integration

Single OAuth 2.0 flow backs Calendar, Gmail, and Drive (`tools/google_workspace.py`).

| Item | Location |
|------|----------|
| OAuth client | `credentials/google_credentials.json` |
| Token cache | `credentials/google_token.json` (auto-refresh) |

**Scopes:**

- `calendar.events`, `calendar.readonly`
- `gmail.send`, `gmail.readonly`, `gmail.compose`
- `drive.file`

**Design rules:**

- `is_configured()` checks file existence only — no network call.
- Dashboard polls (`GET /workspace/status`) use non-interactive auth; no browser popup on background polls.
- First interactive use (calendar event, email) triggers the one-time browser consent flow.

---

## Architectural Decisions

- **Calendar event creation is deterministic** (`api/main.py` calls `google_workspace.create_calendar_event` directly after parsing day+time). The LLM tool loop is bypassed for this operation because `qwen2.5-7b` cannot reliably emit `<<TOOL:>>` markers for structured API calls. When a pending appointment is resolved with a concrete time, the counterparty and ISO start/end are already fully parsed, so no model reasoning is needed; James returns the confirmation (with event link) directly.
- **Deferred new-client prompt.** When a calendar event is created for a counterparty that is not yet a known client, the "is this a new client?" prompt is deferred to the *next* chat turn (`_pending_new_client_prompt`), keeping it separate from the calendar confirmation response.

---

## Communication Management System

James receives, analyzes, stores, and tracks incoming business communications (letters, official notices, invoices, regulatory documents). See `docs/communication_management.md` for the full spec.

**Folder structure:**

```
C:\KAI Automation Systems\Communicatie\
├── communicatie_register.json
└── {Afzender}\
    ├── pending\
    │   └── {YYYY-MM}\
    │       └── [files]
    └── voldaan\
        └── {YYYY-MM}\
            └── [files]
```

**Register entry fields:** `id`, `afzender`, `ontvangen`, `bestanden`, `status` (pending/voldaan), `james_samenvatting`, `actie_vereist`, `actie_omschrijving`, `actie_deadline`, `opgelost_op`, `map_pad`.

**Behaviour:**

- All incoming documents default to **pending**.
- James analyzes uploads: summarizes, flags action required, extracts deadlines.
- Kevin marks resolved (e.g. "de WKO brief van mei is voldaan") → files move to `voldaan/`, register updated, `opgelost_op` set.
- James proactively surfaces pending items with deadlines within 7 days.

**Implementation status:** design complete; dedicated API endpoints (`POST /communication/upload`, `POST /communication/resolve`, `GET /communication/pending`) are planned. Intake/resolution logic will integrate with James' chat and OCR pipeline.

---

## Startup Sequence

`Start James.bat`:

1. Self-elevates to Administrator (reliable NPU/service access).
2. Starts Foundry Local: `foundry model run qwen2.5-7b-instruct-qnn-npu:2`.
3. Waits 12 seconds for Foundry to bind its dynamic port.
4. Activates `.venv` and launches `python -m api.main`.
5. Opens `http://127.0.0.1:8080/` in the browser.

On API startup (`lifespan`):

- `config.ensure_dirs()` creates internal and external data folders.
- Foundry endpoint detected via `llm_client.get_base_url()`.
- Background thread warms embedding model and indexes `KNOWLEDGE_ROOT` if files exist.

---

## Request Flow (`POST /chat`)

```
User message
    │
    ├─► Deferred new-client prompt? ──yes──► Confirmation UI (no LLM)
    │
    ├─► Pending appointment + time? ──yes──► create_calendar_event() direct (no LLM)
    │                                         + defer new-client prompt if unknown
    │
    ├─► Vague appointment intent? ──yes──► Ask day/time (no LLM)
    │
    ├─► Client detection? ──yes──► Confirmation UI (no LLM)
    │
    ├─► route(message) or force_agent
    │
    ├─► agent.handle(message, history, language)
    │       accounting: parse SAVE/EXPORT markers
    │       legal: parse GENDOC marker
    │       james: tool loop
    │       others: run_agent()
    │
    ├─► strip_artifacts(response)
    │
    └─► Save to conversation memory → return JSON
```
