"""
AquaVigil / simulation / demand.py

Stohasticki generator potrosnje.

Potrosnja se gradi od pojedinacnih dogadjaja (pustanje vode u WC-u,
tusiranje, ciklus ves masine), a ne od glatke krive. U svakom koraku se
za svaki uredjaj izvuce broj dogadjaja iz Poasonove raspodele cija
ocekivana vrednost zavisi od sata u danu, broja ukucana, dana u nedelji
i meseca. Rezultat je isprekidana kriva sa siljcima, kakva je stvarna.

Kalibracija: za svako merno mesto se izracuna faktor tako da prosecna
dnevna potrosnja odgovara vrednosti base_lpd iz meters.yaml — istoj
koja je upisana u EPANET model. Time su generator i hidraulika
usaglaseni.

Vazno: generator ne pravi nasumicna odsustva korisnika. Odsustvo se
zadaje iskljucivo kroz scenario, jer bi nepoznata "prava istina"
onemogucila merenje laznih alarma.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from config.loader import MeterSpec, NetworkRegistry
from core.clock import Tick

TYPICAL_LPD_PER_PERSON = 140.0


@dataclass
class FixtureSpec:
    name: str
    vol_min: float
    vol_max: float
    uses_per_person_day: float
    hourly: np.ndarray            # normalizovane tezine po satu, zbir = 1
    seasonal: bool = False

    @property
    def mean_volume(self) -> float:
        return (self.vol_min + self.vol_max) / 2.0


class MeterDemand:
    """Generator za jedno merno mesto."""

    def __init__(self, spec: MeterSpec, archetype: dict[str, Any],
                 fixtures: dict[str, FixtureSpec], seasonality: dict[str, Any],
                 rng: np.random.Generator) -> None:
        self.spec = spec
        self.rng = rng
        self.kind = spec.meter.kind.value
        self.fixtures = [fixtures[name] for name in archetype.get("fixtures", []) if name in fixtures]
        self.scale = float(archetype.get("scale", 1.0))
        self.weekend_factor = float(archetype.get("weekend_factor", 1.0))
        self.base_flow_lph = float(archetype.get("base_flow_lph", 0.0))
        self.variability = float(archetype.get("variability", 0.2))
        self.workday = archetype.get("workday_hours") or archetype.get("shift_hours")
        self.monthly = list(seasonality.get("monthly", [1.0] * 12))

        # Broj "ekvivalentnih osoba": za domacinstva stvaran broj ukucana,
        # za privredu izveden iz dnevne potrosnje.
        persons = spec.meter.household_size
        if persons <= 0:
            persons = max(1.0, spec.base_lpd / TYPICAL_LPD_PER_PERSON)
        self.persons = float(persons)

        # Kalibracija: koliko litara dnevno fixtures daju "iz kutije", uracunavsi
        # radno vreme (van njega samo 8% aktivnosti) i vikend, da bi nedeljni
        # prosek odgovarao base_lpd — istoj vrednosti koja stoji u EPANET modelu.
        raw_daily = 0.0
        for f in self.fixtures:
            if self.workday:
                inside = sum(f.hourly[h] for h in range(self.workday[0], self.workday[1]))
                time_factor = inside + 0.08 * (1.0 - inside)
            else:
                time_factor = 1.0
            raw_daily += f.uses_per_person_day * self.persons * f.mean_volume * time_factor
        week_factor = (5.0 + 2.0 * self.weekend_factor) / 7.0
        target = max(0.0, spec.base_lpd - self.base_flow_lph * 24.0)
        self.calibration = (target / (raw_daily * week_factor)) if raw_daily > 0 else 0.0

        self._day_key: tuple[int, int] | None = None
        self._day_factor = 1.0

    def _daily_factor(self, tick: Tick) -> float:
        """Dnevno odstupanje se izvlaci jednom dnevno, ne u svakom koraku."""
        key = (tick.ts.year, tick.day_index)
        if key != self._day_key:
            self._day_key = key
            self._day_factor = max(0.35, 1.0 + self.rng.normal(0.0, self.variability))
        return self._day_factor

    def liters(self, tick: Tick) -> float:
        """Stvarna potrosnja u ovom koraku, u litrima."""
        hours = tick.step_hours
        hour = tick.ts.hour
        base = self.base_flow_lph * hours

        if not self.fixtures or self.calibration <= 0:
            return base

        multiplier = self.scale * self.calibration * self._daily_factor(tick)
        multiplier *= self.monthly[tick.ts.month - 1]
        if tick.is_weekend:
            multiplier *= self.weekend_factor
        if self.workday and not (self.workday[0] <= hour < self.workday[1]):
            multiplier *= 0.08          # van radnog vremena samo povremeno pustanje vode

        total = base
        summer = tick.ts.month in (5, 6, 7, 8, 9)
        for fixture in self.fixtures:
            if fixture.seasonal and not summer:
                continue
            expected = (fixture.uses_per_person_day * self.persons
                        * fixture.hourly[hour] * hours * multiplier)
            events = self.rng.poisson(expected) if expected > 0 else 0
            if events:
                total += float(self.rng.uniform(fixture.vol_min, fixture.vol_max, size=events).sum())
        return total


class DemandGenerator:
    """
    Generator za sva merna mesta.

    Primer:
        gen = DemandGenerator(registry, households, seed=42)
        potrosnja = gen.step(tick)      # {meter_id: litara}
    """

    def __init__(self, registry: NetworkRegistry, households: dict[str, Any], seed: int = 42) -> None:
        fixtures = {}
        for name, raw in households.get("fixtures", {}).items():
            weights = np.asarray(raw["hourly_weights"], dtype=float)
            fixtures[name] = FixtureSpec(
                name=raw.get("name", name),
                vol_min=float(raw["volume_l"][0]),
                vol_max=float(raw["volume_l"][1]),
                uses_per_person_day=float(raw["uses_per_person_day"]),
                hourly=weights / weights.sum(),
                seasonal=bool(raw.get("seasonal", False)),
            )

        archetypes = households.get("archetypes", {})
        seasonality = households.get("seasonality", {})
        master = np.random.default_rng(seed)

        self.meters: dict[str, MeterDemand] = {}
        for index, spec in enumerate(registry.consumer_specs):
            archetype = archetypes.get(spec.meter.kind.value, archetypes.get("household", {}))
            # Svako merno mesto ima sopstveni tok slucajnih brojeva izveden iz
            # glavnog semena — dodavanje brojila ne menja potrosnju ostalih.
            rng = np.random.default_rng(master.integers(0, 2**32 - 1) + index)
            self.meters[spec.meter_id] = MeterDemand(spec, archetype, fixtures, seasonality, rng)

        self.water_temp = list(seasonality.get("water_temp_c", [13.0] * 12))

    def step(self, tick: Tick) -> dict[str, float]:
        return {meter_id: gen.liters(tick) for meter_id, gen in self.meters.items()}

    def water_temperature(self, tick: Tick) -> float:
        """Temperatura vode u mrezi: sezonska osnova plus blaga dnevna oscilacija."""
        base = self.water_temp[tick.ts.month - 1]
        return base + 0.6 * np.sin((tick.hour - 15.0) / 24.0 * 2 * np.pi)

    def expected_daily(self, meter_id: str) -> float:
        return self.meters[meter_id].spec.base_lpd if meter_id in self.meters else 0.0
