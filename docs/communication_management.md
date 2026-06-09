# Communication Management System — Spec

## Purpose

James receives, analyzes, stores, and tracks all incoming business communications on behalf of Kevin — letters, official notices, invoices, regulatory documents, chamber-of-commerce correspondence, and similar items. The system distinguishes between items requiring action (**pending**) and resolved items (**voldaan**).

This is distinct from accounting invoice processing (`POST /accounting/invoice`), which handles financial transactions. Communication management handles **correspondence tracking** — what arrived, who sent it, whether Kevin must act, and by when.

---

## Folder Structure

All communication files live outside the James project directory:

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

| Path component | Description |
|----------------|-------------|
| `communicatie_register.json` | Central index of all communication items |
| `{Afzender}` | Sender folder, sanitized (e.g. `WKO`, `Finanzamt`, `Gebirgswild`) |
| `pending/{YYYY-MM}/` | Items awaiting action, organized by month received |
| `voldaan/{YYYY-MM}/` | Resolved items, organized by month resolved |

**Example:**

```
C:\KAI Automation Systems\Communicatie\
├── communicatie_register.json
├── WKO\
│   ├── pending\
│   │   └── 2026-05\
│   │       └── wko-lidmaatschap-mei-2026.pdf
│   └── voldaan\
│       └── 2026-04\
│           └── wko-beitrag-q1-2026.pdf
└── Finanzamt\
    └── pending\
        └── 2026-05\
            └── steuerbescheid-2025.pdf
```

Afzender folder names are sanitized the same way as client folder names (via `client_manager.sanitize_folder_name()`).

---

## Register Schema

File: `C:\KAI Automation Systems\Communicatie\communicatie_register.json`

An array of entry objects:

```json
[
  {
    "id": "wko-2026-05-001",
    "afzender": "WKO",
    "ontvangen": "2026-05-15",
    "bestanden": ["WKO/pending/2026-05/wko-lidmaatschap-mei-2026.pdf"],
    "status": "pending",
    "james_samenvatting": "WKO vraagt om betaling van het lidmaatschapsgeld voor mei 2026.",
    "actie_vereist": true,
    "actie_omschrijving": "Betaal het lidmaatschapsgeld van €45,50 vóór 31 mei.",
    "actie_deadline": "2026-05-31",
    "opgelost_op": null,
    "map_pad": "C:\\KAI Automation Systems\\Communicatie\\WKO\\pending\\2026-05"
  }
]
```

### Field definitions

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | yes | Unique identifier (e.g. `{afzender}-{YYYY-MM}-{seq}`) |
| `afzender` | string | yes | Sender name or organization |
| `ontvangen` | string (ISO date) | yes | Date the document was received/uploaded |
| `bestanden` | string[] | yes | Relative paths to stored files within `Communicatie/` |
| `status` | `"pending"` \| `"voldaan"` | yes | Current state |
| `james_samenvatting` | string | yes | James' 2–3 sentence summary of the document |
| `actie_vereist` | boolean | yes | Whether Kevin must take action |
| `actie_omschrijving` | string \| null | no | What Kevin needs to do (null if no action) |
| `actie_deadline` | string (ISO date) \| null | no | Deadline for action (`null` = no deadline) |
| `opgelost_op` | string (ISO date) \| null | no | Date marked as resolved (`null` while pending) |
| `map_pad` | string | yes | Absolute path to the folder containing the files |

---

## Intake Flow

When Kevin uploads a PDF or document:

```
Kevin uploads file (chat 📎 or POST /communication/upload)
    │
    ├─► 1. Read document
    │       PDF with text layer → direct extraction
    │       Scanned PDF / image → Tesseract OCR (deu+eng+nld)
    │
    ├─► 2. James analyzes (LLM)
    │       What is this document?
    │       Who sent it?
    │       Is action required?
    │       What action? By when?
    │
    ├─► 3. Determine afzender
    │       Extract from document content
    │       If unknown → ask Kevin: "Van wie is dit document?"
    │
    ├─► 4. Save file
    │       → Communicatie/{Afzender}/pending/{YYYY-MM}/{filename}
    │
    ├─► 5. Create/update register entry
    │       status = "pending"
    │       All analysis fields populated
    │
    └─► 6. Respond with structured summary
```

### James' response format

```
📄 Document ontvangen

Afzender: WKO Wirtschaftskammer Tirol
Onderwerp: Lidmaatschapsgeld mei 2026
Samenvatting: De WKO vraagt om betaling van het lidmaatschapsgeld
  voor mei 2026. Het bedrag is €45,50.
Actie vereist: ja
Actie: Betaal €45,50 vóór 31 mei via de aangegeven bankrekening.
Deadline: 31 mei 2026
Opgeslagen in: C:\KAI Automation Systems\Communicatie\WKO\pending\2026-05\
```

---

## Resolution Flow

Kevin marks an item as resolved via natural language in chat or via `POST /communication/resolve`.

**Example input:** "de WKO brief van mei is voldaan"

```
Kevin: "de WKO brief van mei is voldaan"
    │
    ├─► 1. Fuzzy match register entry
    │       Match on afzender + period (mei → 2026-05)
    │       If ambiguous → ask Kevin to clarify
    │
    ├─► 2. Move files
    │       pending/{YYYY-MM}/ → voldaan/{YYYY-MM}/
    │
    ├─► 3. Update register
    │       status → "voldaan"
    │       opgelost_op → today (ISO date)
    │       map_pad → updated to voldaan path
    │       bestanden → paths updated
    │
    └─► 4. Confirm
            "✓ WKO Wirtschaftskammer mei 2026 gemarkeerd als voldaan."
```

Resolution matching uses fuzzy logic on:

- Afzender name (case-insensitive, partial match)
- Period references (month names in NL/DE/EN → `YYYY-MM`)
- Document subject keywords from `james_samenvatting`

---

## Proactive Behavior

James surfaces pending items proactively when:

1. **Startup summary** — during the first interaction after James starts, if any pending item has a deadline within 7 days.
2. **On request** — Kevin asks "wat staat er nog open?", "wat moet ik nog doen?", or similar.
3. **Dashboard** — the UI info panel shows pending count and nearest deadline (planned).

### Proactive message format

```
⚠️ Openstaande communicatie:

• WKO — Lidmaatschapsgeld mei 2026
  Deadline: 31 mei 2026 (over 3 dagen)
  Actie: Betaal €45,50

• Finanzamt — Steuerbescheid 2025
  Deadline: geen
  Actie: Controleren en archiveren
```

Items with deadlines within 7 days are sorted first; items without deadlines follow.

---

## Supported Document Types

| Type | Processing |
|------|------------|
| PDF (text layer) | Direct text extraction |
| PDF (scanned) | `pdf2image` → Tesseract OCR |
| JPEG / PNG | Tesseract OCR (`deu+eng+nld`) |
| DOCX | Text extraction via `python-docx` (planned) |

**Future:** email attachments via Gmail integration (`list_recent_emails` + attachment download).

---

## Afzender Detection

James attempts to extract the sender from document content using LLM analysis of the OCR/extracted text. Common patterns:

- Letterhead / logo text at the top
- "Absender:" / return address block
- Organization name in the subject line or reference number prefix (e.g. "WKO", "Finanzamt", "SVS")

If extraction fails or confidence is low, James asks Kevin:

> "Van wie is dit document? Ik kon de afzender niet automatisch bepalen."

Known senders (already present in the register) are recognized on future uploads — James matches against existing `{Afzender}` folder names and register entries.

---

## API Endpoints *(planned)*

### `POST /communication/upload`

Upload a communication document for intake.

**Request:** `multipart/form-data`

| Field | Type | Description |
|-------|------|-------------|
| `file` | file | PDF, JPEG, or PNG |
| `afzender_hint` | string | Optional sender hint |

**Response:**

```json
{
  "agent": "james",
  "response": "📄 Document ontvangen\n\nAfzender: WKO\n...",
  "register_entry": {
    "id": "wko-2026-05-001",
    "status": "pending",
    "actie_vereist": true,
    "actie_deadline": "2026-05-31"
  },
  "file_saved_to": "C:\\KAI Automation Systems\\Communicatie\\WKO\\pending\\2026-05\\..."
}
```

---

### `POST /communication/resolve`

Mark a communication item as resolved.

**Request body:**

```json
{
  "entry_id": "wko-2026-05-001"
}
```

Or fuzzy match via natural language (handled in chat):

```json
{
  "afzender": "WKO",
  "period": "2026-05"
}
```

**Response:**

```json
{
  "agent": "james",
  "response": "✓ WKO Wirtschaftskammer mei 2026 gemarkeerd als voldaan.",
  "entry_id": "wko-2026-05-001",
  "status": "voldaan",
  "opgelost_op": "2026-05-30"
}
```

---

### `GET /communication/pending`

List all pending communication items.

**Query params:** `deadline_within_days` (optional, default: all pending).

**Response:**

```json
{
  "pending": [
    {
      "id": "wko-2026-05-001",
      "afzender": "WKO",
      "james_samenvatting": "WKO vraagt om betaling...",
      "actie_vereist": true,
      "actie_omschrijving": "Betaal €45,50 vóór 31 mei.",
      "actie_deadline": "2026-05-31",
      "ontvangen": "2026-05-15",
      "bestanden": ["WKO/pending/2026-05/wko-lidmaatschap-mei-2026.pdf"]
    }
  ],
  "count": 1
}
```

---

## Relationship to Other Systems

| System | Relationship |
|--------|-------------|
| Accounting (`/accounting/invoice`) | Handles financial documents (invoices/receipts → transactions). Communication management handles non-financial or action-oriented correspondence. A document can trigger both flows if it is both an invoice and requires non-payment action. |
| Client folders | Client-specific correspondence may also live in `{Client}/Communicatie/`. The central `Communicatie/` folder is for business-wide incoming mail (tax authority, chamber of commerce, insurance, etc.). |
| Strategic memory | Urgent pending items with approaching deadlines may be mirrored as `open_actions` in `strategic.json`. |
| James chat | Primary interaction surface — upload via 📎, resolve via natural language, query open items via chat. |

---

## Implementation Notes

- Register file uses the same JSON read/write pattern as `strategic.json` (thread-locked, human-readable).
- File moves use `shutil.move()` — no copy-then-delete.
- Register and filesystem must stay in sync; any move operation updates both atomically.
- Chat-based resolution reuses James' orchestrator with a dedicated tool or marker (e.g. `<<RESOLVE_COMM:{…}>>`) — design TBD at implementation time.
