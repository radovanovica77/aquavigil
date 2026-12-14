"""
AquaVigil / network / ledger.py

Sluzba integriteta zapisa.

Tanak sloj nad storage.LedgerStore koji zna sta treba da udje u lanac
heseva: svaka primljena poruka, svaka izdata komanda, svaki alarm.
Provera lanca je dostupna na stranici Bezbednost.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core.bus import Event, EventBus
from core.enums import Topic
from core.models import Alarm, Command
from storage.repository import Store


class IntegrityService:

    def __init__(self, store: Store, run_id: str, bus: EventBus | None = None) -> None:
        self.store = store
        self.run_id = run_id
        if bus is not None:
            bus.subscribe(Topic.COMMAND_ISSUED, self._on_command, name="ledger.command")
            bus.subscribe(Topic.ALARM_RAISED, self._on_alarm, name="ledger.alarm")

    def _on_command(self, event: Event) -> None:
        command: Command = event.payload
        self.store.ledger.append(
            self.run_id, command.ts, "command", command.command_id,
            {"target": command.target_id, "command": str(command.command), "params": command.params},
        )

    def _on_alarm(self, event: Event) -> None:
        alarm: Alarm = event.payload
        self.store.ledger.append(
            self.run_id, alarm.ts, "alarm", alarm.alarm_id,
            {"subject": alarm.subject_id, "cause": str(alarm.cause), "severity": str(alarm.severity)},
        )

    def verify(self) -> dict[str, Any]:
        return self.store.ledger.verify(self.run_id)

    def count(self) -> int:
        return self.store.ledger.count(self.run_id)
