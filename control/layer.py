"""
AquaVigil / control / layer.py

Kontrolni sloj kao celina: pretplata na magistralu, politika, izvrsenje.

Slusa:
  * fusion.hypothesis  — svaka presuda arbitra prolazi kroz politiku
  * clock.tick         — opadanje rizika, energetske odluke, pritisak (nocu)
  * run.finished       — zavrsni obracun ustede baterije

Usteda baterije se meri u odnosu na FIKSAN raspored (svi uredjaji uvek
u uobicajenom rezimu): koliko je javljanja izbegnuto u stedljivom
rezimu, umanjeno za dodatna javljanja u pojacanom nadzoru.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from config.loader import AppConfig
from core.bus import Event, EventBus
from core.enums import CauseType, DeviceMode, Topic
from core.models import Hypothesis
from storage.repository import Store

from .actuators import Actuators
from .policy import ControlPolicy

logger = logging.getLogger("aquavigil.control")

ZONE_ALARM_CAUSES = {CauseType.NETWORK_LEAK, CauseType.PIPE_BURST, CauseType.PRESSURE_ANOMALY, CauseType.BACKFLOW}


class ControlLayer:
    """
    Primer:
        control = ControlLayer(cfg, store, engine, bus, detector_suite)
        ... engine.run() ...
        control.summary()
    """

    def __init__(self, config: AppConfig, store: Store, engine: Any, bus: EventBus,
                 detectors: Any = None) -> None:
        self.config = config
        self.settings = config.settings
        self.registry = config.registry
        self.store = store
        self.engine = engine
        self.bus = bus
        self.detectors = detectors
        self.run_id = engine.run_id
        self.policy = ControlPolicy(self.settings)
        self.actuators = Actuators(store, self.run_id, bus, engine.issue_command)
        self.hypotheses_seen = 0
        self._last_pressure_check: datetime | None = None
        self._mode_hours: dict[str, dict[str, float]] = {}
        self._last_tick: datetime | None = None
        self.modes_cfg = self.settings.section("device_modes")

        bus.subscribe(Topic.HYPOTHESIS_FORMED, self._on_hypothesis, name="control.hypothesis", priority=70)
        bus.subscribe(Topic.TICK, self._on_tick, name="control.tick", priority=70)
        bus.subscribe(Topic.RUN_FINISHED, self._on_finish, name="control.finish", priority=70)

    # -- hipoteza ---------------------------------------------------------------

    def _on_hypothesis(self, event: Event) -> None:
        hypothesis: Hypothesis = event.payload
        self.hypotheses_seen += 1
        now = event.ts or hypothesis.ts
        subject = hypothesis.subject_id
        has_alarm = any(a.subject_id == subject for a in self.store.alarms.open_alarms(self.run_id))
        spec = self.registry.by_id(subject)
        has_valve = bool(spec and spec.meter.has_valve)

        decisions = self.policy.evaluate(hypothesis, now, has_alarm, has_valve)
        self.actuators.apply(decisions)
        self.engine.risk_scores[subject] = self.policy.state(subject).risk

    def _zone_risk_floor(self) -> dict[str, float]:
        """
        Gubitak u mrezi: cela zona ostaje pod pojacanim nadzorom dok alarm traje,
        (ne spustaju se u stedljivi rezim dok se gubitak ne otkloni).
        """
        floors: dict[str, float] = {}
        for alarm in self.store.alarms.open_alarms(self.run_id):
            if alarm.subject_id in self.registry.zone_ids and alarm.cause in ZONE_ALARM_CAUSES:
                for spec in self.registry.by_zone(alarm.subject_id):
                    floors[spec.meter_id] = max(floors.get(spec.meter_id, 0.0), 0.30)   # bar uobicajeni rezim, ne stedljivi
        return floors

    # -- korak ------------------------------------------------------------------

    def _on_tick(self, event: Event) -> None:
        now = event.ts
        summary = event.payload

        # evidencija sati po rezimu (za obracun ustede)
        if self._last_tick is not None:
            hours = (now - self._last_tick).total_seconds() / 3600.0
            for meter_id, device in self.engine.devices.items():
                bucket = self._mode_hours.setdefault(meter_id, {})
                bucket[device.mode.value] = bucket.get(device.mode.value, 0.0) + hours
        self._last_tick = now

        if now.minute == 0:
            for meter_id in self.engine.devices:
                self.policy.register(meter_id, now)
            battery = {m: d.battery.pct for m, d in self.engine.devices.items()}
            self.actuators.apply(self.policy.tick(now, battery, self._zone_risk_floor()))
            for subject, st in self.policy.states.items():
                self.engine.risk_scores[subject] = st.risk

        # optimizacija pritiska jednom dnevno u 01:00, na osnovu preporuke D8
        if now.hour == 1 and now.minute == 0 and self.detectors is not None:
            self._pressure_round(now)

    def _pressure_round(self, now: datetime) -> None:
        from core.enums import DetectorId
        try:
            d8 = self.detectors.get(DetectorId.D8_PRESSURE)
        except Exception:  # noqa: BLE001
            return
        open_alarms = self.store.alarms.open_alarms(self.run_id)
        for zone in self.registry.zones:
            reco = d8.recommendations.get(zone.zone_id)
            if not reco:
                continue
            members = {s.meter_id for s in self.registry.by_zone(zone.zone_id)} | {zone.zone_id}
            zone_alarm = any(a.subject_id in members and a.cause in ZONE_ALARM_CAUSES for a in open_alarms)
            last = self.engine.hydraulics.last
            current = last.zone_pressure.get(zone.zone_id, {}).get("avg", zone.nominal_pressure_bar) if last else zone.nominal_pressure_bar
            unregulated = current - self.engine.zone_pressure_offsets.get(zone.zone_id, 0.0)
            decision = self.policy.pressure_decision(zone.zone_id, reco, now, zone_alarm, current, unregulated)
            if decision is not None:
                self.actuators.apply([decision])

    # -- kraj -------------------------------------------------------------------

    def _on_finish(self, event: Event) -> None:
        pass

    def energy_report(self) -> dict[str, Any]:
        """
        Usteda u odnosu na fiksan raspored (svi uredjaji stalno u uobicajenom rezimu).

        Meri se brojem javljanja: svako javljanje kosta ~30 merenja baterije.
        """
        normal_report = float(self.modes_cfg.get("normal", {}).get("report_min", 360))
        fixed = adaptive = 0.0
        per_meter: dict[str, dict[str, float]] = {}
        for meter_id, buckets in self._mode_hours.items():
            hours = sum(buckets.values())
            f = hours * 60.0 / normal_report
            a = sum(h * 60.0 / float(self.modes_cfg.get(m, {}).get("report_min", normal_report)) for m, h in buckets.items())
            fixed += f
            adaptive += a
            per_meter[meter_id] = {"fiksno": round(f, 1), "adaptivno": round(a, 1),
                                   "sati_po_rezimu": {m: round(h, 1) for m, h in buckets.items()}}
        saving = (fixed - adaptive) / fixed if fixed > 0 else 0.0
        return {"javljanja_fiksno": round(fixed), "javljanja_adaptivno": round(adaptive),
                "usteda_javljanja_%": round(saving * 100, 1), "po_uredjaju": per_meter}

    def summary(self) -> dict[str, Any]:
        energy = self.energy_report()
        return {"hipoteza": self.hypotheses_seen, **self.actuators.summary(),
                "usteda_javljanja_%": energy["usteda_javljanja_%"],
                "javljanja_fiksno": energy["javljanja_fiksno"], "javljanja_adaptivno": energy["javljanja_adaptivno"]}

    def decision_log(self) -> list[dict[str, Any]]:
        return list(self.actuators.stats.log)
