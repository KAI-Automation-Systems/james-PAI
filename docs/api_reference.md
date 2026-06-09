# James 3.2 — API Reference

Base URL: `http://127.0.0.1:8080` (configurable via `JAMES_PORT` in `.env`).

All endpoints are local-only. No authentication layer — James runs on Kevin's machine.

Static UI assets are also served at `/ui/*` (directory mount of `ui/`).

---

## General

### `GET /`

Serves the offline web UI (`ui/index.html`).

If the file is missing, returns JSON: `{"status": "James 3.0 online", "ui": "missing"}`.

---

### `GET /status`

System health snapshot for the dashboard.

**Response:**

```json
{
  "james": "online",
  "version": "3.0.0",
  "model": "qwen2.5-7b-instruct-qnn-npu:2",
  "foundry_online": true,
  "foundry_url": "http://127.0.0.1:52147/v1",
  "cpu_percent": 12.4,
  "ram_used_gb": 6.1,
  "ram_total_gb": 15.7,
  "ram_percent": 39.0,
  "rag_available": true
}
```

| Field | Description |
|-------|-------------|
| `foundry_online` | Whether the Foundry endpoint responds to `/v1/models` |
| `foundry_url` | Auto-detected Foundry base URL (includes `/v1`) |
| `rag_available` | Whether ChromaDB / embeddings are available |

---

### `GET /agents`

List available agents.

**Response:**

```json
{
  "agents": [
    "james", "accounting", "legal", "sales",
    "marketing", "onboarding", "research"
  ]
}
```

---

## Chat

### `POST /chat`

Main chat endpoint. Handles pre-routing (client detection, appointment flow), agent routing, LLM inference, marker parsing, and post-processing.

**Request body:**

```json
{
  "message": "Ik heb €500 ontvangen van Gebirgswild voor consultancy",
  "chat_id": "default",
  "force_agent": null,
  "language": "nl"
}
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `message` | string | required | User message |
| `chat_id` | string | `"default"` | Conversation scope for history |
| `force_agent` | string \| null | `null` | Bypass routing; must be a valid agent name |
| `language` | string | `"nl"` | `nl`, `en`, or `de` |

**Pre-routing (no LLM call):**

1. **Client detection** — if an unknown name is detected, returns a confirmation prompt instead of routing.
2. **Appointment flow** — vague meeting mentions return a follow-up question; a pending appointment + concrete time rewrites the message into a calendar-event instruction for James.

**Standard response:**

```json
{
  "agent": "accounting",
  "response": "✓ €500 inkomen opgeslagen — Gebirgswild, Consultancy voor Gebirgswild, 30 mei 2026."
}
```

**Optional fields** (depending on agent and action):

| Field | When |
|-------|------|
| `requires_confirmation` | Client or tool confirmation needed |
| `confirmation_type` | `"new_client"`, `"tool_write"`, `"appointment_details"` |
| `client_name` | New client detection |
| `pending_tool` | Tool awaiting confirmation (`name`, `args`) |
| `buttons` | UI action buttons |
| `transaction_saved` | Accounting SAVE marker processed |
| `transaction_id` | SQLite transaction ID |
| `download_url` | Export ready (e.g. `/accounting/download/report.pdf`) |
| `download_filename` | Filename in `exports/` |
| `document_download_url` | Legal GENDOC generated document |
| `document_filename` | Generated document filename |

All `response` text is passed through `strip_artifacts()` before return.

---

### `POST /client/confirm`

Confirm or dismiss a newly detected client name.

**Request body:**

```json
{
  "client_name": "Max Mustermann",
  "type": "zakelijk",
  "company": "Mustermann GmbH",
  "email": "max@example.com",
  "language": "de"
}
```

| `type` | Behaviour |
|--------|-----------|
| `zakelijk` | Create B2B client folder + strategic memory entry |
| `particulier` | Create B2C client folder + strategic memory entry |
| `skip` | Dismiss name for this session (not re-prompted) |

**Response (created):**

```json
{
  "created": true,
  "client_name": "Max Mustermann",
  "segment": "zakelijk",
  "folder_path": "C:\\KAI Automation Systems\\Administration\\Clients\\Kunden\\Max_Mustermann",
  "client": { "id": "...", "name": "...", "segment": "B2B", ... },
  "agent": "james",
  "response": "Klant **Max Mustermann** is aangemaakt (B2B). ..."
}
```

---

### `POST /tool/confirm`

Execute or cancel a write tool James proposed. No LLM call — runs the pre-approved action directly.

**Request body:**

```json
{
  "pending_tool": {
    "name": "write_file",
    "args": { "path": "C:\\KAI Automation Systems\\Knowledge\\note.md", "content": "..." }
  },
  "decision": "confirm",
  "chat_id": "default"
}
```

| `decision` | Behaviour |
|------------|-----------|
| `confirm` | Execute `write_file`, `append_file`, or `send_email` |
| `cancel` | Abort without side effects |

**Allowed tools:** `write_file`, `append_file`, `send_email`.

**Response (success):**

```json
{
  "agent": "james",
  "response": "✓ Bestand opgeslagen: C:\\...\\note.md",
  "tool_executed": true,
  "tool_name": "write_file"
}
```

---

## Accounting

### `GET /accounting/recent?limit=10`

Last N transactions (newest first).

**Response:**

```json
{
  "transactions": [
    {
      "id": 12,
      "date": "2026-05-30",
      "type": "income",
      "category": "Honorare & Dienstleistungen",
      "description": "Consultancy voor Gebirgswild",
      "amount": 500.0,
      "counterparty": "Gebirgswild",
      "payment_method": "unknown",
      "file_path": null
    }
  ]
}
```

---

### `GET /accounting/summary?start_date=&end_date=`

Totals for a date range. Defaults to the current calendar month.

**Response:**

```json
{
  "start_date": "2026-05-01",
  "end_date": "2026-05-30",
  "total_income": 2500.0,
  "total_expense": 320.0,
  "net": 2180.0,
  "transaction_count": 8,
  "ytd_income": 12500.0,
  "vat_threshold": 55000
}
```

---

### `POST /accounting/invoice`

Upload an invoice or receipt image/PDF. Runs OCR + LLM field extraction + saves file to Boekhouding + persists transaction.

**Request:** `multipart/form-data`

| Field | Type | Description |
|-------|------|-------------|
| `file` | file | JPEG, PNG, or PDF |
| `counterparty_hint` | string | Optional hint if OCR cannot detect counterparty |

**Response (success):**

```json
{
  "agent": "accounting",
  "response": "Factuur verwerkt en opgeslagen.",
  "transaction_saved": true,
  "transaction_id": 13,
  "file_saved_to": "C:\\KAI Automation Systems\\Boekhouding\\2026\\05\\inkomsten\\Gebirgswild\\invoice.pdf",
  "extracted_data": {
    "date": "2026-05-28",
    "amount": 500.0,
    "counterparty": "Gebirgswild",
    "type": "income",
    "category": "Honorare & Dienstleistungen",
    "description": "Consultancy"
  },
  "ocr_confidence": "ok"
}
```

`ocr_confidence` is `"low"` when required fields could not be extracted.

---

### `GET /accounting/download/{filename}`

Download a generated accounting export (PDF or Excel) from `exports/`.

Returns `404` if the file does not exist.

---

## Document Generation

### `POST /document/generate`

Generate a business document via `document_engine`.

**Request body:**

```json
{
  "doc_type": "rechnung",
  "client_name": "Werenfried Pfefferkorn",
  "context": {
    "invoice_nr": "2026-001",
    "items": [{ "description": "AI consultancy", "amount": 500.0 }],
    "total_amount": 500.0
  },
  "language": "de"
}
```

| `doc_type` | Output |
|------------|--------|
| `rechnung` | Invoice (Rechnung) |
| `angebot` | Offer (Angebot) |
| `werkvertrag` | Service contract (Werkvertrag) |
| `email_draft` | Email draft |

**Response:**

```json
{
  "file_path": "C:\\KAI Automation Systems\\Administration\\Clients\\Kunden\\...\\Rechnungen\\2026-001.docx",
  "download_url": "/document/download/2026-001.docx",
  "filename": "2026-001.docx",
  "doc_type": "rechnung",
  "client_name": "Werenfried Pfefferkorn"
}
```

Documents are saved to the client's folder and copied to `exports/` for download.

The legal agent can also trigger generation via the `<<GENDOC:{…}>>` marker in chat.

---

### `GET /document/download/{filename}`

Download a generated document from `exports/`.

Supports `.pdf` and `.docx`. Returns `404` if not found.

---

## Strategic Memory

### `GET /strategic`

Full strategic state.

**Response:**

```json
{
  "clients": [ { "id": "pfefferkorn", "name": "Werenfried Pfefferkorn", ... } ],
  "projects": [],
  "open_actions": [],
  "decisions": []
}
```

---

### `POST /strategic/client`

Add a client to strategic memory (without creating a folder — use `/client/confirm` for full onboarding).

**Request body:**

```json
{
  "name": "Max Mustermann",
  "company": "Mustermann GmbH",
  "email": "max@example.com",
  "segment": "B2B",
  "notes": ""
}
```

---

### `POST /strategic/action`

Add an open action item.

**Request body:**

```json
{
  "description": "Follow up with Gebirgswild",
  "owner": "Kevin",
  "due": "2026-06-15",
  "priority": "normal"
}
```

---

### `POST /strategic/action/{action_id}/done`

Mark an open action as completed.

**Response:** `{ "updated": true }`

---

## Knowledge / RAG

### `POST /knowledge/search`

Semantic search over a ChromaDB collection.

**Request body:**

```json
{
  "query": "Kleinunternehmer drempel",
  "collection": "knowledge",
  "k": 4
}
```

**Response:**

```json
{
  "results": [
    {
      "text": "...",
      "metadata": { "source": "accounting.md", "doc_id": "accounting.md" },
      "distance": 0.42
    }
  ]
}
```

---

### `POST /knowledge/reindex`

Re-index all `.md` and `.txt` files under `KNOWLEDGE_ROOT` into the `knowledge` collection.

**Response:**

```json
{
  "indexed_files": 12,
  "chunks": 48,
  "available": true
}
```

Also runs automatically in a background thread at startup.

---

## Google Workspace

### `GET /workspace/status`

Google Workspace connection status and upcoming calendar events for the dashboard.

**Response (configured + authorized):**

```json
{
  "configured": true,
  "events": [
    {
      "summary": "Afspraak met Gebirgswild",
      "start": "2026-06-02T14:00:00+02:00",
      "end": "2026-06-02T15:00:00+02:00"
    }
  ]
}
```

**Response (not configured or not authorized):**

```json
{
  "configured": false,
  "events": []
}
```

Never crashes — all errors degrade to `configured: false`. Background polls use non-interactive auth (no browser popup).

---

### `GET /calendar/upcoming` *(planned)*

Dedicated endpoint for the next N calendar events.

**Planned query params:** `days_ahead` (default 7), `max_results` (default 10).

**Current workaround:** calendar events are returned via `GET /workspace/status` (limited to 3 events, 7 days ahead). James' tool `list_upcoming_events` provides full access during chat.

---

## OCR

### `POST /ocr`

Standalone OCR for images (not wired into chat by default).

**Request:** `multipart/form-data`

| Field | Default | Description |
|-------|---------|-------------|
| `file` | required | Image file |
| `lang` | `deu+eng+nld` | Tesseract language pack |

**Response:**

```json
{
  "filename": "scan.jpg",
  "text": "...extracted text..."
}
```

---

## Communication Management *(planned)*

These endpoints are specified but not yet implemented. See `docs/communication_management.md`.

### `POST /communication/upload` *(planned)*

Upload a communication PDF/document for intake, analysis, and register update.

### `POST /communication/resolve` *(planned)*

Mark a communication item as resolved (voldaan). Moves files from `pending/` to `voldaan/`.

### `GET /communication/pending` *(planned)*

List all pending communication items with deadlines and action flags.

---

## Error Handling

| Code | When |
|------|------|
| `400` | Invalid request body (e.g. missing `client_name`, invalid client `type`) |
| `404` | Download file not found |
| `500` | OCR failure, document generation failure, unexpected server error |

Chat and workspace endpoints degrade gracefully — they return structured JSON with error messages in `response` rather than HTTP errors where possible.
