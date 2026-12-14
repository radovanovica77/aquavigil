"""
AquaVigil / simulation / battery.py

Model baterije mernog uredjaja.

Potrosnja se sastoji od cetiri dela:
  * mirovanje   — stalna struja mikrokontrolera i sata (mikroamperi)
  * merenje     — svako ocitavanje senzora
  * javljanje   — svaki poslat paket; neuspesan pokusaj kosta vise
  * ventil      — retko, ali skupo (motor)

Odnos je kljucan za modul 5: javljanje je oko 30 puta skuplje od
merenja. Zato uredjaj moze da meri cesto, a da salje retko — i zato
sistem pomera raspored javljanja, a ne raspored merenja.

Napon se izvodi iz stanja napunjenosti po uproscenoj krivoj litijumske
celije: ravan skoro do kraja, pa nagli pad. Upravo taj nagli pad je
signal koji detektor D5 koristi da najavi praznjenje.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass
class BatteryUsage:
    sleep_hours: float = 0.0
    samples: int = 0
    packets: int = 0
    failed_packets: int = 0
    valve_cycles: int = 0
    payload_bytes: int = 0


class Battery:

    def __init__(self, cfg: dict[str, Any], link: str = "nb_iot", initial_pct: float = 100.0) -> None:
        self.capacity_mah = float(cfg.get("capacity_mah", 8500.0))
        self.nominal_v = float(cfg.get("nominal_voltage", 3.6))
        self.cutoff_v = float(cfg.get("cutoff_voltage", 3.0))
        self.sleep_ua = float(cfg.get("sleep_current_ua", 12.0))
        self.sample_cost = float(cfg.get("sample_cost_mah", 0.004))
        self.packet_cost = float(cfg.get("packet_cost_mah", {}).get(link, 0.11))
        self.retry_penalty = float(cfg.get("retransmit_penalty", 1.6))
        self.valve_cost = float(cfg.get("valve_cycle_cost_mah", 2.5))
        self.self_discharge = float(cfg.get("self_discharge_pct_year", 1.0))

        self.used_mah = self.capacity_mah * (1.0 - initial_pct / 100.0)
        self.drain_multiplier = 1.0
        self._recent: deque[tuple[float, float]] = deque(maxlen=96)   # (sati, mAh) za procenu veka

    # -- stanje -------------------------------------------------------------

    @property
    def pct(self) -> float:
        return max(0.0, 100.0 * (1.0 - self.used_mah / self.capacity_mah))

    @property
    def depleted(self) -> bool:
        return self.pct <= 0.5

    @property
    def voltage(self) -> float:
        """Uproscena kriva litijumske celije: ravna do ~20%, zatim strm pad."""
        soc = self.pct / 100.0
        if soc > 0.20:
            return self.nominal_v - 0.05 * (1.0 - soc)
        return self.cutoff_v + (self.nominal_v - 0.04 - self.cutoff_v) * (soc / 0.20)

    def set_pct(self, pct: float) -> None:
        self.used_mah = self.capacity_mah * (1.0 - max(0.0, min(100.0, pct)) / 100.0)

    # -- potrosnja ----------------------------------------------------------

    def consume(self, usage: BatteryUsage) -> float:
        """Obracunava potrosnju za jedan korak i vraca potroseno u mAh."""
        mah = self.sleep_ua * usage.sleep_hours / 1000.0
        mah += usage.samples * self.sample_cost
        # Duzi paket trosi vise: osnovna cena je za 24 bajta.
        size_factor = 1.0 + max(0.0, usage.payload_bytes - 24) / 200.0
        mah += usage.packets * self.packet_cost * size_factor
        mah += usage.failed_packets * self.packet_cost * self.retry_penalty
        mah += usage.valve_cycles * self.valve_cost
        mah += self.capacity_mah * (self.self_discharge / 100.0) * usage.sleep_hours / 8760.0
        mah *= self.drain_multiplier

        self.used_mah = min(self.capacity_mah, self.used_mah + mah)
        self._recent.append((usage.sleep_hours, mah))
        return mah

    def estimated_days_left(self) -> float:
        """Procena preostalog veka na osnovu potrosnje u poslednjih ~24 sata."""
        hours = sum(h for h, _ in self._recent)
        mah = sum(m for _, m in self._recent)
        if hours <= 0 or mah <= 0:
            return float("inf")
        per_day = mah / hours * 24.0
        return (self.capacity_mah - self.used_mah) / per_day

    def __repr__(self) -> str:
        return f"Battery({self.pct:.1f}%, {self.voltage:.2f} V)"
