"""
AquaVigil / core / models.py

Podatkovni modeli koji putuju kroz sistem.

Sve klase su dataclass strukture sa dve zajednicke sposobnosti:
  * to_row()   — recnik spreman za upis u SQLite (slozena polja u JSON)
  * from_row() — rekonstrukcija iz reda baze

Namerno se ne koristi ORM: sema je mala, a eksplicitno preslikavanje
cini tok podataka providnim, sto je vazno za odbranu projekta.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Iterable

from .enums import (
    AlarmStatus,
    CauseType,
    CommandStatus,
    CommandType,
    DetectorId,
    DeviceMode,
    FaultType,
    LinkTechnology,
    MeterKind,
    ReadingQuality,
    RunStatus,
    Severity,
    ValveState,
)

# ---------------------------------------------------------------------------
# Pomocne funkcije
# ---------------------------------------------------------------------------

ISO = "%Y-%m-%dT%H:%M:%S"


def new_id(prefix: str) -> str:
    """Kratak citljiv identifikator, npr. 'ev_9f3c2a71b0d4'. 12 hex znakova: verovatnoca kolizije pri 100.000 zapisa ispod 1e-5.."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _dt_out(value: datetime | None) -> str | None:
    return value.strftime(ISO) if value is not None else None


def _dt_in(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    return datetime.strptime(str(value)[:19], ISO)


def _json_out(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _json_in(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def encode_causes(masses: dict[frozenset[CauseType], float]) -> str:
    """
    Pretvara Dempster-Shafer raspodelu masa u JSON.

    Kljuc je skup hipoteza, pa se serijalizuje kao sortirana lista imena
    spojena znakom '|'. Primer: 'household_leak|network_leak' oznacava
    masu dodeljenu tvrdnji "jedno od to dvoje, ne znam koje".
    """
    plain = {
        "|".join(sorted(c.value for c in subset)): round(float(mass), 6)
        for subset, mass in masses.items()
    }
    return _json_out(plain)


def decode_causes(raw: Any) -> dict[frozenset[CauseType], float]:
    """Obrnuto od encode_causes()."""
    plain = _json_in(raw, {})
    result: dict[frozenset[CauseType], float] = {}
    for key, mass in plain.items():
        subset = frozenset(CauseType.parse(part) for part in key.split("|") if part)
        result[subset] = float(mass)
    return result


# ---------------------------------------------------------------------------
# Staticki opis sistema
# ---------------------------------------------------------------------------

@dataclass
class Zone:
    """DMA zona — deo mreze sa jednim mernim ulazom."""

    zone_id: str
    name: str
    inlet_node: str                     # cvor u EPANET modelu kroz koji voda ulazi
    nominal_pressure_bar: float = 3.5
    target_pressure_bar: float = 3.5    # menja ga kontrolni sloj (modul 8)
    population: int = 0
    note: str = ""

    def to_row(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Zone":
        return cls(**{k: row[k] for k in cls.__dataclass_fields__ if k in row})


@dataclass
class Meter:
    """Merno mesto: brojilo sa pripadajucim senzorima i ventilom."""

    meter_id: str
    zone_id: str
    kind: MeterKind
    node: str                                  # cvor u hidraulickom modelu
    latitude: float = 0.0
    longitude: float = 0.0
    address: str = ""
    installed_on: datetime | None = None
    link: LinkTechnology = LinkTechnology.NB_IOT
    has_valve: bool = True
    has_quality_sensors: bool = False          # mutnoca i temperatura
    accuracy_class: str = "R160"
    nominal_flow_lph: float = 1600.0
    household_size: int = 3
    tariff_id: str = "T1"

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["kind"] = str(self.kind)
        row["link"] = str(self.link)
        row["installed_on"] = _dt_out(self.installed_on)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Meter":
        return cls(
            meter_id=row["meter_id"],
            zone_id=row["zone_id"],
            kind=MeterKind.parse(row["kind"]),
            node=row["node"],
            latitude=float(row.get("latitude", 0.0)),
            longitude=float(row.get("longitude", 0.0)),
            address=row.get("address", ""),
            installed_on=_dt_in(row.get("installed_on")),
            link=LinkTechnology.parse(row.get("link", "nb_iot")),
            has_valve=bool(row.get("has_valve", True)),
            has_quality_sensors=bool(row.get("has_quality_sensors", False)),
            accuracy_class=row.get("accuracy_class", "R160"),
            nominal_flow_lph=float(row.get("nominal_flow_lph", 1600.0)),
            household_size=int(row.get("household_size", 3)),
            tariff_id=row.get("tariff_id", "T1"),
        )


# ---------------------------------------------------------------------------
# Merenja i stanje uredjaja
# ---------------------------------------------------------------------------

@dataclass
class Reading:
    """
    Jedno ocitavanje koje je stiglo do platforme.

    Sadrzi i ono sto brojilo meri (zapremina, protok) i telemetriju
    uredjaja (baterija, signal), jer detektori D5 i D7 rade upravo
    nad telemetrijom.
    """

    run_id: str
    meter_id: str
    ts: datetime
    seq: int = 0
    volume_m3: float = 0.0              # kumulativno stanje brojila
    flow_lph: float = 0.0               # trenutni protok, litara na sat
    interval_liters: float = 0.0        # potrosnja u proteklom intervalu
    pressure_bar: float | None = None
    temperature_c: float | None = None
    turbidity_ntu: float | None = None
    reverse_flow: bool = False
    magnet_detected: bool = False
    tamper_switch: bool = False         # otvoreno kuciste
    valve_state: ValveState = ValveState.OPEN
    battery_pct: float = 100.0
    battery_v: float = 3.6
    rssi_dbm: float = -85.0
    device_mode: DeviceMode = DeviceMode.NORMAL
    quality: ReadingQuality = ReadingQuality.GOOD
    reading_id: str = field(default_factory=lambda: new_id("rd"))

    @property
    def is_usable(self) -> bool:
        return self.quality in {ReadingQuality.GOOD, ReadingQuality.ESTIMATED}

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["ts"] = _dt_out(self.ts)
        row["valve_state"] = str(self.valve_state)
        row["device_mode"] = str(self.device_mode)
        row["quality"] = str(self.quality)
        row["reverse_flow"] = int(self.reverse_flow)
        row["magnet_detected"] = int(self.magnet_detected)
        row["tamper_switch"] = int(self.tamper_switch)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Reading":
        return cls(
            reading_id=row.get("reading_id", new_id("rd")),
            run_id=row["run_id"],
            meter_id=row["meter_id"],
            ts=_dt_in(row["ts"]),
            seq=int(row.get("seq", 0)),
            volume_m3=float(row.get("volume_m3", 0.0)),
            flow_lph=float(row.get("flow_lph", 0.0)),
            interval_liters=float(row.get("interval_liters", 0.0)),
            pressure_bar=row.get("pressure_bar"),
            temperature_c=row.get("temperature_c"),
            turbidity_ntu=row.get("turbidity_ntu"),
            reverse_flow=bool(row.get("reverse_flow", 0)),
            magnet_detected=bool(row.get("magnet_detected", 0)),
            tamper_switch=bool(row.get("tamper_switch", 0)),
            valve_state=ValveState.parse(row.get("valve_state", "open")),
            battery_pct=float(row.get("battery_pct", 100.0)),
            battery_v=float(row.get("battery_v", 3.6)),
            rssi_dbm=float(row.get("rssi_dbm", -85.0)),
            device_mode=DeviceMode.parse(row.get("device_mode", "normal")),
            quality=ReadingQuality.parse(row.get("quality", "good")),
        )


@dataclass
class DeviceState:
    """Trenutno stanje uredjaja koje platforma odrzava izmedju javljanja."""

    run_id: str
    meter_id: str
    ts: datetime
    mode: DeviceMode = DeviceMode.NORMAL
    sample_interval_min: int = 15       # koliko cesto meri
    report_interval_min: int = 360      # koliko cesto salje
    battery_pct: float = 100.0
    battery_mah_used: float = 0.0
    packets_sent: int = 0
    packets_lost: int = 0
    valve_state: ValveState = ValveState.OPEN
    risk_score: float = 0.0             # 0..1, izlaz fuzionog sloja
    last_seen: datetime | None = None

    @property
    def estimated_days_left(self) -> float:
        """Gruba procena preostalog veka pri trenutnom rezimu."""
        if self.battery_mah_used <= 0 or self.last_seen is None:
            return float("inf")
        return max(0.0, self.battery_pct)  # tacan proracun radi simulation/battery.py

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["ts"] = _dt_out(self.ts)
        row["last_seen"] = _dt_out(self.last_seen)
        row["mode"] = str(self.mode)
        row["valve_state"] = str(self.valve_state)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "DeviceState":
        return cls(
            run_id=row["run_id"],
            meter_id=row["meter_id"],
            ts=_dt_in(row["ts"]),
            mode=DeviceMode.parse(row.get("mode", "normal")),
            sample_interval_min=int(row.get("sample_interval_min", 15)),
            report_interval_min=int(row.get("report_interval_min", 360)),
            battery_pct=float(row.get("battery_pct", 100.0)),
            battery_mah_used=float(row.get("battery_mah_used", 0.0)),
            packets_sent=int(row.get("packets_sent", 0)),
            packets_lost=int(row.get("packets_lost", 0)),
            valve_state=ValveState.parse(row.get("valve_state", "open")),
            risk_score=float(row.get("risk_score", 0.0)),
            last_seen=_dt_in(row.get("last_seen")),
        )


@dataclass
class ZoneSnapshot:
    """Zbirno stanje jedne DMA zone u jednom trenutku — ulaz za detektore D3 i D8."""

    run_id: str
    zone_id: str
    ts: datetime
    inlet_m3: float = 0.0               # izmereno na ulazu u zonu
    billed_m3: float = 0.0              # zbir svih korisnickih brojila
    avg_pressure_bar: float = 0.0
    min_pressure_bar: float = 0.0
    max_pressure_bar: float = 0.0
    active_meters: int = 0
    silent_meters: int = 0

    @property
    def loss_m3(self) -> float:
        return self.inlet_m3 - self.billed_m3

    @property
    def loss_ratio(self) -> float:
        """Udeo vode koja se ne naplacuje. Kljucni pokazatelj za vodovod."""
        return self.loss_m3 / self.inlet_m3 if self.inlet_m3 > 1e-9 else 0.0

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["ts"] = _dt_out(self.ts)
        row["loss_m3"] = round(self.loss_m3, 4)
        row["loss_ratio"] = round(self.loss_ratio, 6)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "ZoneSnapshot":
        return cls(
            run_id=row["run_id"],
            zone_id=row["zone_id"],
            ts=_dt_in(row["ts"]),
            inlet_m3=float(row.get("inlet_m3", 0.0)),
            billed_m3=float(row.get("billed_m3", 0.0)),
            avg_pressure_bar=float(row.get("avg_pressure_bar", 0.0)),
            min_pressure_bar=float(row.get("min_pressure_bar", 0.0)),
            max_pressure_bar=float(row.get("max_pressure_bar", 0.0)),
            active_meters=int(row.get("active_meters", 0)),
            silent_meters=int(row.get("silent_meters", 0)),
        )


# ---------------------------------------------------------------------------
# Dokaz, hipoteza, alarm, komanda
# ---------------------------------------------------------------------------

@dataclass
class Evidence:
    """
    Izlaz jednog detektora.

    Detektor NIKADA ne tvrdi "ovo je curenje". On raspodeljuje masu
    uverenja po skupovima hipoteza i ostavlja arbitru da presudi.
    Masa dodeljena celom okviru (svim hipotezama) predstavlja neznanje.
    """

    run_id: str
    detector: DetectorId
    ts: datetime
    subject_id: str                                  # meter_id ili zone_id
    subject_kind: str = "meter"                      # 'meter' | 'zone' | 'network'
    masses: dict[frozenset[CauseType], float] = field(default_factory=dict)
    strength: float = 0.0                            # 0..1, koliko je nalaz izrazen
    features: dict[str, Any] = field(default_factory=dict)   # merene velicine za objasnjenje
    note: str = ""
    evidence_id: str = field(default_factory=lambda: new_id("ev"))

    @property
    def ignorance(self) -> float:
        """Masa dodeljena 'ne znam' — mera nepouzdanosti ovog dokaza."""
        from .enums import FRAME_OF_DISCERNMENT
        return self.masses.get(FRAME_OF_DISCERNMENT, 0.0)

    def top_subset(self) -> tuple[frozenset[CauseType], float] | None:
        if not self.masses:
            return None
        return max(self.masses.items(), key=lambda kv: kv[1])

    def to_row(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "run_id": self.run_id,
            "detector": str(self.detector),
            "ts": _dt_out(self.ts),
            "subject_id": self.subject_id,
            "subject_kind": self.subject_kind,
            "masses": encode_causes(self.masses),
            "strength": round(self.strength, 6),
            "features": _json_out(self.features),
            "note": self.note,
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Evidence":
        return cls(
            evidence_id=row.get("evidence_id", new_id("ev")),
            run_id=row["run_id"],
            detector=DetectorId.parse(row["detector"]),
            ts=_dt_in(row["ts"]),
            subject_id=row["subject_id"],
            subject_kind=row.get("subject_kind", "meter"),
            masses=decode_causes(row.get("masses")),
            strength=float(row.get("strength", 0.0)),
            features=_json_in(row.get("features"), {}),
            note=row.get("note", ""),
        )


@dataclass
class CauseScore:
    """Jedan red rangirane liste uzroka."""

    cause: CauseType
    belief: float          # donja granica uverenja
    plausibility: float    # gornja granica uverenja
    pignistic: float       # verovatnoca za odlucivanje (BetP)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cause": str(self.cause),
            "label": self.cause.label,
            "belief": round(self.belief, 4),
            "plausibility": round(self.plausibility, 4),
            "pignistic": round(self.pignistic, 4),
        }


@dataclass
class Hypothesis:
    """
    Presuda fuzionog sloja: rangirana lista uzroka sa objasnjenjem.

    Ovo je centralni artefakt sistema — sve ostalo mu sluzi kao ulaz
    ili proistice iz njega.
    """

    run_id: str
    ts: datetime
    subject_id: str
    subject_kind: str = "meter"
    ranking: list[CauseScore] = field(default_factory=list)
    confidence: float = 0.0                       # poverenje u prvoplasirani uzrok
    conflict: float = 0.0                         # mera neslaganja detektora (K)
    evidence_ids: list[str] = field(default_factory=list)
    explanation: list[str] = field(default_factory=list)   # citljivo obrazlozenje
    hypothesis_id: str = field(default_factory=lambda: new_id("hy"))

    @property
    def top_cause(self) -> CauseType:
        return self.ranking[0].cause if self.ranking else CauseType.UNKNOWN

    @property
    def runner_up(self) -> CauseType | None:
        return self.ranking[1].cause if len(self.ranking) > 1 else None

    @property
    def margin(self) -> float:
        """Razlika prva dva kandidata — mala razlika znaci nesigurnu presudu."""
        if len(self.ranking) < 2:
            return 1.0
        return self.ranking[0].pignistic - self.ranking[1].pignistic

    def to_row(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "run_id": self.run_id,
            "ts": _dt_out(self.ts),
            "subject_id": self.subject_id,
            "subject_kind": self.subject_kind,
            "top_cause": str(self.top_cause),
            "confidence": round(self.confidence, 6),
            "conflict": round(self.conflict, 6),
            "margin": round(self.margin, 6),
            "ranking": _json_out([cs.to_dict() for cs in self.ranking]),
            "evidence_ids": _json_out(self.evidence_ids),
            "explanation": _json_out(self.explanation),
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Hypothesis":
        raw_ranking = _json_in(row.get("ranking"), [])
        return cls(
            hypothesis_id=row.get("hypothesis_id", new_id("hy")),
            run_id=row["run_id"],
            ts=_dt_in(row["ts"]),
            subject_id=row["subject_id"],
            subject_kind=row.get("subject_kind", "meter"),
            ranking=[
                CauseScore(
                    cause=CauseType.parse(item["cause"]),
                    belief=float(item["belief"]),
                    plausibility=float(item["plausibility"]),
                    pignistic=float(item["pignistic"]),
                )
                for item in raw_ranking
            ],
            confidence=float(row.get("confidence", 0.0)),
            conflict=float(row.get("conflict", 0.0)),
            evidence_ids=_json_in(row.get("evidence_ids"), []),
            explanation=_json_in(row.get("explanation"), []),
        )


@dataclass
class Alarm:
    """Dogadjaj koji zahteva paznju operatera."""

    run_id: str
    ts: datetime
    subject_id: str
    cause: CauseType
    severity: Severity = Severity.MEDIUM
    status: AlarmStatus = AlarmStatus.OPEN
    confidence: float = 0.0
    title: str = ""
    detail: str = ""
    hypothesis_id: str | None = None
    resolved_ts: datetime | None = None
    alarm_id: str = field(default_factory=lambda: new_id("al"))

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["ts"] = _dt_out(self.ts)
        row["resolved_ts"] = _dt_out(self.resolved_ts)
        row["cause"] = str(self.cause)
        row["severity"] = str(self.severity)
        row["status"] = str(self.status)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Alarm":
        return cls(
            alarm_id=row.get("alarm_id", new_id("al")),
            run_id=row["run_id"],
            ts=_dt_in(row["ts"]),
            subject_id=row["subject_id"],
            cause=CauseType.parse(row["cause"]),
            severity=Severity.parse(row.get("severity", "medium")),
            status=AlarmStatus.parse(row.get("status", "open")),
            confidence=float(row.get("confidence", 0.0)),
            title=row.get("title", ""),
            detail=row.get("detail", ""),
            hypothesis_id=row.get("hypothesis_id"),
            resolved_ts=_dt_in(row.get("resolved_ts")),
        )


@dataclass
class Command:
    """Komanda koju platforma salje uredjaju — zatvaranje petlje."""

    run_id: str
    ts: datetime
    target_id: str                                   # meter_id ili zone_id
    command: CommandType = CommandType.SET_DEVICE_MODE
    params: dict[str, Any] = field(default_factory=dict)
    status: CommandStatus = CommandStatus.PENDING
    reason: str = ""                                 # zasto je izdata — trag odlucivanja
    hypothesis_id: str | None = None
    executed_ts: datetime | None = None
    command_id: str = field(default_factory=lambda: new_id("cmd"))

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["ts"] = _dt_out(self.ts)
        row["executed_ts"] = _dt_out(self.executed_ts)
        row["command"] = str(self.command)
        row["status"] = str(self.status)
        row["params"] = _json_out(self.params)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Command":
        return cls(
            command_id=row.get("command_id", new_id("cmd")),
            run_id=row["run_id"],
            ts=_dt_in(row["ts"]),
            target_id=row["target_id"],
            command=CommandType.parse(row.get("command", "set_device_mode")),
            params=_json_in(row.get("params"), {}),
            status=CommandStatus.parse(row.get("status", "pending")),
            reason=row.get("reason", ""),
            hypothesis_id=row.get("hypothesis_id"),
            executed_ts=_dt_in(row.get("executed_ts")),
        )


# ---------------------------------------------------------------------------
# Prava istina i pokretanje simulacije
# ---------------------------------------------------------------------------

@dataclass
class InjectedFault:
    """
    Kvar koji je scenario ubacio.

    Cuva se odvojeno i detektori mu nemaju pristup. Sluzi iskljucivo
    modulu evaluation za racunanje tacnosti i kasnjenja detekcije.
    """

    run_id: str
    fault: FaultType
    target_id: str
    start_ts: datetime
    end_ts: datetime | None = None
    magnitude: float = 1.0                 # znacenje zavisi od tipa kvara
    params: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    fault_id: str = field(default_factory=lambda: new_id("ft"))

    def is_active(self, ts: datetime) -> bool:
        if ts < self.start_ts:
            return False
        return self.end_ts is None or ts <= self.end_ts

    @property
    def expected_cause(self) -> CauseType:
        from .enums import FAULT_TO_CAUSE
        return FAULT_TO_CAUSE[self.fault]

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["fault"] = str(self.fault)
        row["start_ts"] = _dt_out(self.start_ts)
        row["end_ts"] = _dt_out(self.end_ts)
        row["params"] = _json_out(self.params)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "InjectedFault":
        return cls(
            fault_id=row.get("fault_id", new_id("ft")),
            run_id=row["run_id"],
            fault=FaultType.parse(row["fault"]),
            target_id=row["target_id"],
            start_ts=_dt_in(row["start_ts"]),
            end_ts=_dt_in(row.get("end_ts")),
            magnitude=float(row.get("magnitude", 1.0)),
            params=_json_in(row.get("params"), {}),
            description=row.get("description", ""),
        )


@dataclass
class Run:
    """Jedno pokretanje simulacije — sve tabele su vezane za run_id."""

    run_id: str = field(default_factory=lambda: new_id("run"))
    scenario: str = "01_normalan_rad"
    label: str = ""
    seed: int = 42
    started_at: datetime | None = None
    finished_at: datetime | None = None
    sim_start: datetime | None = None
    sim_end: datetime | None = None
    step_minutes: int = 15
    status: RunStatus = RunStatus.CREATED
    config: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        row = asdict(self)
        for key in ("started_at", "finished_at", "sim_start", "sim_end"):
            row[key] = _dt_out(getattr(self, key))
        row["status"] = str(self.status)
        row["config"] = _json_out(self.config)
        row["summary"] = _json_out(self.summary)
        return row

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "Run":
        return cls(
            run_id=row["run_id"],
            scenario=row.get("scenario", ""),
            label=row.get("label", ""),
            seed=int(row.get("seed", 42)),
            started_at=_dt_in(row.get("started_at")),
            finished_at=_dt_in(row.get("finished_at")),
            sim_start=_dt_in(row.get("sim_start")),
            sim_end=_dt_in(row.get("sim_end")),
            step_minutes=int(row.get("step_minutes", 15)),
            status=RunStatus.parse(row.get("status", "created")),
            config=_json_in(row.get("config"), {}),
            summary=_json_in(row.get("summary"), {}),
        )


# ---------------------------------------------------------------------------
# Pomocno: pretvaranje liste modela u pandas DataFrame bez uvoza pandasa ovde
# ---------------------------------------------------------------------------

def rows_of(items: Iterable[Any]) -> list[dict[str, Any]]:
    """Priprema listu modela za DataFrame ili upis u bazu."""
    return [item.to_row() for item in items]
