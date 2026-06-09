# James AIOS — Local-First AI Operating System

James is a privacy-first, fully on-device AI assistant built for solo operators and small businesses. It runs as a local FastAPI server with a browser-based UI, no cloud dependency, and no data leaving the machine.

It was built as both a personal operations tool and a live proof-of-concept for AI automation in SME contexts.

---

## What James does

James orchestrates a set of specialized subagents through a single conversational interface:

| Agent | Responsibility |
|---|---|
| James (orchestrator) | Intent routing, task decomposition, response aggregation |
| Accounting | Income/expense logging, EAR bookkeeping, invoice generation |
| CRM | Client records, interaction history, follow-up tracking |
| Sales | Offer drafting, pipeline status |
| Legal | Contract review notes, compliance reminders |
| Marketing | Content drafts, campaign tracking |
| Onboarding | New client setup workflows |
| Research | RAG-backed document retrieval and synthesis |
| Document Engine | PDF, Word, Excel generation |

---

## Architecture

```
ui/index.html  (offline browser UI)
      │
      ▼
api/main.py  (FastAPI, port 8080)
      │
      ├── api/router.py       — HTTP endpoints + SSE streaming
      ├── api/llm_client.py   — Foundry Local / OpenAI-compatible LLM client
      ├── api/export.py       — Document generation (PDF, DOCX, XLSX)
      │
      ├── agents/             — 9 specialized subagents
      ├── memory/             — ChromaDB RAG + SQLite conversation + accounting DB
      ├── tools/              — File ops, system tools (sandboxed)
      └── voice/              — STT/TTS (local, opt-in)
```

---

## Stack

| Layer | Technology |
|---|---|
| Backend | FastAPI (Python 3.12+) |
| LLM | Microsoft Foundry Local — NPU-accelerated, OpenAI-compatible API |
| Vector memory | ChromaDB + sentence-transformers (`all-MiniLM-L6-v2`) |
| Conversation memory | SQLite |
| OCR | Tesseract |
| Document generation | fpdf2, python-docx, openpyxl |
| Frontend | Single offline HTML file — no CDN, no web fonts |
| Google Workspace | Optional OAuth bridge (Calendar, Gmail, Drive) |

Designed and tested on **Windows 11 ARM64 (Snapdragon X Plus)**. Also runs on x64 Windows and Linux with minor path adjustments.

---

## Setup

```powershell
# 1. Clone and create virtual environment
git clone https://github.com/KAI-Automation-Systems/James-aios.git
cd James-aios
py -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure
cp .env.example .env
# Edit .env — set your paths and business identity

# 4. Install Tesseract (for OCR)
# https://github.com/UB-Mannheim/tesseract/wiki
```

---

## Running

**Recommended — double-click `Start James.bat`**

It starts Foundry Local with the configured model, waits for it to come up, launches the FastAPI server, and opens the UI in the browser.

**Manual:**

```powershell
# Terminal 1 — start the LLM
foundry model run qwen2.5-7b-instruct-qnn-npu:2

# Terminal 2 — start James
python -m api.main
```

Then open [http://127.0.0.1:8080](http://127.0.0.1:8080).

---

## LLM compatibility

James uses any OpenAI-compatible local endpoint. Foundry Local is the default (auto-detects the dynamic port via psutil). To use Ollama or LM Studio instead:

```
# .env
FOUNDRY_BASE_URL=http://localhost:11434/v1   # Ollama
FOUNDRY_MODEL=llama3.1:8b
```

---

## Google Workspace (optional)

James can connect to Google Calendar, Gmail, and Drive via OAuth. To enable:

1. Create a Google Cloud project and download the OAuth client JSON
2. Place it at `credentials/google_credentials.json`
3. On first use, James will open a browser for one-time authorization

The `credentials/` directory is excluded from version control. See `tools/google_workspace.py` for implementation details.

---

## Privacy

- All inference, memory, embeddings, OCR, and document generation run locally
- `tools/system_tools.py` is sandboxed to the project and business folders — no delete operations exposed
- `memory/db/` and `memory/chroma/` are excluded from version control
- Google Workspace is opt-in; the rest of James runs without any network access

---

## Project status

Active development. Core accounting, CRM, document generation, and RAG memory are functional. Voice interface (STT/TTS) is implemented but optional. KAISB (scope builder) integration is in progress.

---

**KAI Automation Systems** — [kai-automation.com](https://kai-automation.com)
