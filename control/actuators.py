"""
AquaVigil / control / actuators.py

Izvrsni sloj: pretvara odluke politike u alarme i komande i zatvara
povratnu spregu ka simulaciji.

  * alarmi idu u bazu i na magistralu (ALARM_RAISED)
  * komande idu kroz engine.issue_command(): upisuju se u bazu i cekaju
    prvi kontakt sa uredjajem — uspavan uredjaj ne moze da primi komandu,
    pa se zato pre svega skracuje interval javljanja
  * zonske komande (pritisak) izvrsavaju se odmah, jer regulator pritiska
    ima stalno napajanje
  * rizik po uredjaju se prosledjuje motoru, koji ga upisuje u device_state

Sve sto ovaj sloj uradi ima zapisan RAZLOG. Operater na dashboardu vidi
ne samo da je ventil zatvoren, nego i zasto.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from core.bus import EventBus
from core.enums import AlarmStatus, CommandType, DeviceMode, Topic
from core.models import Alarm, Command
from storage.repository import Store

from .policy import Decision

logger = logging.getLogger("aquavigil.control")


@dataclass
class ActuatorStats:
    alarms: int = 0
    resolved: int = 0
    commands: dict[str, int] = field(default_factory=dict)
    valve_closures: int = 0
    pressure_changes: int = 0
    log: list[dict[str, Any]] = field(default_factory=list)


class Actuators:

    def __init__(self, store: Store, run_id: str, bus: EventBus,
                 issue_command: Callable[[Command], None]) -> None:
        self.store = store
        self.run_id = run_id
        self.bus = bus
        self.issue_command = issue_command
        self.stats = ActuatorStats()
        self._pending: dict[tuple[str, CommandType], datetime] = {}
        self._last_alarm: dict[tuple[str, str], datetime] = {}
        self.alarm_ids: dict[tuple[str, str], str] = {}

    def apply(self, decisions: list[Decision]) -> None:
        for decision in decisions:
            handler = getattr(self, f"_do_{decision.kind}", None)
            if handler is None:
                logger.warning("Nepoznata vrsta odluke: %s", decision.kind)
                continue
            handler(decision)
            self.stats.log.append({
                "ts": decision.ts, "vrsta": decision.kind, "meta": decision.target_id,
                "uzrok": decision.cause.value if decision.cause else None,
                "komanda": decision.command.value if decision.command else None,
                "razlog": decision.reason,
            })
            if len(self.stats.log) > 5000:
                self.stats.log = self.stats.log[-4000:]

    # -- alarmi -------------------------------------------------------------------

    ALARM_COOLDOWN_H = 24.0      # isti nalaz se ne prijavljuje ponovo pre isteka ovog vremena
    ZONE_COOLDOWN_H = 96.0       # zonski gubitak traje danima: jedna prijava po dogadjaju

    def _do_alarm(self, d: Decision) -> None:
        if self.store.alarms.exists_open(self.run_id, d.target_id, d.cause):
            return
        # Trajni problem (curenje u mrezi) daje dokaze danima. Bez ovoga bi se
        # alarm zatvarao i otvarao svaki put kada nastane kratak prekid u dokazima,
        # i operater bi dobio deset prijava za jedan dogadjaj.
        last = self._last_alarm.get((d.target_id, d.cause.value))
        cooldown = self.ZONE_COOLDOWN_H if not d.target_id.startswith("VM-") else self.ALARM_COOLDOWN_H
        if last is not None and (d.ts - last) < timedelta(hours=cooldown):
            return
        alarm = Alarm(run_id=self.run_id, ts=d.ts, subject_id=d.target_id, cause=d.cause,
                      severity=d.severity, confidence=d.confidence, title=d.cause.label,
                      detail=d.reason, hypothesis_id=d.hypothesis_id)
        self.store.alarms.add(alarm)
        self.alarm_ids[(d.target_id, d.cause.value)] = alarm.alarm_id
        self._last_alarm[(d.target_id, d.cause.value)] = d.ts
        self.stats.alarms += 1
        self.bus.publish(Topic.ALARM_RAISED, alarm, ts=d.ts, source="control")

    def _do_resolve(self, d: Decision) -> None:
        for alarm in self.store.alarms.open_alarms(self.run_id):
            if alarm.subject_id == d.target_id:
                self.store.alarms.set_status(alarm.alarm_id, AlarmStatus.RESOLVED, d.ts)
                self.stats.resolved += 1

    # -- komande ------------------------------------------------------------------

    def _send(self, d: Decision) -> None:
        key = (d.target_id, d.command)
        pending = self.store.commands.pending_for(self.run_id, d.target_id)
        if any(c.command == d.command and c.params == d.params for c in pending):
            return                                     # ista komanda vec ceka
        command = Command(run_id=self.run_id, ts=d.ts, target_id=d.target_id, command=d.command,
                          params=dict(d.params), reason=d.reason, hypothesis_id=d.hypothesis_id)
        self.issue_command(command)
        self._pending[key] = d.ts
        name = d.command.value
        self.stats.commands[name] = self.stats.commands.get(name, 0) + 1

    def _do_mode(self, d: Decision) -> None:
        self._send(d)

    def _do_valve(self, d: Decision) -> None:
        self._send(d)
        if d.command == CommandType.CLOSE_VALVE:
            self.stats.valve_closures += 1
            # ventil se zatvara tek pri kontaktu — zato odmah i najgusce javljanje
            self._send(Decision("mode", d.target_id, "Zatvaranje ventila ceka kontakt: prelazak u uzbunu",
                                d.ts, command=CommandType.SET_DEVICE_MODE, params={"mode": DeviceMode.ALERT.value},
                                hypothesis_id=d.hypothesis_id))

    def _do_diagnostic(self, d: Decision) -> None:
        self._send(d)

    def _do_pressure(self, d: Decision) -> None:
        self._send(d)
        self.stats.pressure_changes += 1

    def summary(self) -> dict[str, Any]:
        return {
            "alarma": self.stats.alarms, "resenih": self.stats.resolved,
            "komandi": dict(self.stats.commands), "zatvaranja_ventila": self.stats.valve_closures,
            "promena_pritiska": self.stats.pressure_changes,
        }
