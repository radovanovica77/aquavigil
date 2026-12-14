"""
AquaVigil / twin / meter_twin.py

Digitalni blizanac jednog mernog mesta.

Blizanac odrzava model ocekivanog ponasanja brojila i uredjaja:

  * ocekivana potrosnja po satu u danu, posebno za radne dane i vikend
  * uobicajeni nocni minimum protoka
  * uobicajeni pritisak na prikljucku
  * brzina praznjenja baterije
  * odnos registrovane i ocekivane potrosnje po danu

Model pocinje od apriornog znanja (profil iz konfiguracije: koliko
domacinstvo ovog tipa trosi i kada) i uci iz svakog ocitavanja. Ucenje
je robusno: sat u kome je prijavljena velika anomalija ne ulazi u
statistiku, da blizanac ne bi "naucio" curenje kao normalno stanje.

Detektori ne rade sa sirovim brojevima, nego sa odstupanjem od
blizanca — zato isti prag radi i za stan sa dva ukucana i za fabriku.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np

from config.loader import MeterSpec
from core.models import Reading


class Welford:
    """Tekuca srednja vrednost i varijansa, sa mogucnoscu apriornih pseudo-uzoraka."""

    def __init__(self, prior_mean: float = 0.0, prior_std: float = 1.0, prior_n: float = 0.0) -> None:
        self.n = float(prior_n)
        self.mean = float(prior_mean)
        self.m2 = float(prior_std ** 2) * max(self.n, 1.0)

    def update(self, x: float, weight: float = 1.0) -> None:
        self.n += weight
        delta = x - self.mean
        self.mean += weight * delta / self.n
        self.m2 += weight * delta * (x - self.mean)

    @property
    def var(self) -> float:
        return self.m2 / self.n if self.n > 1 else float("inf")

    @property
    def std(self) -> float:
        v = self.var
        return math.sqrt(v) if math.isfinite(v) else float("inf")

    def zscore(self, x: float, floor: float = 1e-6) -> float:
        std = self.std
        if not math.isfinite(std):
            return 0.0
        return (x - self.mean) / max(std, floor)


@dataclass
class DailyRecord:
    day: date
    registered_l: float = 0.0
    expected_l: float = 0.0
    night_min_lph: float | None = None
    night_samples: list[float] = field(default_factory=list)
    samples: int = 0
    step_values: list[tuple[int, float]] = field(default_factory=list)   # (sat, litara) po koraku

    @property
    def ratio(self) -> float | None:
        return self.registered_l / self.expected_l if self.expected_l > 1e-6 else None


class MeterTwin:

    PRIOR_N = 2.0            # tezina apriornog profila u pseudo-uzorcima (slaba: podaci brzo prevladaju)
    NIGHT_HOURS = (2, 4)
    FAST_LEARN_DAYS = 10     # posle ovoliko dana profil se menja sporo
    SLOW_WEIGHT = 0.0        # posle ucenja profil je zamrznut: on je referenca za drift i pad potrosnje
    REFERENCE_DAYS = (2, 8)  # dani (od pocetka) iz kojih se uzima referentni odnos reg/ocek

    def __init__(self, spec: MeterSpec, households: dict[str, Any], step_hours: float = 0.25) -> None:
        self.spec = spec
        self.meter_id = spec.meter_id
        self.step_hours = step_hours
        kind = spec.meter.kind.value
        archetype = households.get("archetypes", {}).get(kind, {})
        self.base_flow_lph = float(archetype.get("base_flow_lph", 0.0))
        self.weekend_factor = float(archetype.get("weekend_factor", 1.0))
        variability = float(archetype.get("variability", 0.2))
        self.variability = variability

        # -- apriorni satni profil iz uredjaja domacinstva
        weights = np.zeros(24)
        fixtures = households.get("fixtures", {})
        for name in archetype.get("fixtures", []):
            fx = fixtures.get(name)
            if not fx:
                continue
            h = np.asarray(fx["hourly_weights"], dtype=float)
            uses = float(fx["uses_per_person_day"]) * (sum(fx["volume_l"]) / 2.0)
            weights += uses * h / h.sum()
        self.hour_fraction = weights / weights.sum() if weights.sum() > 0 else np.full(24, 1 / 24)

        event_lpd = max(0.0, spec.base_lpd - self.base_flow_lph * 24.0)
        self.slots: dict[tuple[int, bool], Welford] = {}
        for hour in range(24):
            for weekend in (False, True):
                mean = (event_lpd * self.hour_fraction[hour] * (self.weekend_factor if weekend else 1.0)
                        + self.base_flow_lph) * step_hours
                std = max(0.5, mean * (0.6 + variability))
                self.slots[(hour, weekend)] = Welford(mean, std, self.PRIOR_N)

        self.night_baseline = Welford(self.base_flow_lph, max(1.0, 0.3 * self.base_flow_lph + 2.0), 3.0)
        self.pressure = Welford(3.5, 0.3, 2.0)
        self.temperature = Welford(14.0, 1.5, 2.0)
        self.rssi = Welford(-92.0, 6.0, 2.0)
        self.daily_ratio = Welford(1.0, 0.25, 3.0)

        self.days: dict[date, DailyRecord] = {}
        self.battery_track: deque[tuple[datetime, float]] = deque(maxlen=200)
        self.last_reading: Reading | None = None
        self.last_volume_m3: float | None = None
        self.last_volume_change: datetime | None = None
        self.last_arrival: datetime | None = None
        self.observations = 0
        self.frozen_learning = False       # postavlja se dok traje potvrdjena anomalija
        self.ratio_days_learned = 0        # odnos reg/ocek se uci samo prvih dana
        self.days_learned = 0              # koliko dana je profil ucio
        self.reference_ratios: list[float] = []   # odnosi iz referentnog perioda (za drift)

    # -- ocekivanja -----------------------------------------------------------

    def expected_liters(self, ts: datetime) -> float:
        return max(0.0, self.slots[(ts.hour, ts.weekday() >= 5)].mean)

    def expected_daily(self, day: date | None = None) -> float:
        weekend = day.weekday() >= 5 if day else False
        steps_per_hour = int(round(1.0 / self.step_hours))
        return sum(self.slots[(h, weekend)].mean for h in range(24)) * steps_per_hour

    def zscore_liters(self, reading: Reading) -> float:
        return self.slots[(reading.ts.hour, reading.ts.weekday() >= 5)].zscore(reading.interval_liters, floor=0.5)

    def night_excess_lph(self, day: date) -> float | None:
        """Za koliko je nocni minimum tog dana premasio uobicajeni."""
        rec = self.days.get(day)
        if rec is None or rec.night_min_lph is None:
            return None
        return rec.night_min_lph - self.night_baseline.mean

    def is_night(self, ts: datetime) -> bool:
        return self.NIGHT_HOURS[0] <= ts.hour < self.NIGHT_HOURS[1]

    def hours_since_volume_change(self, now: datetime) -> float:
        if self.last_volume_change is None:
            return 0.0
        return (now - self.last_volume_change).total_seconds() / 3600.0

    def battery_slope_pct_per_day(self) -> float | None:
        """Nagib praznjenja iz poslednjih tacaka; negativan broj."""
        if len(self.battery_track) < 6:
            return None
        t0 = self.battery_track[0][0]
        xs = np.array([(t - t0).total_seconds() / 86400.0 for t, _ in self.battery_track])
        ys = np.array([p for _, p in self.battery_track])
        if xs.max() - xs.min() < 0.5:
            return None
        slope = float(np.polyfit(xs, ys, 1)[0])
        return slope

    def battery_days_left(self) -> float | None:
        slope = self.battery_slope_pct_per_day()
        if slope is None or slope >= -1e-4 or self.last_reading is None:
            return None
        return self.last_reading.battery_pct / (-slope)

    @property
    def reference_ratio(self) -> float:
        """Odnos registrovano/ocekivano koji je brojilo imalo dok je profil ucen."""
        if not self.reference_ratios:
            return 1.0
        return sum(self.reference_ratios) / len(self.reference_ratios)

    @property
    def reference_complete(self) -> bool:
        return self.days_learned > self.REFERENCE_DAYS[1]

    def recent_days(self, n: int, before: date | None = None) -> list[DailyRecord]:
        days = sorted(self.days)
        if before is not None:
            days = [d for d in days if d < before]
        return [self.days[d] for d in days[-n:]]

    # -- ucenje ---------------------------------------------------------------

    def observe(self, reading: Reading, arrival: datetime) -> None:
        self.observations += 1
        self.last_arrival = arrival
        ts = reading.ts
        day = ts.date()
        rec = self.days.setdefault(day, DailyRecord(day))
        rec.registered_l += reading.interval_liters
        rec.expected_l += self.expected_liters(ts)
        rec.samples += 1

        # nocni minimum protoka
        if self.is_night(ts):
            rec.night_samples.append(reading.flow_lph)
            rec.night_min_lph = min(rec.night_samples)

        # promena stanja brojila (za zaglavljeno)
        if self.last_volume_m3 is None or abs(reading.volume_m3 - self.last_volume_m3) > 1e-6:
            self.last_volume_change = ts
        self.last_volume_m3 = reading.volume_m3

        rec.step_values.append((ts.hour, reading.interval_liters))

        # sporo promenljive velicine uce se odmah; profil potrosnje tek na kraju dana
        if not self.frozen_learning:
            if reading.pressure_bar is not None:
                self.pressure.update(reading.pressure_bar, weight=0.3)
            if reading.temperature_c is not None and abs(self.temperature.zscore(reading.temperature_c)) < 3.5:
                self.temperature.update(reading.temperature_c, weight=0.3)
            self.rssi.update(reading.rssi_dbm, weight=0.3)

        self.battery_track.append((ts, reading.battery_pct))
        self.last_reading = reading

    def close_day(self, day: date) -> DailyRecord | None:
        """
        Zavrsni obracun dana.

        Profil potrosnje se uci iz celog dana odjednom, i to samo ako dan
        u celini nije anomalan (odnos registrovano/ocekivano u razumnom
        opsegu). Ucenje po pojedinacnom uzorku bi odbacivalo legitimne
        siljke (tus, ves masina) i profil bi klizio nanize.
        """
        rec = self.days.get(day)
        if rec is None or rec.samples < 48:
            return rec

        ratio = rec.ratio
        weekend = day.weekday() >= 5
        # iskljucuju se samo ocigledno anomalni dani (nula, pucanje); visoki dani su legitimni
        day_ok = ratio is not None and 0.3 < ratio < 4.0 and not self.frozen_learning
        if day_ok:
            weight = 1.0 if self.days_learned < self.FAST_LEARN_DAYS else self.SLOW_WEIGHT
            for hour, liters in rec.step_values:
                self.slots[(hour, weekend)].update(liters, weight=weight)
            self.days_learned += 1
        rec.step_values = []                       # oslobadja memoriju

        if rec.night_min_lph is not None and not self.frozen_learning:
            excess = rec.night_min_lph - self.night_baseline.mean
            if excess < max(6.0, 3.0 * self.night_baseline.std):
                self.night_baseline.update(rec.night_min_lph)
        if day_ok and 0.4 < ratio < 2.5 and self.REFERENCE_DAYS[0] <= self.days_learned <= self.REFERENCE_DAYS[1]:
            self.daily_ratio.update(ratio, weight=1.0)
            self.reference_ratios.append(ratio)
            self.ratio_days_learned += 1
        return rec

    def snapshot(self) -> dict[str, Any]:
        """Za prikaz na dashboardu."""
        return {
            "meter_id": self.meter_id,
            "ocekivano_dnevno_l": round(self.expected_daily(), 1),
            "nocni_minimum_lph": round(self.night_baseline.mean, 2),
            "pritisak_bar": round(self.pressure.mean, 2),
            "baterija_dana": None if self.battery_days_left() is None else round(self.battery_days_left()),
            "odnos_reg_ocek": round(self.daily_ratio.mean, 3),
            "opservacija": self.observations,
        }
