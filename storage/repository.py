"""
AquaVigil / storage / repository.py

Tipizovan pristup podacima.

Ostali moduli ne pisu SQL. Oni rade sa objektima iz core.models, a ovaj
sloj brine o prevodjenju u redove baze i nazad. Time se SQL drzi na
jednom mestu, pa promena seme ne razbija ceo projekat.

Ulazna tacka je klasa Store, koja objedinjuje sva pojedinacna skladista.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Iterable, Sequence

from core.enums import AlarmStatus, CauseType, CommandStatus, DetectorId, RunStatus
from core.models import (
    Alarm,
    Command,
    DeviceState,
    Evidence,
    Hypothesis,
    InjectedFault,
    Meter,
    Reading,
    Run,
    Zone,
    ZoneSnapshot,
)

from .db import BufferedWriter, Database, now_stamp

ISO = "%Y-%m-%dT%H:%M:%S"


def _ts(value: "datetime | str") -> str:
    return value.strftime(ISO) if isinstance(value, datetime) else str(value)


class _Base:
    def __init__(self, db: Database) -> None:
        self.db = db


# ---------------------------------------------------------------------------
# Pokretanja
# ---------------------------------------------------------------------------

class RunStore(_Base):

    def create(self, run: Run) -> Run:
        run.started_at = run.started_at or datetime.now()
        run.status = RunStatus.RUNNING
        self.db.insert("runs", run.to_row(), replace=True)
        return run

    def finish(self, run_id: str, status: RunStatus = RunStatus.COMPLETED,
               summary: dict[str, Any] | None = None) -> None:
        self.db.update(
            "runs",
            {
                "status": str(status),
                "finished_at": now_stamp(),
                "summary": json.dumps(summary or {}, ensure_ascii=False, default=str),
            },
            "run_id = ?",
            (run_id,),
        )

    def get(self, run_id: str) -> Run | None:
        row = self.db.query_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        return Run.from_row(row) if row else None

    def latest(self) -> Run | None:
        row = self.db.query_one("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1")
        return Run.from_row(row) if row else None

    def list_all(self, limit: int = 100) -> list[Run]:
        rows = self.db.query("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,))
        return [Run.from_row(row) for row in rows]

    def overview_df(self):
        """Tabela svih pokretanja za stranicu Poredjenje."""
        return self.db.df("SELECT * FROM v_run_overview ORDER BY sim_start DESC")

    def delete(self, run_id: str) -> None:
        self.db.drop_run(run_id)


# ---------------------------------------------------------------------------
# Staticki opis mreze
# ---------------------------------------------------------------------------

class NetworkStore(_Base):

    def save_zones(self, zones: Iterable[Zone]) -> int:
        return self.db.insert_many("zones", [z.to_row() for z in zones], replace=True)

    def save_meters(self, meters: Iterable[Meter]) -> int:
        return self.db.insert_many("meters", [m.to_row() for m in meters], replace=True)

    def zones(self) -> list[Zone]:
        return [Zone.from_row(r) for r in self.db.query("SELECT * FROM zones ORDER BY zone_id")]

    def meters(self, zone_id: str | None = None) -> list[Meter]:
        if zone_id:
            rows = self.db.query("SELECT * FROM meters WHERE zone_id = ? ORDER BY meter_id", (zone_id,))
        else:
            rows = self.db.query("SELECT * FROM meters ORDER BY meter_id")
        return [Meter.from_row(r) for r in rows]

    def meter(self, meter_id: str) -> Meter | None:
        row = self.db.query_one("SELECT * FROM meters WHERE meter_id = ?", (meter_id,))
        return Meter.from_row(row) if row else None

    def directory_df(self):
        """Spisak svih mernih mesta sa nazivom zone — za mapu i tabele."""
        return self.db.df("SELECT * FROM v_meter_directory ORDER BY zone_id, meter_id")

    def set_target_pressure(self, zone_id: str, bar: float) -> None:
        """Menja je kontrolni sloj kada optimizuje pritisak (modul 8)."""
        self.db.update("zones", {"target_pressure_bar": bar}, "zone_id = ?", (zone_id,))


# ---------------------------------------------------------------------------
# Merenja
# ---------------------------------------------------------------------------

class ReadingStore(_Base):

    def writer(self, batch_size: int = 500) -> BufferedWriter:
        """Paketni upisivac — obavezan pri simulaciji, zbog broja ocitavanja."""
        return BufferedWriter(self.db, "readings", batch_size=batch_size)

    def add(self, reading: Reading) -> None:
        self.db.insert("readings", reading.to_row())

    def add_many(self, readings: Sequence[Reading]) -> int:
        return self.db.insert_many("readings", [r.to_row() for r in readings])

    def for_meter(self, run_id: str, meter_id: str,
                  since: "datetime | str | None" = None,
                  until: "datetime | str | None" = None,
                  limit: int | None = None) -> list[Reading]:
        sql = "SELECT * FROM readings WHERE run_id = ? AND meter_id = ?"
        params: list[Any] = [run_id, meter_id]
        if since is not None:
            sql += " AND ts >= ?"
            params.append(_ts(since))
        if until is not None:
            sql += " AND ts <= ?"
            params.append(_ts(until))
        sql += " ORDER BY ts"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [Reading.from_row(r) for r in self.db.query(sql, params)]

    def latest_for_meter(self, run_id: str, meter_id: str) -> Reading | None:
        row = self.db.query_one(
            "SELECT * FROM readings WHERE run_id = ? AND meter_id = ? ORDER BY ts DESC LIMIT 1",
            (run_id, meter_id),
        )
        return Reading.from_row(row) if row else None

    def at_time(self, run_id: str, ts: "datetime | str") -> list[Reading]:
        rows = self.db.query(
            "SELECT * FROM readings WHERE run_id = ? AND ts = ? ORDER BY meter_id",
            (run_id, _ts(ts)),
        )
        return [Reading.from_row(r) for r in rows]

    def df(self, run_id: str, meter_id: str | None = None):
        if meter_id:
            return self.db.df(
                "SELECT * FROM readings WHERE run_id = ? AND meter_id = ? ORDER BY ts",
                (run_id, meter_id),
            )
        return self.db.df("SELECT * FROM readings WHERE run_id = ? ORDER BY ts", (run_id,))

    def night_flow_df(self, run_id: str, from_hour: int = 2, to_hour: int = 4):
        """
        Nocni protok po brojilu i danu — neposredan ulaz za detektor D1.

        U prozoru 02-04h legitimna potrosnja pada na nulu, pa svaki
        preostali protok ukazuje na curenje.
        """
        return self.db.df(
            """
            SELECT meter_id,
                   substr(ts, 1, 10)                AS dan,
                   MIN(flow_lph)                    AS min_lph,
                   AVG(flow_lph)                    AS avg_lph,
                   COUNT(*)                         AS uzoraka
            FROM readings
            WHERE run_id = ?
              AND CAST(substr(ts, 12, 2) AS INTEGER) >= ?
              AND CAST(substr(ts, 12, 2) AS INTEGER) <  ?
            GROUP BY meter_id, dan
            ORDER BY meter_id, dan
            """,
            (run_id, from_hour, to_hour),
        )

    def consumption_by_meter(self, run_id: str) -> dict[str, float]:
        rows = self.db.query(
            "SELECT meter_id, SUM(interval_liters) / 1000.0 AS m3 "
            "FROM readings WHERE run_id = ? GROUP BY meter_id",
            (run_id,),
        )
        return {r["meter_id"]: float(r["m3"] or 0.0) for r in rows}

    def count(self, run_id: str) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM readings WHERE run_id = ?", (run_id,)) or 0)


class StateStore(_Base):

    def writer(self, batch_size: int = 500) -> BufferedWriter:
        return BufferedWriter(self.db, "device_state", batch_size=batch_size, replace=True)

    def save(self, state: DeviceState) -> None:
        self.db.insert("device_state", state.to_row(), replace=True)

    def latest(self, run_id: str, meter_id: str) -> DeviceState | None:
        row = self.db.query_one(
            "SELECT * FROM device_state WHERE run_id = ? AND meter_id = ? ORDER BY ts DESC LIMIT 1",
            (run_id, meter_id),
        )
        return DeviceState.from_row(row) if row else None

    def battery_df(self, run_id: str):
        """Kretanje baterije svih uredjaja — stranica Energija."""
        return self.db.df(
            "SELECT ts, meter_id, battery_pct, mode, report_interval_min, packets_sent "
            "FROM device_state WHERE run_id = ? ORDER BY ts",
            (run_id,),
        )

    def final_battery(self, run_id: str) -> dict[str, float]:
        rows = self.db.query(
            """
            SELECT meter_id, battery_pct FROM device_state
            WHERE run_id = ? AND ts = (
                SELECT MAX(ts) FROM device_state s2
                WHERE s2.run_id = device_state.run_id AND s2.meter_id = device_state.meter_id
            )
            """,
            (run_id,),
        )
        return {r["meter_id"]: float(r["battery_pct"]) for r in rows}


class ZoneStore(_Base):

    def writer(self, batch_size: int = 200) -> BufferedWriter:
        return BufferedWriter(self.db, "zone_snapshots", batch_size=batch_size, replace=True)

    def save(self, snapshot: ZoneSnapshot) -> None:
        self.db.insert("zone_snapshots", snapshot.to_row(), replace=True)

    def series(self, run_id: str, zone_id: str) -> list[ZoneSnapshot]:
        rows = self.db.query(
            "SELECT * FROM zone_snapshots WHERE run_id = ? AND zone_id = ? ORDER BY ts",
            (run_id, zone_id),
        )
        return [ZoneSnapshot.from_row(r) for r in rows]

    def balance_df(self, run_id: str):
        """Bilans svih zona kroz vreme — stranica Pregled i detektor D3."""
        return self.db.df(
            "SELECT ts, zone_id, inlet_m3, billed_m3, loss_m3, loss_ratio, "
            "avg_pressure_bar, min_pressure_bar FROM zone_snapshots "
            "WHERE run_id = ? ORDER BY ts",
            (run_id,),
        )

    def total_loss(self, run_id: str) -> dict[str, float]:
        rows = self.db.query(
            "SELECT zone_id, SUM(loss_m3) AS gubitak, SUM(inlet_m3) AS ulaz "
            "FROM zone_snapshots WHERE run_id = ? GROUP BY zone_id",
            (run_id,),
        )
        return {
            r["zone_id"]: (float(r["gubitak"] or 0) / float(r["ulaz"]) if r["ulaz"] else 0.0)
            for r in rows
        }


# ---------------------------------------------------------------------------
# Prava istina
# ---------------------------------------------------------------------------

class FaultStore(_Base):
    """
    Pristup ubacenim kvarovima.

    Namerno je odvojen od ostalih skladista: nijedan detektor ne sme da
    ga uveze. Koriste ga samo simulacija (pri ubacivanju) i evaluation
    (pri oceni tacnosti).
    """

    def add(self, fault: InjectedFault) -> None:
        self.db.insert("injected_faults", fault.to_row())

    def add_many(self, faults: Iterable[InjectedFault]) -> int:
        return self.db.insert_many("injected_faults", [f.to_row() for f in faults])

    def for_run(self, run_id: str) -> list[InjectedFault]:
        rows = self.db.query(
            "SELECT * FROM injected_faults WHERE run_id = ? ORDER BY start_ts", (run_id,)
        )
        return [InjectedFault.from_row(r) for r in rows]

    def active_at(self, run_id: str, ts: datetime) -> list[InjectedFault]:
        return [f for f in self.for_run(run_id) if f.is_active(ts)]

    def df(self, run_id: str):
        return self.db.df(
            "SELECT fault, target_id, start_ts, end_ts, magnitude, description "
            "FROM injected_faults WHERE run_id = ? ORDER BY start_ts",
            (run_id,),
        )


# ---------------------------------------------------------------------------
# Dokazi i arbitraza
# ---------------------------------------------------------------------------

class EvidenceStore(_Base):

    def writer(self, batch_size: int = 300) -> BufferedWriter:
        return BufferedWriter(self.db, "evidence", batch_size=batch_size)

    def add(self, evidence: Evidence) -> None:
        self.db.insert("evidence", evidence.to_row())

    def add_many(self, items: Iterable[Evidence]) -> int:
        return self.db.insert_many("evidence", [e.to_row() for e in items])

    def for_subject(self, run_id: str, subject_id: str,
                    since: "datetime | str | None" = None) -> list[Evidence]:
        sql = "SELECT * FROM evidence WHERE run_id = ? AND subject_id = ?"
        params: list[Any] = [run_id, subject_id]
        if since is not None:
            sql += " AND ts >= ?"
            params.append(_ts(since))
        sql += " ORDER BY ts"
        return [Evidence.from_row(r) for r in self.db.query(sql, params)]

    def by_ids(self, evidence_ids: Sequence[str]) -> list[Evidence]:
        if not evidence_ids:
            return []
        marks = ", ".join("?" for _ in evidence_ids)
        rows = self.db.query(f"SELECT * FROM evidence WHERE evidence_id IN ({marks})", list(evidence_ids))
        return [Evidence.from_row(r) for r in rows]

    def by_detector(self, run_id: str, detector: DetectorId) -> list[Evidence]:
        rows = self.db.query(
            "SELECT * FROM evidence WHERE run_id = ? AND detector = ? ORDER BY ts",
            (run_id, str(detector)),
        )
        return [Evidence.from_row(r) for r in rows]

    def activity_df(self, run_id: str):
        """Koliko je koji detektor emitovao dokaza — stranica Detektori."""
        return self.db.df(
            "SELECT detector, COUNT(*) AS dokaza, AVG(strength) AS prosecna_jacina, "
            "MAX(strength) AS najjaci FROM evidence WHERE run_id = ? GROUP BY detector",
            (run_id,),
        )


class HypothesisStore(_Base):

    def writer(self, batch_size: int = 200) -> BufferedWriter:
        return BufferedWriter(self.db, "hypotheses", batch_size=batch_size)

    def add(self, hypothesis: Hypothesis) -> None:
        self.db.insert("hypotheses", hypothesis.to_row())

    def add_many(self, items: Iterable[Hypothesis]) -> int:
        return self.db.insert_many("hypotheses", [h.to_row() for h in items])

    def get(self, hypothesis_id: str) -> Hypothesis | None:
        row = self.db.query_one("SELECT * FROM hypotheses WHERE hypothesis_id = ?", (hypothesis_id,))
        return Hypothesis.from_row(row) if row else None

    def for_subject(self, run_id: str, subject_id: str) -> list[Hypothesis]:
        rows = self.db.query(
            "SELECT * FROM hypotheses WHERE run_id = ? AND subject_id = ? ORDER BY ts",
            (run_id, subject_id),
        )
        return [Hypothesis.from_row(r) for r in rows]

    def first_detection(self, run_id: str, subject_id: str, cause: CauseType,
                        min_confidence: float = 0.5) -> Hypothesis | None:
        """
        Prva presuda koja je pogodila zadati uzrok.

        Odavde se racuna kasnjenje detekcije: razlika izmedju ovog
        trenutka i pocetka kvara iz injected_faults.
        """
        row = self.db.query_one(
            "SELECT * FROM hypotheses WHERE run_id = ? AND subject_id = ? "
            "AND top_cause = ? AND confidence >= ? ORDER BY ts LIMIT 1",
            (run_id, subject_id, str(cause), min_confidence),
        )
        return Hypothesis.from_row(row) if row else None

    def cause_summary_df(self, run_id: str):
        return self.db.df(
            "SELECT top_cause, COUNT(*) AS presuda, AVG(confidence) AS prosecno_poverenje, "
            "AVG(conflict) AS prosecan_sukob FROM hypotheses WHERE run_id = ? "
            "GROUP BY top_cause ORDER BY presuda DESC",
            (run_id,),
        )

    def timeline_df(self, run_id: str):
        return self.db.df(
            "SELECT ts, subject_id, top_cause, confidence, conflict, margin "
            "FROM hypotheses WHERE run_id = ? ORDER BY ts",
            (run_id,),
        )


# ---------------------------------------------------------------------------
# Alarmi i komande
# ---------------------------------------------------------------------------

class AlarmStore(_Base):

    def add(self, alarm: Alarm) -> None:
        self.db.insert("alarms", alarm.to_row())

    def open_alarms(self, run_id: str) -> list[Alarm]:
        rows = self.db.query(
            "SELECT * FROM alarms WHERE run_id = ? AND status = 'open' ORDER BY ts DESC",
            (run_id,),
        )
        return [Alarm.from_row(r) for r in rows]

    def set_status(self, alarm_id: str, status: AlarmStatus, ts: datetime | None = None) -> None:
        values: dict[str, Any] = {"status": str(status)}
        if status in {AlarmStatus.RESOLVED, AlarmStatus.DISMISSED}:
            values["resolved_ts"] = _ts(ts) if ts else now_stamp()
        self.db.update("alarms", values, "alarm_id = ?", (alarm_id,))

    def exists_open(self, run_id: str, subject_id: str, cause: CauseType) -> bool:
        """Sprecava da isti dogadjaj proizvede stotine istovetnih alarma."""
        count = self.db.scalar(
            "SELECT COUNT(*) FROM alarms WHERE run_id = ? AND subject_id = ? "
            "AND cause = ? AND status = 'open'",
            (run_id, subject_id, str(cause)),
        )
        return bool(count)

    def df(self, run_id: str):
        return self.db.df(
            "SELECT ts, subject_id, cause, severity, status, confidence, title "
            "FROM alarms WHERE run_id = ? ORDER BY ts DESC",
            (run_id,),
        )


class CommandStore(_Base):

    def add(self, command: Command) -> None:
        self.db.insert("commands", command.to_row())

    def pending_for(self, run_id: str, target_id: str) -> list[Command]:
        rows = self.db.query(
            "SELECT * FROM commands WHERE run_id = ? AND target_id = ? "
            "AND status = 'pending' ORDER BY ts",
            (run_id, target_id),
        )
        return [Command.from_row(r) for r in rows]

    def mark(self, command_id: str, status: CommandStatus, ts: datetime | None = None) -> None:
        values: dict[str, Any] = {"status": str(status)}
        if status == CommandStatus.EXECUTED:
            values["executed_ts"] = _ts(ts) if ts else now_stamp()
        self.db.update("commands", values, "command_id = ?", (command_id,))

    def df(self, run_id: str):
        return self.db.df(
            "SELECT ts, target_id, command, status, reason, params "
            "FROM commands WHERE run_id = ? ORDER BY ts DESC",
            (run_id,),
        )


# ---------------------------------------------------------------------------
# Integritet zapisa
# ---------------------------------------------------------------------------

class LedgerStore(_Base):
    """
    Lanac heseva nad zapisima.

    Svaka stavka nosi hes prethodne. Ako neko naknadno izmeni ili obrise
    red u bazi, lanac se prekida i verify() to prijavljuje. Time se
    dokazuje da ocitavanja nisu menjana posle upisa — sto je kod
    obracuna potrosnje i sumnje na kradju bitno.
    """

    GENESIS = "0" * 64

    @staticmethod
    def _sha(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def append(self, run_id: str, ts: "datetime | str", entry_kind: str,
               ref_id: str, payload: dict[str, Any]) -> str:
        prev = self.db.query_one(
            "SELECT chain_sha FROM ledger WHERE run_id = ? ORDER BY seq DESC LIMIT 1", (run_id,)
        )
        prev_sha = prev["chain_sha"] if prev else self.GENESIS
        payload_sha = self._sha(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str))
        chain_sha = self._sha(prev_sha + payload_sha)

        self.db.insert(
            "ledger",
            {
                "run_id": run_id,
                "ts": _ts(ts),
                "entry_kind": entry_kind,
                "ref_id": ref_id,
                "payload_sha": payload_sha,
                "prev_sha": prev_sha,
                "chain_sha": chain_sha,
            },
        )
        return chain_sha

    def verify(self, run_id: str) -> dict[str, Any]:
        """Provera celovitosti lanca. Vraca nalaz za stranicu Bezbednost."""
        rows = self.db.query(
            "SELECT seq, payload_sha, prev_sha, chain_sha FROM ledger "
            "WHERE run_id = ? ORDER BY seq",
            (run_id,),
        )
        expected_prev = self.GENESIS
        for row in rows:
            if row["prev_sha"] != expected_prev:
                return {"ispravan": False, "prekid_na": row["seq"], "razlog": "prekinut lanac",
                        "provereno": len(rows)}
            if self._sha(row["prev_sha"] + row["payload_sha"]) != row["chain_sha"]:
                return {"ispravan": False, "prekid_na": row["seq"], "razlog": "neispravan hes",
                        "provereno": len(rows)}
            expected_prev = row["chain_sha"]
        return {"ispravan": True, "prekid_na": None, "razlog": "", "provereno": len(rows)}

    def count(self, run_id: str) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM ledger WHERE run_id = ?", (run_id,)) or 0)


# ---------------------------------------------------------------------------
# Obracun, ocena, izvestaji
# ---------------------------------------------------------------------------

class BillingStore(_Base):

    def save(self, run_id: str, meter_id: str, period_start: "datetime | str",
             period_end: "datetime | str", consumed_m3: float, forecast_m3: float = 0.0,
             amount_rsd: float = 0.0, tariff_id: str = "T1",
             anomaly: bool = False, note: str = "") -> None:
        self.db.insert(
            "billing",
            {
                "run_id": run_id, "meter_id": meter_id,
                "period_start": _ts(period_start), "period_end": _ts(period_end),
                "consumed_m3": round(consumed_m3, 4), "forecast_m3": round(forecast_m3, 4),
                "amount_rsd": round(amount_rsd, 2), "tariff_id": tariff_id,
                "anomaly_flag": int(anomaly), "note": note,
            },
            replace=True,
        )

    def df(self, run_id: str):
        return self.db.df(
            "SELECT * FROM billing WHERE run_id = ? ORDER BY meter_id, period_start", (run_id,)
        )


class MetricsStore(_Base):

    def save(self, run_id: str, metric: str, value: float,
             scope: str = "run", detail: dict[str, Any] | None = None) -> None:
        self.db.insert(
            "evaluation_metrics",
            {
                "run_id": run_id, "metric": metric, "scope": scope,
                "value": float(value),
                "detail": json.dumps(detail or {}, ensure_ascii=False, default=str),
            },
            replace=True,
        )

    def save_many(self, run_id: str, metrics: dict[str, float], scope: str = "run") -> None:
        for name, value in metrics.items():
            self.save(run_id, name, value, scope=scope)

    def get(self, run_id: str, metric: str, scope: str = "run") -> float | None:
        row = self.db.query_one(
            "SELECT value FROM evaluation_metrics WHERE run_id = ? AND metric = ? AND scope = ?",
            (run_id, metric, scope),
        )
        return float(row["value"]) if row else None

    def df(self, run_id: str | None = None):
        if run_id:
            return self.db.df("SELECT * FROM evaluation_metrics WHERE run_id = ?", (run_id,))
        return self.db.df("SELECT * FROM evaluation_metrics")

    def compare_df(self, metric: str):
        """Isti pokazatelj kroz sva pokretanja — stranica Poredjenje."""
        return self.db.df(
            "SELECT m.run_id, r.scenario, r.label, m.scope, m.value "
            "FROM evaluation_metrics m JOIN runs r ON r.run_id = m.run_id "
            "WHERE m.metric = ? ORDER BY m.value DESC",
            (metric,),
        )


class ReportStore(_Base):

    def register(self, report_id: str, kind: str, title: str, path: str,
                 run_id: str | None = None, meta: dict[str, Any] | None = None) -> None:
        self.db.insert(
            "reports",
            {
                "report_id": report_id, "run_id": run_id, "created_at": now_stamp(),
                "kind": kind, "title": title, "path": path,
                "meta": json.dumps(meta or {}, ensure_ascii=False, default=str),
            },
            replace=True,
        )

    def list_all(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM reports ORDER BY created_at DESC LIMIT ?", (limit,))


# ---------------------------------------------------------------------------
# Objedinjeni pristup
# ---------------------------------------------------------------------------

class Store:
    """
    Jedinstvena ulazna tacka za rad sa podacima.

    Primer:
        store = Store()
        store.runs.create(run)
        store.network.save_meters(meters)
        with store.readings.writer() as w:
            w.add(reading.to_row())
    """

    def __init__(self, db: Database | None = None, path: Any = None, fresh: bool = False) -> None:
        if db is None:
            from .db import get_database
            db = get_database(path, fresh=fresh)
        self.db = db

        self.runs = RunStore(db)
        self.network = NetworkStore(db)
        self.readings = ReadingStore(db)
        self.states = StateStore(db)
        self.zones = ZoneStore(db)
        self.faults = FaultStore(db)
        self.evidence = EvidenceStore(db)
        self.hypotheses = HypothesisStore(db)
        self.alarms = AlarmStore(db)
        self.commands = CommandStore(db)
        self.ledger = LedgerStore(db)
        self.billing = BillingStore(db)
        self.metrics = MetricsStore(db)
        self.reports = ReportStore(db)

    def close(self) -> None:
        self.db.close()

    def stats(self) -> dict[str, int]:
        return self.db.row_counts()

    def __repr__(self) -> str:
        return f"Store({self.db.path.name}, {self.db.size_mb():.2f} MB)"
