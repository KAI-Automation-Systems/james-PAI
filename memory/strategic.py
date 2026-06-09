"""Persistent strategic memory: the facts James must never forget.

Stored as a single human-readable JSON file so Kevin can inspect or edit it
directly. Tracks clients, projects, open actions, and key decisions.
"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime

import config

_LOCK = threading.Lock()

_SEED: dict = {
    "clients": [
        {
            "id": "pfefferkorn",
            "name": "Werenfried Pfefferkorn",
            "company": "Gebirgswild",
            "email": "office@gebirgswild.at",
            "segment": "B2B",
            "status": "active",
            "notes": "Wildvlees / regionale producten.",
            "contacts": [],
        },
        {
            "id": "zoeller",
            "name": "Sabine Zöller",
            "company": "Sabine Planner",
            "email": "",
            "segment": "B2C",
            "status": "active",
            "notes": "SaaS planner-product (Sabine Planner).",
            "contacts": [],
        },
    ],
    "projects": [],
    "open_actions": [],
    "decisions": [],
    "last_briefing_date": "",
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _contact_variants(name: str) -> list[str]:
    """Full contact name plus last-name token for partial matching."""
    name = (name or "").strip()
    if not name:
        return []
    tokens = name.split()
    variants = [name]
    if len(tokens) >= 2:
        variants.append(tokens[-1])
    return list(dict.fromkeys(v for v in variants if v))


def _names_match(needle: str, hay: str) -> bool:
    needle = needle.lower().strip()
    hay = (hay or "").lower().strip()
    return bool(hay and (hay == needle or hay in needle or needle in hay))


class StrategicMemory:
    def __init__(self) -> None:
        config.DB_DIR.mkdir(parents=True, exist_ok=True)
        self.path = config.STRATEGIC_PATH
        if not self.path.exists():
            self._write(_SEED)
        self._sync_contacts_from_profiles()

    # --- persistence ---------------------------------------------------------
    def _read(self) -> dict:
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            data = dict(_SEED)
        for key in ("clients", "projects", "open_actions", "decisions"):
            data.setdefault(key, [])
        data.setdefault("last_briefing_date", "")
        for client in data["clients"]:
            client.setdefault("contacts", [])
        return data

    def _write(self, data: dict) -> None:
        with self.path.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)

    def state(self) -> dict:
        return self._read()

    # --- session meta -------------------------------------------------------
    def get_last_briefing_date(self) -> str:
        return str(self._read().get("last_briefing_date") or "")

    def set_last_briefing_date(self, value: str) -> None:
        with _LOCK:
            data = self._read()
            data["last_briefing_date"] = str(value or "")
            self._write(data)

    # --- clients -------------------------------------------------------------
    def list_clients(self) -> list[dict]:
        return self._read()["clients"]

    def get_client_by_name(self, name: str) -> dict | None:
        """Case-insensitive partial match across client name, company, and contacts.

        Used to avoid flagging an already-known client as 'new'. Matches if the
        query and a stored name/company/contact contain one another (e.g. "Müller"
        matches "Müller GmbH", "Pfefferkorn" matches contact "Werenfried Pfefferkorn").
        """
        if not name or not name.strip():
            return None
        needle = name.lower().strip()
        for client in self._read()["clients"]:
            fields = (
                client.get("name", ""),
                client.get("company", ""),
                *(client.get("contacts") or []),
            )
            for field in fields:
                if _names_match(needle, field or ""):
                    return client
        return None

    def _merge_contacts(self, client: dict, *names: str) -> bool:
        """Append contact variants to ``client``; return True if anything changed."""
        contacts = client.setdefault("contacts", [])
        known = {c.lower() for c in contacts}
        changed = False
        for raw in names:
            for variant in _contact_variants(raw):
                key = variant.lower()
                if key not in known:
                    contacts.append(variant)
                    known.add(key)
                    changed = True
        return changed

    def add_contact(self, client_identifier: str, contact_name: str) -> dict | None:
        """Add ``contact_name`` (and variants) to a client matched by id, name, or company."""
        if not client_identifier.strip() or not contact_name.strip():
            return None
        with _LOCK:
            data = self._read()
            target = None
            needle = client_identifier.lower().strip()
            for client in data["clients"]:
                labels = (
                    client.get("id", ""),
                    client.get("name", ""),
                    client.get("company", ""),
                )
                if any(_names_match(needle, label or "") for label in labels):
                    target = client
                    break
            if target is None:
                return None
            if self._merge_contacts(target, contact_name):
                self._write(data)
            return target

    def _sync_contacts_from_profiles(self) -> None:
        """On load: enrich contacts from each client's on-disk client_profile.json."""
        from memory import client_manager

        with _LOCK:
            data = self._read()
            changed = False
            for client in data["clients"]:
                client.setdefault("contacts", [])
                profile_names: list[str] = []
                for label in (client.get("name"), client.get("company"), client.get("id")):
                    if not label:
                        continue
                    folder = client_manager.find_client_folder(label)
                    if folder is None:
                        continue
                    profile_path = folder / "client_profile.json"
                    if not profile_path.is_file():
                        continue
                    try:
                        with profile_path.open("r", encoding="utf-8-sig") as fh:
                            profile = json.load(fh)
                    except (json.JSONDecodeError, OSError):
                        continue
                    contact_name = (profile.get("name") or "").strip()
                    if contact_name:
                        profile_names.append(contact_name)
                if self._merge_contacts(client, *profile_names):
                    changed = True
            if changed:
                self._write(data)

    def add_client(self, **fields) -> dict:
        with _LOCK:
            data = self._read()
            name = fields.get("name", "")
            company = fields.get("company", "")
            contacts = list(fields.get("contacts") or [])
            if name and company and not _names_match(name, company):
                for variant in _contact_variants(name):
                    if variant.lower() not in {c.lower() for c in contacts}:
                        contacts.append(variant)
            client = {
                "id": fields.get("id") or fields.get("name", "client").lower().replace(" ", "_"),
                "name": name,
                "company": company,
                "email": fields.get("email", ""),
                "segment": fields.get("segment", ""),
                "status": fields.get("status", "active"),
                "notes": fields.get("notes", ""),
                "contacts": contacts,
                "created_at": _now(),
            }
            data["clients"] = [c for c in data["clients"] if c.get("id") != client["id"]]
            data["clients"].append(client)
            self._write(data)
            return client

    def update_client_research(
        self,
        name: str,
        *,
        company: str = "",
        document_language: str = "de",
        research_date: str = "",
    ) -> dict | None:
        """Record automatic onboarding research on a client strategic entry."""
        with _LOCK:
            data = self._read()
            needle = (name or company).lower().strip()
            for client in data["clients"]:
                fields = (
                    client.get("id", ""),
                    client.get("name", ""),
                    client.get("company", ""),
                )
                if any(_names_match(needle, field or "") for field in fields):
                    client["research_completed"] = True
                    client["research_date"] = research_date or date.today().isoformat()
                    client["document_language"] = document_language
                    self._write(data)
                    return client
            return None

    # --- projects ------------------------------------------------------------
    def add_project(self, name: str, client_id: str = "", status: str = "active", notes: str = "") -> dict:
        with _LOCK:
            data = self._read()
            project = {
                "id": f"prj_{len(data['projects']) + 1}",
                "name": name,
                "client_id": client_id,
                "status": status,
                "notes": notes,
                "created_at": _now(),
            }
            data["projects"].append(project)
            self._write(data)
            return project

    # --- open actions --------------------------------------------------------
    def add_action(self, description: str, owner: str = "Kevin", due: str = "", priority: str = "normal") -> dict:
        with _LOCK:
            data = self._read()
            action = {
                "id": f"act_{len(data['open_actions']) + 1}",
                "description": description,
                "owner": owner,
                "due": due,
                "priority": priority,
                "done": False,
                "created_at": _now(),
            }
            data["open_actions"].append(action)
            self._write(data)
            return action

    def complete_action(self, action_id: str) -> bool:
        with _LOCK:
            data = self._read()
            changed = False
            for action in data["open_actions"]:
                if action["id"] == action_id:
                    action["done"] = True
                    action["completed_at"] = _now()
                    changed = True
            if changed:
                self._write(data)
            return changed

    def open_actions(self) -> list[dict]:
        return [a for a in self._read()["open_actions"] if not a.get("done")]

    # --- decisions -----------------------------------------------------------
    def add_decision(self, summary: str, rationale: str = "") -> dict:
        with _LOCK:
            data = self._read()
            decision = {
                "id": f"dec_{len(data['decisions']) + 1}",
                "summary": summary,
                "rationale": rationale,
                "created_at": _now(),
            }
            data["decisions"].append(decision)
            self._write(data)
            return decision

    # --- context for prompts -------------------------------------------------
    def context_snippet(self) -> str:
        """A compact briefing injected into agent system prompts."""
        data = self._read()
        clients = ", ".join(
            f"{c['name']}" + (f" ({c['company']}, {c['segment']})" if c.get("company") else "")
            for c in data["clients"]
        )
        actions = [a for a in data["open_actions"] if not a.get("done")]
        action_lines = "; ".join(a["description"] for a in actions[:5]) or "geen openstaande acties"
        projects = ", ".join(p["name"] for p in data["projects"]) or "geen lopende projecten"
        return (
            f"Actieve klanten: {clients or 'geen'}. "
            f"Lopende projecten: {projects}. "
            f"Openstaande acties: {action_lines}."
        )
