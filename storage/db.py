"""
AquaVigil / storage / db.py

Sloj pristupa bazi.

Baza je jedan SQLite fajl unutar samog projekta (data/aquavigil.db),
pa nema nikakve instalacije servera — projekat se prenosi kopiranjem
foldera.

Zasto SQLite a ne server: simulacija upisuje red po red iz jedne niti,
a dashboard cita. To je tacno slucaj za koji je SQLite napravljen.
Uz WAL rezim, citanje sa dashboarda ne blokira upis iz simulacije.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

# Koren projekta: .../aquavigil
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
EXPORTS_DIR = DATA_DIR / "exports"
DEFAULT_DB_PATH = DATA_DIR / "aquavigil.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


class Database:
    """
    Tanak omotac oko sqlite3 sa nekoliko pogodnosti:

      * automatsko kreiranje foldera i primena seme
      * redovi se vracaju kao recnici, ne kao torke
      * transakcija kao kontekst
      * pomocne metode za upis modela iz core.models
      * pretvaranje upita u pandas DataFrame za dashboard

    Primer:
        db = Database()
        db.setup()
        db.insert("runs", run.to_row())
        redovi = db.query("SELECT * FROM runs WHERE status = ?", ("completed",))
    """

    def __init__(self, path: "str | Path | None" = None, read_only: bool = False) -> None:
        self.path = Path(path) if path else DEFAULT_DB_PATH
        self.read_only = read_only
        self._conn: sqlite3.Connection | None = None

    # -- veza ---------------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        """Lenja veza — otvara se pri prvoj upotrebi."""
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

            self._conn = sqlite3.connect(
                str(self.path),
                timeout=30.0,
                isolation_level=None,          # rucno upravljamo transakcijama
                check_same_thread=False,       # Streamlit koristi vise niti
            )
            self._conn.row_factory = sqlite3.Row

            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode = WAL")     # citanje ne blokira upis
            cur.execute("PRAGMA synchronous = NORMAL")   # brzi upis, dovoljno bezbedno
            cur.execute("PRAGMA foreign_keys = ON")
            cur.execute("PRAGMA temp_store = MEMORY")
            cur.close()

        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- sema ---------------------------------------------------------------

    def setup(self) -> "Database":
        """Primenjuje schema.sql. Bezbedno je pozvati vise puta."""
        if not SCHEMA_PATH.exists():
            raise FileNotFoundError(f"Nedostaje fajl seme: {SCHEMA_PATH}")
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        return self

    def reset(self) -> "Database":
        """Brise bazu u celini i pravi je iznova. Koristi se pre cistog pokretanja."""
        self.close()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists():
                candidate.unlink()
        return self.setup()

    def drop_run(self, run_id: str) -> None:
        """
        Brise jedno pokretanje sa svim pripadajucim podacima.

        Zahvaljujuci ON DELETE CASCADE dovoljno je obrisati red iz runs.
        """
        self.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))

    # -- transakcije --------------------------------------------------------

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """
        Grupise vise upisa u jednu transakciju.

        Bez ovoga svaki INSERT ide kao zasebna transakcija, sto pri
        desetinama hiljada ocitavanja usporava upis i po sto puta.
        """
        conn = self.conn
        conn.execute("BEGIN")
        try:
            yield conn
        except Exception:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    # -- osnovne operacije --------------------------------------------------

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> sqlite3.Cursor:
        return self.conn.executemany(sql, list(rows))

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Upit koji vraca listu recnika."""
        cur = self.conn.execute(sql, params)
        rows = [dict(row) for row in cur.fetchall()]
        cur.close()
        return rows

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        cur = self.conn.execute(sql, params)
        row = cur.fetchone()
        cur.close()
        return dict(row) if row is not None else None

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        """Prva kolona prvog reda — za COUNT, SUM, MAX i slicno."""
        cur = self.conn.execute(sql, params)
        row = cur.fetchone()
        cur.close()
        return row[0] if row is not None else None

    def df(self, sql: str, params: Sequence[Any] = ()):
        """Rezultat upita kao pandas DataFrame. Uvoz je lokalan radi brzeg starta."""
        import pandas as pd
        return pd.read_sql_query(sql, self.conn, params=tuple(params))

    # -- upis modela --------------------------------------------------------

    def insert(self, table: str, row: dict[str, Any], replace: bool = False) -> None:
        """Upis jednog reda iz recnika koji vraca model.to_row()."""
        self._insert_many(table, [row], replace)

    def insert_many(self, table: str, rows: Sequence[dict[str, Any]], replace: bool = False) -> int:
        """Grupni upis unutar jedne transakcije."""
        rows = list(rows)
        if not rows:
            return 0
        with self.transaction():
            self._insert_many(table, rows, replace)
        return len(rows)

    def _insert_many(self, table: str, rows: Sequence[dict[str, Any]], replace: bool) -> None:
        columns = list(rows[0].keys())
        placeholders = ", ".join("?" for _ in columns)
        verb = "INSERT OR REPLACE" if replace else "INSERT"
        sql = f"{verb} INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
        self.conn.executemany(sql, [tuple(row.get(col) for col in columns) for row in rows])

    def update(self, table: str, values: dict[str, Any], where: str, params: Sequence[Any]) -> int:
        assignments = ", ".join(f"{col} = ?" for col in values)
        sql = f"UPDATE {table} SET {assignments} WHERE {where}"
        cur = self.conn.execute(sql, (*values.values(), *params))
        count = cur.rowcount
        cur.close()
        return count

    # -- dijagnostika -------------------------------------------------------

    def tables(self) -> list[str]:
        return [
            row["name"]
            for row in self.query(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]

    def row_counts(self) -> dict[str, int]:
        """Broj redova po tabeli — prikazuje se na stranici Izvestaji."""
        return {table: int(self.scalar(f"SELECT COUNT(*) FROM {table}") or 0) for table in self.tables()}

    def size_mb(self) -> float:
        return self.path.stat().st_size / (1024 * 1024) if self.path.exists() else 0.0

    def vacuum(self) -> None:
        """Sazima bazu posle brisanja pokretanja."""
        self.conn.execute("VACUUM")

    def __repr__(self) -> str:
        return f"Database({self.path}, {self.size_mb():.2f} MB)"


class BufferedWriter:
    """
    Sakuplja redove i upisuje ih u paketima.

    Jedno pokretanje simulacije proizvede desetine hiljada ocitavanja.
    Upis reda po reda bi trajao minutima; sa paketom od 500 redova
    upis traje sekundu-dve.

    Primer:
        writer = BufferedWriter(db, "readings", batch_size=500)
        for reading in ocitavanja:
            writer.add(reading.to_row())
        writer.flush()
    """

    def __init__(self, db: Database, table: str, batch_size: int = 500, replace: bool = False) -> None:
        self.db = db
        self.table = table
        self.batch_size = batch_size
        self.replace = replace
        self._buffer: list[dict[str, Any]] = []
        self.written = 0

    def add(self, row: dict[str, Any]) -> None:
        self._buffer.append(row)
        if len(self._buffer) >= self.batch_size:
            self.flush()

    def extend(self, rows: Iterable[dict[str, Any]]) -> None:
        for row in rows:
            self.add(row)

    def flush(self) -> int:
        if not self._buffer:
            return 0
        count = self.db.insert_many(self.table, self._buffer, replace=self.replace)
        self.written += count
        self._buffer.clear()
        return count

    def __enter__(self) -> "BufferedWriter":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.flush()

    def __len__(self) -> int:
        return len(self._buffer)


# ---------------------------------------------------------------------------
# Pomocne funkcije
# ---------------------------------------------------------------------------

def json_field(value: Any, fallback: Any = None) -> Any:
    """Bezbedno citanje JSON kolone iz baze."""
    if value is None or value == "":
        return fallback if fallback is not None else {}
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return fallback if fallback is not None else {}


def now_stamp() -> str:
    """Stvarno vreme — koristi se samo za metapodatke (kada je pokretanje izvrseno)."""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def get_database(path: "str | Path | None" = None, fresh: bool = False) -> Database:
    """Otvara bazu i primenjuje semu. Glavna ulazna tacka za ostale module."""
    db = Database(path)
    return db.reset() if fresh else db.setup()
