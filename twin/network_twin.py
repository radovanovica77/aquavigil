"""
AquaVigil / twin / network_twin.py

Digitalni blizanac mreze na nivou DMA zone.

Uci dve stvari koje nijedno pojedinacno brojilo ne moze da zna:

  * osnovni "prividni gubitak" zone — razliku ulaza i zbira brojila
    koja postoji i u ispravnoj mrezi zbog greske merenja (1-3%)
  * vezu pritiska i protoka: p = a - b * Q. Kada pritisak padne vise
    nego sto protok objasnjava, u mrezi se nesto desilo.

Ucenje se zamrzava dok gubitak odstupa od naucenog: blizanac ne sme
da nauci curenje kao novo normalno stanje.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from config.loader import NetworkRegistry
from core.models import ZoneSnapshot

from .meter_twin import MeterTwin, Welford


@dataclass
class ZoneBalance:
    zone_id: str
    ts: datetime
    window_h: float
    inlet_m3: float
    billed_m3: float
    loss_ratio: float
    baseline_ratio: float
    excess_ratio: float             # gubitak iznad naucenog osnovnog
    excess_m3: float                # isto, u m3 u prozoru
    expected_pressure: float
    actual_pressure: float


class ZoneTwin:

    def __init__(self, zone_id: str, window_hours: float = 24.0, step_hours: float = 0.25) -> None:
        self.zone_id = zone_id
        self.window_hours = window_hours
        self.step_hours = step_hours
        self.loss_baseline = Welford(0.015, 0.01, 4.0)
        self.history: deque[ZoneSnapshot] = deque(maxlen=int(window_hours / step_hours) + 1)
        self.pq_points: deque[tuple[float, float]] = deque(maxlen=400)   # (protok l/h, pritisak bar)
        self.pressure_coef: tuple[float, float] | None = None
        self.frozen = False

    def observe(self, snap: ZoneSnapshot) -> None:
        self.history.append(snap)
        flow_lph = snap.inlet_m3 * 1000.0 / self.step_hours
        if not self.frozen and snap.avg_pressure_bar > 0:
            self.pq_points.append((flow_lph, snap.avg_pressure_bar))
            if len(self.pq_points) >= 40 and len(self.pq_points) % 20 == 0:
                xs = np.array([p[0] for p in self.pq_points]); ys = np.array([p[1] for p in self.pq_points])
                if xs.std() > 1.0:
                    b, a = np.polyfit(xs, ys, 1)
                    self.pressure_coef = (float(a), float(b))

    def expected_pressure(self, flow_lph: float) -> float:
        if self.pressure_coef is None:
            return float(np.mean([p[1] for p in self.pq_points])) if self.pq_points else 3.5
        a, b = self.pressure_coef
        return a + b * flow_lph

    def balance(self, ts: datetime) -> ZoneBalance | None:
        if len(self.history) < 8:
            return None
        inlet = sum(s.inlet_m3 for s in self.history)
        billed = sum(s.billed_m3 for s in self.history)
        if inlet < 1e-3:
            return None
        ratio = (inlet - billed) / inlet
        base = self.loss_baseline.mean
        latest = self.history[-1]
        flow_lph = latest.inlet_m3 * 1000.0 / self.step_hours
        return ZoneBalance(
            zone_id=self.zone_id, ts=ts, window_h=len(self.history) * self.step_hours,
            inlet_m3=inlet, billed_m3=billed, loss_ratio=ratio, baseline_ratio=base,
            excess_ratio=ratio - base, excess_m3=max(0.0, (ratio - base) * inlet),
            expected_pressure=self.expected_pressure(flow_lph), actual_pressure=latest.avg_pressure_bar,
        )

    def learn(self, bal: ZoneBalance) -> None:
        """Poziva se jednom dnevno; osnovni gubitak se uci samo kad nema odstupanja."""
        limit = max(0.04, 3.0 * self.loss_baseline.std)
        self.frozen = bal.excess_ratio > limit
        if not self.frozen:
            self.loss_baseline.update(bal.loss_ratio)


class NetworkTwin:
    """Blizanci svih zona i svih mernih mesta, na jednom mestu."""

    def __init__(self, registry: NetworkRegistry, households: dict[str, Any],
                 step_hours: float = 0.25, window_hours: float = 24.0) -> None:
        self.registry = registry
        self.meters: dict[str, MeterTwin] = {
            spec.meter_id: MeterTwin(spec, households, step_hours) for spec in registry.specs
        }
        self.zones: dict[str, ZoneTwin] = {
            z.zone_id: ZoneTwin(z.zone_id, window_hours, step_hours) for z in registry.zones
        }
        self.zone_members: dict[str, list[str]] = {
            z.zone_id: [s.meter_id for s in registry.by_zone(z.zone_id) if not s.is_inlet]
            for z in registry.zones
        }
        self._last_closed_day: dict[str, Any] = {}

    def meter(self, meter_id: str) -> MeterTwin:
        return self.meters[meter_id]

    def zone(self, zone_id: str) -> ZoneTwin:
        return self.zones[zone_id]

    def observe_readings(self, readings, arrival: datetime) -> None:
        for reading in readings:
            twin = self.meters.get(reading.meter_id)
            if twin is None:
                continue
            twin.observe(reading, arrival)
            # zatvaranje prethodnog dana kada stigne prvo ocitavanje novog
            day = reading.ts.date()
            last = self._last_closed_day.get(reading.meter_id)
            if last is not None and day > last:
                twin.close_day(last)
            if last is None or day > last:
                self._last_closed_day[reading.meter_id] = day

    def observe_zones(self, snapshots: dict[str, ZoneSnapshot]) -> None:
        for zone_id, snap in snapshots.items():
            if zone_id in self.zones:
                self.zones[zone_id].observe(snap)

    def expected_zone_daily(self, zone_id: str) -> float:
        return sum(self.meters[m].expected_daily() for m in self.zone_members.get(zone_id, []))

    def meter_deficits(self, zone_id: str, days: int = 1) -> dict[str, float]:
        """
        Manjak registrovane potrosnje po brojilu u zoni (ocekivano - registrovano),
        u litrima, za poslednjih `days` zatvorenih dana. Pozitivno = brojilo
        pokazuje manje nego sto bi trebalo.
        """
        result: dict[str, float] = {}
        for meter_id in self.zone_members.get(zone_id, []):
            recs = self.meters[meter_id].recent_days(days)
            if not recs:
                continue
            deficit = sum(r.expected_l - r.registered_l for r in recs)
            result[meter_id] = deficit
        return result

    def summary_df(self):
        import pandas as pd
        return pd.DataFrame([t.snapshot() for t in self.meters.values()])

    # -- cuvanje stanja ---------------------------------------------------------

    def persist(self, store, run_id: str) -> int:
        """
        Upisuje nauceno stanje blizanca u bazu.

        Bez ovoga blizanac nestaje sa krajem simulacije, pa se na dashboardu
        ne bi moglo prikazati OCEKIVANO ponasanje uz stvarno izmereno — a
        upravo je ta razlika ono na osnovu cega detektori rade.
        """
        profile_rows = []
        state_rows = []

        for meter_id, twin in self.meters.items():
            for (hour, weekend), slot in twin.slots.items():
                std = slot.std
                profile_rows.append({
                    "run_id": run_id, "meter_id": meter_id, "hour": int(hour),
                    "weekend": int(bool(weekend)),
                    "expected_liters_h": round(slot.mean / max(twin.step_hours, 1e-6), 4),
                    "std_liters_h": round((std if std == std and std != float("inf") else 0.0)
                                          / max(twin.step_hours, 1e-6), 4),
                })
            night_std = twin.night_baseline.std
            state_rows.append({
                "run_id": run_id, "meter_id": meter_id,
                "expected_daily_l": round(twin.expected_daily(), 3),
                "night_baseline_lph": round(twin.night_baseline.mean, 3),
                "night_std_lph": round(night_std if night_std == night_std
                                       and night_std != float("inf") else 0.0, 3),
                "pressure_bar": round(twin.pressure.mean, 4),
                "temperature_c": round(twin.temperature.mean, 3),
                "daily_ratio": round(twin.daily_ratio.mean, 4),
                "reference_ratio": round(twin.reference_ratio, 4),
                "days_learned": int(twin.days_learned),
                "observations": int(twin.observations),
            })

        store.db.insert_many("twin_profile", profile_rows, replace=True)
        store.db.insert_many("twin_state", state_rows, replace=True)
        return len(state_rows)
