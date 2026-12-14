"""
AquaVigil / detectors / base.py

Zajednicka osnova svih detektora.

Pravila koja vaze za svaki detektor:

  1. Detektor ne donosi presudu. On raspodeljuje masu uverenja po
     skupovima hipoteza (Dempster-Shafer) i emituje dokaz. Sve sto ne
     dodeli nekom skupu ide na ceo okvir — to je njegovo "ne znam".

  2. Detektor poredi izmereno sa ocekivanim iz digitalnog blizanca,
     ne sa fiksnim brojevima. Isti prag radi za stan i za fabriku.

  3. Tokom zagrevanja (prvi dan) detektori cute: blizanac jos uci.

  4. Isti nalaz se ne ponavlja na svakih 15 minuta. Dokaz se ponovo
     emituje tek kada prodje sat vremena ili kada se jacina bitno
     promeni.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable

from config.loader import AppConfig, NetworkRegistry, Settings
from core.bus import Event, EventBus
from core.enums import FRAME_OF_DISCERNMENT, CauseType, DetectorId, Topic
from core.models import Evidence, Reading
from storage.repository import Store
from twin.network_twin import NetworkTwin

logger = logging.getLogger("aquavigil.detectors")

MassSpec = dict[Any, float]     # kljuc: CauseType, tuple/frozenset uzroka ili "theta"


def subset(*causes: CauseType) -> frozenset[CauseType]:
    return frozenset(causes)


def normalize_masses(spec: MassSpec) -> dict[frozenset[CauseType], float]:
    """Pretvara zapis u raspodelu masa; ostatak do 1 ide na ceo okvir (neznanje)."""
    result: dict[frozenset[CauseType], float] = {}
    total = 0.0
    for key, mass in spec.items():
        if mass <= 0:
            continue
        if isinstance(key, CauseType):
            fs = frozenset([key])
        elif key == "theta":
            fs = FRAME_OF_DISCERNMENT
        else:
            fs = frozenset(key)
        result[fs] = result.get(fs, 0.0) + float(mass)
        total += float(mass)
    if total > 1.0:
        result = {k: v / total for k, v in result.items()}
        total = 1.0
    remainder = 1.0 - total
    if remainder > 1e-9:
        result[FRAME_OF_DISCERNMENT] = result.get(FRAME_OF_DISCERNMENT, 0.0) + remainder
    return result


def saturate(x: float, scale: float, cap: float = 0.9) -> float:
    """Glatko preslikavanje odstupanja u masu: 0 za x<=0, priblizava se cap-u."""
    if x <= 0:
        return 0.0
    return cap * (1.0 - math.exp(-x / scale))


@dataclass
class DetectorContext:
    """Sve sto detektor dobija od okruzenja."""

    run_id: str
    store: Store
    settings: Settings
    registry: NetworkRegistry
    twins: NetworkTwin
    bus: EventBus
    sim_start: datetime
    warmup: timedelta
    step_hours: float = 0.25
    evidence_writer: Any = None
    emitted: int = 0

    @property
    def warmup_end(self) -> datetime:
        return self.sim_start + self.warmup

    def kind_of(self, meter_id: str) -> str:
        spec = self.registry.by_id(meter_id)
        return spec.meter.kind.value if spec else "?"

    def zone_of(self, meter_id: str) -> str | None:
        spec = self.registry.by_id(meter_id)
        return spec.meter.zone_id if spec else None


class Detector:
    """Osnovna klasa. Potklase pregaze on_readings() i/ili on_tick()."""

    id: DetectorId
    REPEAT_MINUTES = 60          # najkrace vreme izmedju dva ista dokaza
    REPEAT_DELTA = 0.15          # promena jacine koja opravdava raniji ponovni dokaz

    def __init__(self, ctx: DetectorContext) -> None:
        self.ctx = ctx
        self.cfg = ctx.settings.detector(self.id.value)
        self._last_emit: dict[tuple[str, str], tuple[datetime, float]] = {}
        self.count = 0

    # -- dogadjaji ------------------------------------------------------------

    def on_readings(self, readings: list[Reading], arrival: datetime) -> None:
        """Nova ocitavanja jednog uredjaja (moguce vise, iz jednog paketa)."""

    def on_tick(self, summary: Any, ts: datetime) -> None:
        """Kraj koraka simulacije — za zonske i vremenske provere."""

    def on_day_closed(self, meter_id: str, day, record) -> None:
        """Zatvoren dan jednog brojila — za dnevne provere."""

    def on_command(self, command, executed: bool, ts: datetime) -> None:
        """Komanda isporucena uredjaju — detektori koji prate raspored javljanja to moraju da znaju."""

    # -- emitovanje -----------------------------------------------------------

    def emit(self, subject_id: str, masses: MassSpec, strength: float, ts: datetime,
             features: dict[str, Any] | None = None, note: str = "",
             subject_kind: str = "meter", force: bool = False) -> Evidence | None:
        if ts < self.ctx.warmup_end and not force:
            return None
        dist = normalize_masses(masses)
        top = max(dist.items(), key=lambda kv: kv[1] if kv[0] != FRAME_OF_DISCERNMENT else -1)
        if top[0] == FRAME_OF_DISCERNMENT:
            return None                                   # nema sta da se kaze

        key = (subject_id, "|".join(sorted(c.value for c in top[0])))
        last = self._last_emit.get(key)
        if last is not None and not force:
            elapsed = (ts - last[0]).total_seconds() / 60.0
            if elapsed < self.REPEAT_MINUTES and abs(strength - last[1]) < self.REPEAT_DELTA:
                return None
        self._last_emit[key] = (ts, strength)

        evidence = Evidence(
            run_id=self.ctx.run_id, detector=self.id, ts=ts, subject_id=subject_id,
            subject_kind=subject_kind, masses=dist, strength=max(0.0, min(1.0, strength)),
            features={k: (round(v, 3) if isinstance(v, float) else v) for k, v in (features or {}).items()},
            note=note,
        )
        if self.ctx.evidence_writer is not None:
            self.ctx.evidence_writer.add(evidence.to_row())
        self.ctx.bus.publish(Topic.EVIDENCE_EMITTED, evidence, ts=ts, source=self.id.value)
        self.count += 1
        self.ctx.emitted += 1
        return evidence

    def is_consumer(self, meter_id: str) -> bool:
        return self.ctx.kind_of(meter_id) != "zone_inlet"


class DetectorSuite:
    """
    Sklapa svih osam detektora, blizanca i pretplate na magistralu.

    Redosled na magistrali je bitan: blizanac uci pre nego sto detektori
    porede (prioritet 10 naspram 50), pa detektor uvek vidi azuran model.
    """

    def __init__(self, config: AppConfig, store: Store, run_id: str, bus: EventBus,
                 sim_start: datetime, step_hours: float = 0.25) -> None:
        settings = config.settings
        from core.clock import parse_duration
        warmup = parse_duration(settings.get("simulation.warmup", "1d"))
        window = float(settings.get("detectors.d3_zone_balance.window_hours", 24))

        self.twins = NetworkTwin(config.registry, config.households, step_hours, window)
        self.ctx = DetectorContext(
            run_id=run_id, store=store, settings=settings, registry=config.registry,
            twins=self.twins, bus=bus, sim_start=sim_start, warmup=warmup,
            step_hours=step_hours, evidence_writer=store.evidence.writer(),
        )

        from .d1_curenje_pucanje import LeakBurstDetector
        from .d2_kradja_manipulacija import TheftTamperDetector
        from .d3_zonski_bilans import ZoneBalanceDetector
        from .d4_prognoza_obracun import ForecastBillingDetector
        from .d5_energija import EnergyDetector
        from .d6_kvalitet_vode import WaterQualityDetector
        from .d7_kvar_brojila import MeterHealthDetector
        from .d8_pritisak import PressureDetector

        self.detectors: list[Detector] = [
            LeakBurstDetector(self.ctx), TheftTamperDetector(self.ctx), ZoneBalanceDetector(self.ctx),
            ForecastBillingDetector(self.ctx), EnergyDetector(self.ctx), WaterQualityDetector(self.ctx),
            MeterHealthDetector(self.ctx), PressureDetector(self.ctx),
        ]
        self._closed_days: dict[str, Any] = {}

        bus.subscribe(Topic.READING_STORED, self._on_readings, name="detectors.readings", priority=50)
        bus.subscribe(Topic.TICK, self._on_tick, name="detectors.tick", priority=50)
        bus.subscribe(Topic.RUN_FINISHED, self._on_finish, name="detectors.finish", priority=50)
        bus.subscribe(Topic.COMMAND_EXECUTED, self._on_command, name="detectors.command", priority=50)

    def get(self, detector_id: DetectorId) -> Detector:
        return next(d for d in self.detectors if d.id == detector_id)

    def _on_readings(self, event: Event) -> None:
        readings: list[Reading] = event.payload
        if not readings:
            return
        arrival = event.ts
        meter_id = readings[0].meter_id

        # 1) blizanac uci
        before_day = self._closed_days.get(meter_id)
        self.twins.observe_readings(readings, arrival)

        # 2) zatvoreni dani -> dnevne provere
        last_day = readings[-1].ts.date()
        if before_day is not None and last_day > before_day:
            twin = self.twins.meter(meter_id)
            day = before_day
            while day < last_day:
                record = twin.days.get(day)
                if record is not None:
                    for det in self.detectors:
                        try:
                            det.on_day_closed(meter_id, day, record)
                        except Exception:  # noqa: BLE001
                            logger.exception("Greska u %s.on_day_closed", det.id.value)
                day += timedelta(days=1)
        self._closed_days[meter_id] = last_day

        # 3) detektori
        for det in self.detectors:
            try:
                det.on_readings(readings, arrival)
            except Exception:  # noqa: BLE001
                logger.exception("Greska u %s.on_readings", det.id.value)

    def _on_tick(self, event: Event) -> None:
        summary = event.payload
        self.twins.observe_zones(summary.zone_snapshots)
        for det in self.detectors:
            try:
                det.on_tick(summary, event.ts)
            except Exception:  # noqa: BLE001
                logger.exception("Greska u %s.on_tick", det.id.value)

    def _on_command(self, event: Event) -> None:
        for det in self.detectors:
            try:
                det.on_command(event.payload, bool(event.meta.get("executed", True)), event.ts)
            except Exception:  # noqa: BLE001
                logger.exception("Greska u %s.on_command", det.id.value)

    def _on_finish(self, event: Event) -> None:
        self.flush()
        # nauceno stanje blizanca se cuva, da bi se na dashboardu moglo prikazati
        # ocekivano ponasanje uz stvarno izmereno
        try:
            self.twins.persist(self.ctx.store, self.ctx.run_id)
        except Exception:  # noqa: BLE001 — neuspeh upisa ne sme da sruci pokretanje
            logger.exception("Stanje blizanca nije sacuvano")

    def flush(self) -> None:
        if self.ctx.evidence_writer is not None:
            self.ctx.evidence_writer.flush()

    def stats(self) -> dict[str, int]:
        return {d.id.value: d.count for d in self.detectors}
