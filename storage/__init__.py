"""
AquaVigil / storage

Sloj trajnog cuvanja podataka.

  * schema.sql     — sema baze
  * db.py          — veza sa SQLite bazom, transakcije, paketni upis
  * repository.py  — tipizovan pristup: objekti umesto SQL-a

Baza je jedan fajl u data/aquavigil.db unutar projekta.
"""

from .db import (
    DATA_DIR,
    DEFAULT_DB_PATH,
    EXPORTS_DIR,
    PROJECT_ROOT,
    BufferedWriter,
    Database,
    get_database,
    json_field,
    now_stamp,
)
from .repository import (
    AlarmStore,
    BillingStore,
    CommandStore,
    EvidenceStore,
    FaultStore,
    HypothesisStore,
    LedgerStore,
    MetricsStore,
    NetworkStore,
    ReadingStore,
    ReportStore,
    RunStore,
    StateStore,
    Store,
    ZoneStore,
)

__all__ = [
    "PROJECT_ROOT", "DATA_DIR", "EXPORTS_DIR", "DEFAULT_DB_PATH",
    "Database", "BufferedWriter", "get_database", "json_field", "now_stamp",
    "Store", "RunStore", "NetworkStore", "ReadingStore", "StateStore", "ZoneStore",
    "FaultStore", "EvidenceStore", "HypothesisStore", "AlarmStore", "CommandStore",
    "LedgerStore", "BillingStore", "MetricsStore", "ReportStore",
]
