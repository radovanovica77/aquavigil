"""
AquaVigil / network / gateway.py

Prijemna tacka platforme.

Gateway prima sifrovane poruke, proverava ih i pretvara uzorke u
ocitavanja (Reading) koja idu u bazu. Uz to:

  * odbija ponovljene poruke (replay): redni broj mora da raste
  * ocenjuje pouzdanost svakog ocitavanja (GOOD / SUSPECT)
  * belezi svaku primljenu poruku u lanac heseva
  * pri svakom kontaktu uredjaju predaje komande koje cekaju (downlink)

Poslednja stavka je fizicki tacna: uredjaj koji spava ne moze da primi
komandu dok se sam ne javi. Zato zatvaranje ventila kasni do sledeceg
javljanja — i zato kontrolni sloj prvo skracuje interval javljanja
(rezim ALERT), pa tek onda salje komandu ventilu.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from core.bus import EventBus
from core.enums import CommandStatus, ReadingQuality, Topic
from core.models import Command, Reading
from storage.repository import Store

from .payload import KeyRing, Packet, PayloadError, decode_packet, peek_header

logger = logging.getLogger("aquavigil.gateway")


@dataclass
class GatewayStats:
    packets_ok: int = 0
    packets_rejected: int = 0
    replays: int = 0
    readings_stored: int = 0
    suspect_readings: int = 0
    commands_delivered: int = 0
    rejected_reasons: dict[str, int] = field(default_factory=dict)


class Gateway:

    def __init__(self, store: Store, keys: KeyRing, run_id: str, bus: EventBus | None = None,
                 nominal_flows: dict[str, float] | None = None, ledger_enabled: bool = True) -> None:
        self.store = store
        self.keys = keys
        self.run_id = run_id
        self.bus = bus
        self.nominal = nominal_flows or {}
        self.ledger_enabled = ledger_enabled
        self.stats = GatewayStats()
        self.last_seq: dict[str, int] = {}
        self.last_contact: dict[str, datetime] = {}
        self._writer = store.readings.writer(batch_size=500)
        self._downlink: dict[str, list[Command]] = {}

    # -- prijem ---------------------------------------------------------------

    def receive(self, raw: bytes, received_at: datetime) -> list[Reading]:
        """Obradjuje jednu poruku. Vraca ocitavanja koja su upisana."""
        try:
            meter_id, seq = peek_header(raw)
            packet = decode_packet(raw, self.keys.key_for(meter_id))
        except PayloadError as exc:
            self._reject(str(exc))
            return []

        last = self.last_seq.get(packet.meter_id, -1)
        if packet.seq <= last:
            self.stats.replays += 1
            self._reject("ponovljena poruka")
            return []
        self.last_seq[packet.meter_id] = packet.seq
        self.last_contact[packet.meter_id] = received_at
        self.stats.packets_ok += 1

        readings = [self._to_reading(packet, s, index) for index, s in enumerate(packet.samples)]
        for reading in readings:
            self._writer.add(reading.to_row())
        self.stats.readings_stored += len(readings)

        if self.ledger_enabled:
            self.store.ledger.append(
                self.run_id, received_at, "packet", f"{packet.meter_id}:{packet.seq}",
                {"meter": packet.meter_id, "seq": packet.seq, "samples": len(packet.samples),
                 "last_volume_l": packet.samples[-1].volume_l if packet.samples else None},
            )

        if self.bus is not None:
            self.bus.publish(Topic.READING_STORED, readings, ts=received_at, source="gateway",
                             meter_id=packet.meter_id, alarm=packet.is_alarm)
        return readings

    def _reject(self, reason: str) -> None:
        self.stats.packets_rejected += 1
        self.stats.rejected_reasons[reason] = self.stats.rejected_reasons.get(reason, 0) + 1
        logger.debug("Odbijena poruka: %s", reason)

    def _to_reading(self, packet: Packet, sample, index: int) -> Reading:
        quality = ReadingQuality.GOOD
        nominal = self.nominal.get(packet.meter_id, 1600.0)
        if (abs(sample.flow_lph) > 4.0 * nominal or sample.pressure_bar > 12.0
                or sample.temperature_c < 0.0 or sample.temperature_c > 45.0):
            quality = ReadingQuality.SUSPECT
            self.stats.suspect_readings += 1

        return Reading(
            run_id=self.run_id,
            meter_id=packet.meter_id,
            ts=sample.ts,
            seq=packet.seq * 1000 + index,
            volume_m3=sample.volume_l / 1000.0,
            flow_lph=sample.flow_lph,
            interval_liters=sample.interval_l,
            pressure_bar=sample.pressure_bar,
            temperature_c=sample.temperature_c,
            turbidity_ntu=sample.turbidity_ntu if sample.has_quality else None,
            reverse_flow=sample.reverse,
            magnet_detected=sample.magnet,
            tamper_switch=sample.tamper,
            valve_state=sample.valve,
            battery_pct=sample.battery_pct,
            battery_v=0.0,
            rssi_dbm=sample.rssi_dbm,
            device_mode=sample.mode,
            quality=quality,
        )

    # -- downlink -------------------------------------------------------------

    def queue_command(self, command: Command) -> None:
        """Komanda ceka u redu dok se uredjaj ne javi."""
        self._downlink.setdefault(command.target_id, []).append(command)

    def pending_commands(self, meter_id: str) -> list[Command]:
        """Komande koje cekaju na ovaj uredjaj — i iz reda i iz baze."""
        queued = self._downlink.pop(meter_id, [])
        stored = self.store.commands.pending_for(self.run_id, meter_id)
        seen = {c.command_id for c in queued}
        return queued + [c for c in stored if c.command_id not in seen]

    def confirm_command(self, command: Command, executed: bool, ts: datetime) -> None:
        status = CommandStatus.EXECUTED if executed else CommandStatus.FAILED
        self.store.commands.mark(command.command_id, status, ts)
        self.stats.commands_delivered += 1
        if self.bus is not None:
            self.bus.publish(Topic.COMMAND_EXECUTED, command, ts=ts, source="gateway", executed=executed)

    # -- zavrsetak ------------------------------------------------------------

    def flush(self) -> None:
        self._writer.flush()

    def summary(self) -> dict[str, Any]:
        return {
            "primljeno": self.stats.packets_ok,
            "odbijeno": self.stats.packets_rejected,
            "ponovljenih": self.stats.replays,
            "ocitavanja": self.stats.readings_stored,
            "sumnjivih": self.stats.suspect_readings,
            "komandi_isporuceno": self.stats.commands_delivered,
            "razlozi_odbijanja": dict(self.stats.rejected_reasons),
        }
