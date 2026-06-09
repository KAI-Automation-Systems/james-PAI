from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect SQLite schema via PRAGMA table_info.")
    parser.add_argument("db_path", type=str, help="Path to a .db file")
    args = parser.parse_args()

    db_path = Path(args.db_path)
    if not db_path.is_file():
        raise SystemExit(f"DB not found: {db_path}")

    con = sqlite3.connect(str(db_path))
    try:
        cur = con.cursor()
        tables = [
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        print("tables:", tables)
        for t in tables:
            print("\n==", t)
            cur.execute(f"PRAGMA table_info({t})")
            for row in cur.fetchall():
                print(row)
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

