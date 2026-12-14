"""
AquaVigil / network / transport.py

Radio kanal izmedju uredjaja i platforme.

Model NB-IoT veze: svaki uredjaj ima svoju jacinu signala (RSSI) koja
zavisi od polozaja i blago varira u vremenu. Verovatnoca gubitka paketa
raste kada signal oslabi. Uredjaj ponavlja slanje ogranicen broj puta,
a svaki pokusaj trosi bateriju.

Kanal je u istom procesu kao i ostatak sistema — nema stvarnog MQTT
brokera, jer bi to zahtevalo spoljni servis i pokvarilo "sve u jednom
folderu". Interfejs je isti kao kod stvarnog transporta: send() vraca
da li je isporuceno i koliko je pokusaja bilo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

import numpy as np

from core.bus import EventBus
from core.enums import Topic


@dataclass
class Delivery:
    """Ishod jednog slanja."""

    delivered: bool
    attempts: int
    rssi_dbm: float
    bytes_sent: int
    reason: str = ""

    @property
    def failed_attempts(self) -> int:
        return self.attempts - (1 if self.delivered else 0)


@dataclass
class LinkStats:
    packets_sent: int = 0
    packets_delivered: int = 0
    packets_lost: int = 0
    retries: int = 0
    bytes_total: int = 0
    per_meter_lost: dict[str, int] = field(default_factory=dict)

    @property
    def loss_ratio(self) -> float:
        return self.packets_lost / self.packets_sent if self.packets_sent else 0.0


class RadioChannel:
    """
    Primer:
        channel = RadioChannel(settings.section("communication"), seed=42)
        outcome = channel.send("VM-Z1-03", raw_bytes, ts, forced_loss=None)
    """

    def __init__(self, cfg: dict[str, Any], seed: int = 42, bus: EventBus | None = None) -> None:
        self.rng = np.random.default_rng(seed + 7)
        self.base_loss = float(cfg.get("base_packet_loss", 0.02))
        self.rssi_mean = float(cfg.get("rssi_mean_dbm", -92.0))
        self.rssi_std = float(cfg.get("rssi_std_dbm", 7.0))
        self.weak_dbm = float(cfg.get("weak_signal_dbm", -108.0))
        self.weak_loss = float(cfg.get("weak_signal_loss", 0.25))
        self.max_retries = int(cfg.get("max_retries", 2))
        self.bus = bus
        self.stats = LinkStats()
        self._site_rssi: dict[str, float] = {}
        self.on_deliver: Callable[[str, bytes, datetime], None] | None = None

    def rssi_for(self, meter_id: str) -> float:
        """Trenutni signal: stalna komponenta po lokaciji + kratkotrajna varijacija."""
        if meter_id not in self._site_rssi:
            self._site_rssi[meter_id] = float(self.rng.normal(self.rssi_mean, self.rssi_std))
        return self._site_rssi[meter_id] + float(self.rng.normal(0.0, 2.5))

    def loss_probability(self, rssi: float) -> float:
        if rssi <= self.weak_dbm:
            # Ispod praga gubitak raste linearno do skoro sigurnog gubitka.
            excess = min(1.0, (self.weak_dbm - rssi) / 12.0)
            return min(0.95, self.weak_loss + (0.95 - self.weak_loss) * excess)
        if rssi <= self.weak_dbm + 8.0:
            return self.base_loss + (self.weak_loss - self.base_loss) * (self.weak_dbm + 8.0 - rssi) / 8.0
        return self.base_loss

    def send(self, meter_id: str, raw: bytes, ts: datetime,
             forced_loss: float | None = None) -> Delivery:
        """
        Pokusava isporuku uz ponavljanje. `forced_loss` dolazi iz scenarija
        (prekid komunikacije) i nadjacava uslove signala.
        """
        rssi = self.rssi_for(meter_id)
        loss = forced_loss if forced_loss is not None else self.loss_probability(rssi)

        attempts = 0
        delivered = False
        while attempts <= self.max_retries:
            attempts += 1
            self.stats.packets_sent += 1
            self.stats.bytes_total += len(raw)
            if self.rng.random() >= loss:
                delivered = True
                break
            self.stats.packets_lost += 1
            self.stats.per_meter_lost[meter_id] = self.stats.per_meter_lost.get(meter_id, 0) + 1
            if attempts <= self.max_retries:
                self.stats.retries += 1

        outcome = Delivery(delivered=delivered, attempts=attempts, rssi_dbm=rssi,
                           bytes_sent=len(raw) * attempts,
                           reason="" if delivered else ("prekid veze" if forced_loss else "slab signal"))

        if delivered:
            self.stats.packets_delivered += 1
            if self.on_deliver is not None:
                self.on_deliver(meter_id, raw, ts)
            if self.bus is not None:
                self.bus.publish(Topic.PACKET_SENT, {"meter_id": meter_id, "bytes": len(raw),
                                                     "attempts": attempts, "rssi": rssi},
                                 ts=ts, source="channel")
        elif self.bus is not None:
            self.bus.publish(Topic.PACKET_LOST, {"meter_id": meter_id, "attempts": attempts,
                                                 "rssi": rssi, "reason": outcome.reason},
                             ts=ts, source="channel")
        return outcome

    def summary(self) -> dict[str, Any]:
        return {
            "poslato": self.stats.packets_sent,
            "isporuceno": self.stats.packets_delivered,
            "izgubljeno": self.stats.packets_lost,
            "ponavljanja": self.stats.retries,
            "gubitak_%": round(100.0 * self.stats.loss_ratio, 2),
            "bajtova_ukupno": self.stats.bytes_total,
        }
