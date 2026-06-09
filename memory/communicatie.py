"""Communication register — central index of incoming business correspondence.

James stores every incoming letter / official notice / invoice / regulatory
document under ``COMMUNICATIE_ROOT`` and tracks it in a single human-readable
JSON file (``communicatie_register.json``). Items requiring action are
``pending``; resolved items are ``voldaan``.

The register uses the same thread-locked JSON read/write pattern as
``strategic.json``. The on-disk shape is a JSON array of entry objects exactly
as defined in ``docs/communication_management.md`` so that the morning-briefing
helpers in ``api/main.py`` (``_read_comm_register_items`` /
``_comm_items_due_within``) can read it unchanged.

Compatibility note: those existing helpers look for a ``deadline`` key and treat
an item as resolved only when ``done`` is truthy (the spec uses
``actie_deadline`` and ``status == "voldaan"``). To make the briefing work
without modifying the helpers, each entry additionally mirrors
``actie_deadline`` into ``deadline`` and carries a ``done`` boolean. These are
purely additive aliases; the spec fields remain authoritative.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
from datetime import date, timedelta
from pathlib import Path

import config
from memory.client_manager import sanitize_folder_name

_LOCK = threading.Lock()

REGISTER_FILENAME = "communicatie_register.json"

# Month names (NL / DE / EN) -> month number, for fuzzy period matching.
_MONTH_NAMES = {
    "januari": 1, "januar": 1, "january": 1, "jan": 1,
    "februari": 2, "februar": 2, "february": 2, "feb": 2,
    "maart": 3, "märz": 3, "marz": 3, "march": 3, "mrt": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mei": 5, "mai": 5, "may": 5,
    "juni": 6, "june": 6, "jun": 6,
    "juli": 7, "july": 7, "jul": 7,
    "augustus": 8, "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "oktober": 10, "october": 10, "okt": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dezember": 12, "dec": 12, "dez": 12,
}


def _afzender_slug(afzender: str) -> str:
    """Lowercase, hyphenated slug for entry ids (e.g. 'WKO Tirol' -> 'wko-tirol')."""
    safe = sanitize_folder_name(afzender or "onbekend").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", safe).strip("-")
    return slug or "onbekend"


def _parse_period(period: str | None) -> tuple[int | None, int | None]:
    """Parse a period string into (year, month). Either component may be None.

    Accepts ``YYYY-MM``, a bare ``MM``, or a NL/DE/EN month name (optionally with
    a four-digit year somewhere in the string).
    """
    if not period:
        return None, None
    p = period.strip().lower()

    m = re.match(r"(\d{4})-(\d{1,2})", p)
    if m:
        return int(m.group(1)), int(m.group(2))

    for name, num in _MONTH_NAMES.items():
        if re.search(rf"\b{name}\b", p):
            year_match = re.search(r"\b(\d{4})\b", p)
            return (int(year_match.group(1)) if year_match else None), num

    if re.fullmatch(r"\d{1,2}", p):
        return None, int(p)

    return None, None


def _entry_matches_period(entry: dict, period: str | None) -> bool:
    year, month = _parse_period(period)
    if year is None and month is None:
        return True
    received = str(entry.get("ontvangen") or "")[:10]
    try:
        d = date.fromisoformat(received)
    except ValueError:
        return False
    if year is not None and d.year != year:
        return False
    if month is not None and d.month != month:
        return False
    return True


def _names_overlap(needle: str, hay: str) -> bool:
    needle = (needle or "").lower().strip()
    hay = (hay or "").lower().strip()
    return bool(needle and hay and (needle in hay or hay in needle))


class CommunicatieRegister:
    """Thread-safe JSON-backed register of communication items."""

    def __init__(self) -> None:
        self.root = Path(config.COMMUNICATIE_ROOT)
        self.path = self.root / REGISTER_FILENAME
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                self._write([])
        except OSError:
            # External drive / permissions may be unavailable; degrade gracefully.
            pass

    # --- persistence ---------------------------------------------------------
    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict)]
        if isinstance(data, dict):
            items = data.get("items") or data.get("pending") or data.get("entries") or []
            return [d for d in items if isinstance(d, dict)] if isinstance(items, list) else []
        return []

    def _write(self, items: list[dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # --- reads ---------------------------------------------------------------
    def all_items(self) -> list[dict]:
        return self._read()

    def get_by_id(self, entry_id: str) -> dict | None:
        if not entry_id:
            return None
        for entry in self._read():
            if entry.get("id") == entry_id:
                return entry
        return None

    def pending_items(self, deadline_within_days: int | None = None) -> list[dict]:
        """All pending entries, optionally limited to deadlines within N days."""
        items = [e for e in self._read() if e.get("status") == "pending"]
        if deadline_within_days is None:
            return items

        today = date.today()
        limit = today + timedelta(days=deadline_within_days)
        out: list[dict] = []
        for entry in items:
            raw = entry.get("actie_deadline")
            if not raw:
                continue
            try:
                d = date.fromisoformat(str(raw)[:10])
            except ValueError:
                continue
            if today <= d <= limit:
                out.append(entry)
        out.sort(key=lambda e: str(e.get("actie_deadline") or ""))
        return out

    def find_pending_matches(self, afzender: str, period: str | None = None) -> list[dict]:
        """Fuzzy-match pending entries on afzender (partial) and optional period."""
        out: list[dict] = []
        for entry in self._read():
            if entry.get("status") != "pending":
                continue
            if afzender and not _names_overlap(afzender, entry.get("afzender", "")):
                continue
            if not _entry_matches_period(entry, period):
                continue
            out.append(entry)
        return out

    # --- writes --------------------------------------------------------------
    def _next_id(self, items: list[dict], afzender: str, received_month: str) -> str:
        """Build ``{afzender_slug}-{YYYY-MM}-{seq}`` with a per-prefix sequence."""
        prefix = f"{_afzender_slug(afzender)}-{received_month}-"
        seq = sum(1 for e in items if str(e.get("id", "")).startswith(prefix)) + 1
        return f"{prefix}{seq:03d}"

    def add_entry(
        self,
        *,
        afzender: str,
        bestanden: list[str],
        map_pad: str,
        james_samenvatting: str = "",
        actie_vereist: bool = False,
        actie_omschrijving: str | None = None,
        actie_deadline: str | None = None,
        ontvangen: str | None = None,
    ) -> dict:
        """Create a new pending register entry and persist it."""
        received = ontvangen or date.today().isoformat()
        received_month = received[:7]
        with _LOCK:
            items = self._read()
            entry = {
                "id": self._next_id(items, afzender, received_month),
                "afzender": afzender,
                "ontvangen": received,
                "bestanden": list(bestanden),
                "status": "pending",
                "james_samenvatting": james_samenvatting,
                "actie_vereist": bool(actie_vereist),
                "actie_omschrijving": actie_omschrijving,
                "actie_deadline": actie_deadline,
                "opgelost_op": None,
                "map_pad": map_pad,
                # Compatibility aliases for the api/main briefing helpers.
                "deadline": actie_deadline,
                "done": False,
            }
            items.append(entry)
            self._write(items)
            return entry

    def resolve(self, entry_id: str, opgelost_op: str | None = None) -> dict | None:
        """Mark an entry resolved: move files pending/ -> voldaan/ and update.

        The voldaan subfolder is keyed by the month of resolution (per the spec's
        "organized by month resolved"). Filesystem move and register update happen
        atomically under the lock. Returns the updated entry, or None if not found.
        """
        resolved_date = opgelost_op or date.today().isoformat()
        voldaan_month = resolved_date[:7]
        with _LOCK:
            items = self._read()
            entry = next((e for e in items if e.get("id") == entry_id), None)
            if entry is None:
                return None
            if entry.get("status") == "voldaan":
                return entry

            new_bestanden: list[str] = []
            dest_dir_abs: Path | None = None
            for rel in entry.get("bestanden") or []:
                parts = str(rel).replace("\\", "/").split("/")
                if len(parts) < 2:
                    new_bestanden.append(rel)
                    continue
                afzender_folder = parts[0]
                filename = parts[-1]
                new_rel = f"{afzender_folder}/voldaan/{voldaan_month}/{filename}"
                dest_dir_abs = self.root / afzender_folder / "voldaan" / voldaan_month
                try:
                    dest_dir_abs.mkdir(parents=True, exist_ok=True)
                    src = self.root / Path(str(rel).replace("\\", "/"))
                    if src.exists():
                        shutil.move(str(src), str(dest_dir_abs / filename))
                except OSError:
                    # Filesystem move failed; still record the intended location.
                    pass
                new_bestanden.append(new_rel)

            entry["status"] = "voldaan"
            entry["opgelost_op"] = resolved_date
            entry["bestanden"] = new_bestanden
            if dest_dir_abs is not None:
                entry["map_pad"] = str(dest_dir_abs)
            entry["done"] = True
            self._write(items)
            return entry
