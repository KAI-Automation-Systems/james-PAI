"""SQLite store for the Austrian Einnahmen-Ausgaben-Rechnung (EAR).

KAI Automation Systems is a Kleinunternehmer (§6 Abs. 1 Z 27 UStG): no VAT is
charged, so transactions store gross amounts only.
"""

from __future__ import annotations

import sqlite3

import config

DB_PATH = config.ACCOUNTING_DB_PATH

EXPENSE_CATEGORIES = [
    "Büro & Verwaltung",
    "Marketing & Werbung",
    "IT & Software",
    "Fahrtkosten",
    "Kommunikation",
    "Beratung & Weiterbildung",
    "Versicherungen",
    "Sonstige Betriebsausgaben",
]

INCOME_CATEGORIES = [
    "Honorare & Dienstleistungen",
    "Sonstige Einnahmen",
]


class AccountingDB:
    def __init__(self) -> None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('income', 'expense')),
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                amount REAL NOT NULL,
                beleg_nr TEXT,
                payment_method TEXT CHECK(payment_method IN ('bank', 'cash', 'card', 'unknown')),
                notes TEXT,
                counterparty TEXT,
                file_path TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        self._conn.commit()

    def save_transaction(
        self,
        date: str,
        type: str,
        category: str,
        description: str,
        amount: float,
        beleg_nr: str | None = None,
        payment_method: str = "unknown",
        notes: str | None = None,
        counterparty: str | None = None,
        file_path: str | None = None,
    ) -> int:
        cursor = self._conn.execute(
            """
            INSERT INTO transactions
                (date, type, category, description, amount, beleg_nr,
                 payment_method, notes, counterparty, file_path)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                date,
                type,
                category,
                description,
                float(amount),
                beleg_nr,
                payment_method if payment_method in ("bank", "cash", "card", "unknown") else "unknown",
                notes,
                counterparty,
                file_path,
            ),
        )
        self._conn.commit()
        return cursor.lastrowid

    def get_transactions(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        type: str | None = None,
    ) -> list[dict]:
        conditions: list[str] = []
        params: list[str] = []
        if start_date is not None:
            conditions.append("date >= ?")
            params.append(start_date)
        if end_date is not None:
            conditions.append("date <= ?")
            params.append(end_date)
        if type is not None:
            conditions.append("type = ?")
            params.append(type)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        cursor = self._conn.execute(
            f"SELECT * FROM transactions {where} ORDER BY date DESC, id DESC",
            params,
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_summary(self, start_date: str, end_date: str) -> dict:
        def _total(tx_type: str) -> float:
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(amount), 0) AS total FROM transactions
                WHERE type = ? AND date >= ? AND date <= ?
                """,
                (tx_type, start_date, end_date),
            ).fetchone()
            return float(row["total"])

        total_income = _total("income")
        total_expenses = _total("expense")
        return {
            "total_income": total_income,
            "total_expenses": total_expenses,
            "net": total_income - total_expenses,
            "period": {"from": start_date, "to": end_date},
        }

    def category_breakdown(self, start_date: str, end_date: str, type: str) -> list[dict]:
        cursor = self._conn.execute(
            """
            SELECT category, COALESCE(SUM(amount), 0) AS total, COUNT(*) AS count
            FROM transactions
            WHERE type = ? AND date >= ? AND date <= ?
            GROUP BY category ORDER BY total DESC
            """,
            (type, start_date, end_date),
        )
        return [dict(row) for row in cursor.fetchall()]

    def year_to_date_income(self, year: int) -> float:
        row = self._conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS total FROM transactions
            WHERE type = 'income' AND date >= ? AND date <= ?
            """,
            (f"{year}-01-01", f"{year}-12-31"),
        ).fetchone()
        return float(row["total"])

    def update_file_path(self, transaction_id: int, file_path: str) -> None:
        self._conn.execute(
            "UPDATE transactions SET file_path = ? WHERE id = ?",
            (file_path, transaction_id),
        )
        self._conn.commit()
