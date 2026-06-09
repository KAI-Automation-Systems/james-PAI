"""Central configuration for James v3.0.

Loads environment variables from .env and exposes canonical paths and the
business identity of KAI Automation Systems. Everything is local-first:
no value here points at a cloud service.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

# Privacy: force the embedding stack to use only the local model cache.
# These guarantee sentence-transformers / huggingface never reach the network.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def _path(env_key: str, default: str | Path) -> Path:
    return Path(os.getenv(env_key, str(default)))


# --- Internal project storage ------------------------------------------------
DB_DIR = PROJECT_ROOT / "memory" / "db"
CHROMA_DIR = PROJECT_ROOT / "memory" / "chroma"
EXPORTS_DIR = PROJECT_ROOT / "exports"

MEMORY_DB_PATH = DB_DIR / "james_memory.db"
ACCOUNTING_DB_PATH = DB_DIR / "accounting.db"
STRATEGIC_PATH = DB_DIR / "strategic.json"

# --- External business data (auto-created on first run) ----------------------
BOEKHOUDING_ROOT = _path("BOEKHOUDING_ROOT", r"C:\KAI Automation Systems\Boekhouding")
CLIENTS_ROOT = _path("CLIENTS_ROOT", r"C:\KAI Automation Systems\Administration\Clients\Kunden")
KNOWLEDGE_ROOT = _path("KNOWLEDGE_ROOT", r"C:\KAI Automation Systems\Knowledge")
COMMUNICATIE_ROOT = _path("COMMUNICATIE_ROOT", r"C:\KAI Automation Systems\Communicatie")
LOGO_PATH = _path("LOGO_PATH", r"C:\KAI Automation Systems\Images\Logo\kai_logo.png")
TESSERACT_PATH = _path("TESSERACT_PATH", r"C:\Program Files\Tesseract-OCR\tesseract.exe")

# --- Google Workspace connector (opt-in bridge to Calendar / Gmail / Drive) --
GOOGLE_CREDENTIALS_PATH = PROJECT_ROOT / "credentials" / "google_credentials.json"
GOOGLE_TOKEN_PATH = PROJECT_ROOT / "credentials" / "google_token.json"

# --- LLM runtime -------------------------------------------------------------
FOUNDRY_MODEL = os.getenv("FOUNDRY_MODEL", "qwen2.5-7b-instruct-qnn-npu:2")
FOUNDRY_BASE_URL = os.getenv("FOUNDRY_BASE_URL", "").strip()
JAMES_PORT = int(os.getenv("JAMES_PORT", "8080"))

# --- Business identity (loaded exclusively from .env — never hardcoded) ------
COMPANY = {
    "name": os.getenv("COMPANY_NAME", ""),
    "owner": os.getenv("COMPANY_OWNER", ""),
    "legal_form": "Einzelunternehmer (Kleinunternehmer §6 Abs. 1 Z 27 UStG)",
    "location": os.getenv("COMPANY_LOCATION", ""),
    "uid": os.getenv("COMPANY_UID", ""),
    "iban": os.getenv("COMPANY_IBAN", ""),
    "bank": os.getenv("COMPANY_BANK", ""),
    "vat_threshold_eur": 55000,
    "email": os.getenv("COMPANY_EMAIL", ""),
}


def ensure_dirs() -> None:
    """Create internal and external data directories if they do not exist."""
    for directory in (
        DB_DIR,
        CHROMA_DIR,
        EXPORTS_DIR,
        BOEKHOUDING_ROOT,
        CLIENTS_ROOT,
        KNOWLEDGE_ROOT,
        COMMUNICATIE_ROOT,
    ):
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)
        except OSError:
            # External drives / permissions may be unavailable; degrade gracefully.
            pass
