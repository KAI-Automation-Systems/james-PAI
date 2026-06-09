"""CRM SQLite storage (fully local).

James stores contacts, companies, interactions and follow-ups here. All writes
are executed deterministically in Python (LLM only emits markers).
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

import config

DB_PATH = config.DB_DIR / "crm.db"

RELATIONSHIP_TYPES = ("prospect", "client", "partner", "supplier", "other")
CHANNELS = ("email", "phone", "meeting", "chat", "other")


class CRMDB:
    _lock = threading.Lock()
    _conn: sqlite3.Connection | None = None

    @classmethod
    def _connection(cls) -> sqlite3.Connection:
        if cls._conn is None:
            config.DB_DIR.mkdir(parents=True, exist_ok=True)
            cls._conn = sqlite3.connect(DB_PATH, check_same_thread=False)
            cls._conn.row_factory = sqlite3.Row
            cls._init_db()
        return cls._conn

    @classmethod
    def _init_db(cls) -> None:
        con = cls._conn
        if con is None:
            return

        con.execute(
            """
            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                website TEXT,
                sector TEXT,
                notes TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                company_id INTEGER,
                role TEXT,
                email TEXT,
                phone TEXT,
                relationship_type TEXT NOT NULL
                    CHECK(relationship_type IN ('prospect','client','partner','supplier','other')),
                notes TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(company_id) REFERENCES companies(id)
            )
            """
        )
        con.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_name_nocase ON contacts(name COLLATE NOCASE)"
        )
        con.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_companies_name_nocase ON companies(name COLLATE NOCASE)"
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS interactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                contact_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                channel TEXT NOT NULL CHECK(channel IN ('email','phone','meeting','chat','other')),
                summary TEXT NOT NULL,
                created_by TEXT,
                FOREIGN KEY(contact_id) REFERENCES contacts(id)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS follow_ups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                contact_id INTEGER NOT NULL,
                due_date TEXT NOT NULL,
                description TEXT NOT NULL,
                completed INTEGER NOT NULL DEFAULT 0,
                completed_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(contact_id) REFERENCES contacts(id)
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_followups_due_completed ON follow_ups(completed, due_date)"
        )
        con.commit()

    # --- helpers -------------------------------------------------------------
    @classmethod
    def _normalize_rel_type(cls, value: str | None) -> str:
        value = (value or "").strip().lower()
        return value if value in RELATIONSHIP_TYPES else "other"

    @classmethod
    def _normalize_channel(cls, value: str | None) -> str:
        value = (value or "").strip().lower()
        return value if value in CHANNELS else "other"

    # --- companies CRUD ------------------------------------------------------
    @classmethod
    def create_company(
        cls,
        name: str,
        website: str | None = None,
        sector: str | None = None,
        notes: str | None = None,
    ) -> int:
        if not name or not name.strip():
            raise ValueError("company name is required")
        with cls._lock:
            con = cls._connection()
            cur = con.execute(
                "INSERT INTO companies (name, website, sector, notes) VALUES (?, ?, ?, ?)",
                (name.strip(), website, sector, notes),
            )
            con.commit()
            return int(cur.lastrowid)

    @classmethod
    def get_company_by_name(cls, name: str) -> dict | None:
        if not name or not name.strip():
            return None
        con = cls._connection()
        row = con.execute(
            "SELECT * FROM companies WHERE name = ? COLLATE NOCASE",
            (name.strip(),),
        ).fetchone()
        return dict(row) if row else None

    @classmethod
    def get_company(cls, company_id: int) -> dict | None:
        con = cls._connection()
        row = con.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
        return dict(row) if row else None

    @classmethod
    def update_company(cls, company_id: int, **fields) -> bool:
        allowed = {"name", "website", "sector", "notes"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return False
        sets = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [company_id]
        with cls._lock:
            con = cls._connection()
            cur = con.execute(f"UPDATE companies SET {sets} WHERE id = ?", params)
            con.commit()
            return cur.rowcount > 0

    @classmethod
    def delete_company(cls, company_id: int) -> bool:
        with cls._lock:
            con = cls._connection()
            cur = con.execute("DELETE FROM companies WHERE id = ?", (company_id,))
            con.commit()
            return cur.rowcount > 0

    @classmethod
    def upsert_company_by_name(cls, name: str) -> int | None:
        if not name or not name.strip():
            return None
        existing = cls.get_company_by_name(name)
        if existing:
            return int(existing["id"])
        try:
            return cls.create_company(name.strip())
        except sqlite3.IntegrityError:
            existing2 = cls.get_company_by_name(name)
            return int(existing2["id"]) if existing2 else None

    # --- contacts CRUD -------------------------------------------------------
    @classmethod
    def create_contact(
        cls,
        name: str,
        *,
        company_id: int | None = None,
        role: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        relationship_type: str = "other",
        notes: str | None = None,
    ) -> int:
        if not name or not name.strip():
            raise ValueError("contact name is required")
        rel = cls._normalize_rel_type(relationship_type)
        with cls._lock:
            con = cls._connection()
            cur = con.execute(
                """
                INSERT INTO contacts (name, company_id, role, email, phone, relationship_type, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (name.strip(), company_id, role, email, phone, rel, notes),
            )
            con.commit()
            return int(cur.lastrowid)

    @classmethod
    def get_contact(cls, contact_id: int) -> dict | None:
        con = cls._connection()
        row = con.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()
        return dict(row) if row else None

    @classmethod
    def get_contact_by_name(cls, name: str) -> dict | None:
        if not name or not name.strip():
            return None
        con = cls._connection()
        row = con.execute(
            "SELECT * FROM contacts WHERE name = ? COLLATE NOCASE",
            (name.strip(),),
        ).fetchone()
        return dict(row) if row else None

    @classmethod
    def list_contacts(cls, relationship_type: str | None = None) -> list[dict]:
        con = cls._connection()
        if relationship_type:
            rel = cls._normalize_rel_type(relationship_type)
            rows = con.execute(
                "SELECT * FROM contacts WHERE relationship_type = ? ORDER BY updated_at DESC, id DESC",
                (rel,),
            ).fetchall()
        else:
            rows = con.execute("SELECT * FROM contacts ORDER BY updated_at DESC, id DESC").fetchall()
        return [dict(r) for r in rows]

    @classmethod
    def update_contact(cls, contact_id: int, **fields) -> bool:
        allowed = {"name", "company_id", "role", "email", "phone", "relationship_type", "notes"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if "relationship_type" in updates:
            updates["relationship_type"] = cls._normalize_rel_type(str(updates["relationship_type"]))
        if not updates:
            return False
        updates["updated_at"] = datetime.now().isoformat(timespec="seconds")
        sets = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [contact_id]
        with cls._lock:
            con = cls._connection()
            cur = con.execute(f"UPDATE contacts SET {sets} WHERE id = ?", params)
            con.commit()
            return cur.rowcount > 0

    @classmethod
    def delete_contact(cls, contact_id: int) -> bool:
        with cls._lock:
            con = cls._connection()
            cur = con.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
            con.commit()
            return cur.rowcount > 0

    @classmethod
    def upsert_contact_by_name(
        cls,
        name: str,
        *,
        company_id: int | None = None,
        relationship_type: str = "other",
        role: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        notes: str | None = None,
    ) -> int | None:
        if not name or not name.strip():
            return None
        existing = cls.get_contact_by_name(name)
        if existing:
            update_fields = {}
            if company_id and not existing.get("company_id"):
                update_fields["company_id"] = company_id
            rel = cls._normalize_rel_type(relationship_type)
            if existing.get("relationship_type") in ("other", "", None) and rel != "other":
                update_fields["relationship_type"] = rel
            for k, v in (("role", role), ("email", email), ("phone", phone), ("notes", notes)):
                if v and not (existing.get(k) or "").strip():
                    update_fields[k] = v
            if update_fields:
                cls.update_contact(int(existing["id"]), **update_fields)
            return int(existing["id"])
        try:
            return cls.create_contact(
                name.strip(),
                company_id=company_id,
                role=role,
                email=email,
                phone=phone,
                relationship_type=relationship_type,
                notes=notes,
            )
        except sqlite3.IntegrityError:
            existing2 = cls.get_contact_by_name(name)
            return int(existing2["id"]) if existing2 else None

    # --- interactions --------------------------------------------------------
    @classmethod
    def touch_contact(cls, contact_id: int) -> None:
        ts = datetime.now().isoformat(timespec="seconds")
        with cls._lock:
            con = cls._connection()
            con.execute("UPDATE contacts SET updated_at = ? WHERE id = ?", (ts, int(contact_id)))
            con.commit()

    @classmethod
    def log_interaction(
        cls,
        contact_id: int,
        *,
        date_iso: str,
        channel: str,
        summary: str,
        created_by: str = "james",
    ) -> int:
        if not summary or not summary.strip():
            raise ValueError("summary is required")
        chan = cls._normalize_channel(channel)
        with cls._lock:
            con = cls._connection()
            cur = con.execute(
                """
                INSERT INTO interactions (contact_id, date, channel, summary, created_by)
                VALUES (?, ?, ?, ?, ?)
                """,
                (contact_id, date_iso[:10], chan, summary.strip(), created_by),
            )
            con.commit()
            cls.touch_contact(contact_id)
            return int(cur.lastrowid)

    @classmethod
    def list_interactions(cls, contact_id: int, limit: int = 20) -> list[dict]:
        con = cls._connection()
        rows = con.execute(
            "SELECT * FROM interactions WHERE contact_id = ? ORDER BY date DESC, id DESC LIMIT ?",
            (contact_id, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    @classmethod
    def recent_interactions(cls, limit: int = 10) -> list[dict]:
        con = cls._connection()
        rows = con.execute(
            """
            SELECT i.id, i.date, i.channel, i.summary, i.created_by, c.name AS contact
            FROM interactions i
            JOIN contacts c ON c.id = i.contact_id
            ORDER BY i.date DESC, i.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- follow-ups ----------------------------------------------------------
    @classmethod
    def create_follow_up(cls, contact_id: int, *, due_date: str, description: str) -> int:
        if not description or not description.strip():
            raise ValueError("description is required")
        if not due_date or not str(due_date).strip():
            raise ValueError("due_date is required")
        with cls._lock:
            con = cls._connection()
            cur = con.execute(
                """
                INSERT INTO follow_ups (contact_id, due_date, description, completed)
                VALUES (?, ?, ?, 0)
                """,
                (contact_id, str(due_date)[:10], description.strip()),
            )
            con.commit()
            cls.touch_contact(contact_id)
            return int(cur.lastrowid)

    @classmethod
    def complete_follow_up(cls, follow_up_id: int) -> bool:
        ts = datetime.now().isoformat(timespec="seconds")
        with cls._lock:
            con = cls._connection()
            cur = con.execute(
                "UPDATE follow_ups SET completed = 1, completed_at = ? WHERE id = ?",
                (ts, int(follow_up_id)),
            )
            con.commit()
            return cur.rowcount > 0

    @classmethod
    def complete_follow_up_by_hint(cls, contact_name: str, description_hint: str = "") -> dict | None:
        contact = cls.get_contact_by_name(contact_name)
        if not contact:
            return None
        cid = int(contact["id"])
        con = cls._connection()
        hint = (description_hint or "").strip()
        if hint:
            row = con.execute(
                """
                SELECT * FROM follow_ups
                WHERE contact_id = ? AND completed = 0 AND description LIKE ?
                ORDER BY due_date ASC, id ASC
                LIMIT 1
                """,
                (cid, f"%{hint}%"),
            ).fetchone()
        else:
            row = con.execute(
                """
                SELECT * FROM follow_ups
                WHERE contact_id = ? AND completed = 0
                ORDER BY due_date ASC, id ASC
                LIMIT 1
                """,
                (cid,),
            ).fetchone()
        if not row:
            return None
        fu = dict(row)
        if cls.complete_follow_up(int(fu["id"])):
            fu["completed"] = 1
            fu["completed_at"] = datetime.now().isoformat(timespec="seconds")
            return fu
        return None

    @classmethod
    def get_due_follow_ups(cls, days_ahead: int) -> list[dict]:
        today = date.today()
        limit_day = today + timedelta(days=int(days_ahead))
        con = cls._connection()
        rows = con.execute(
            """
            SELECT f.id, f.due_date, f.description, c.name AS contact
            FROM follow_ups f
            JOIN contacts c ON c.id = f.contact_id
            WHERE f.completed = 0 AND f.due_date >= ? AND f.due_date <= ?
            ORDER BY f.due_date ASC, f.id ASC
            """,
            (today.isoformat(), limit_day.isoformat()),
        ).fetchall()
        return [dict(r) for r in rows]

    @classmethod
    def get_overdue_follow_ups(cls) -> list[dict]:
        today = date.today().isoformat()
        con = cls._connection()
        rows = con.execute(
            """
            SELECT f.id, f.due_date, f.description, c.name AS contact
            FROM follow_ups f
            JOIN contacts c ON c.id = f.contact_id
            WHERE f.completed = 0 AND f.due_date < ?
            ORDER BY f.due_date ASC, f.id ASC
            """,
            (today,),
        ).fetchall()
        return [dict(r) for r in rows]

    @classmethod
    def open_follow_up_count(cls) -> int:
        con = cls._connection()
        row = con.execute("SELECT COUNT(*) AS n FROM follow_ups WHERE completed = 0").fetchone()
        return int(row["n"] if row else 0)

    @classmethod
    def urgent_follow_ups(cls, limit: int = 3) -> list[dict]:
        con = cls._connection()
        rows = con.execute(
            """
            SELECT f.due_date, f.description, c.name AS contact
            FROM follow_ups f
            JOIN contacts c ON c.id = f.contact_id
            WHERE f.completed = 0
            ORDER BY f.due_date ASC, f.id ASC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    # --- seeding -------------------------------------------------------------
    @classmethod
    def seed_from_clients(cls, client_list: list[dict]) -> int:
        inserted = 0
        if not client_list:
            return 0
        for client in client_list:
            name = (client.get("name") or "").strip()
            company = (client.get("company") or "").strip()
            email = (client.get("email") or "").strip()
            notes = (client.get("notes") or "").strip()
            if not name:
                continue
            if cls.get_contact_by_name(name):
                continue
            company_id = cls.upsert_company_by_name(company) if company else None
            try:
                cls.create_contact(
                    name,
                    company_id=company_id,
                    email=email or None,
                    relationship_type="client",
                    notes=notes or None,
                )
                inserted += 1
            except sqlite3.IntegrityError:
                continue
        return inserted


def ensure_ready() -> None:
    """Initialize the DB connection and tables."""
    CRMDB._connection()

