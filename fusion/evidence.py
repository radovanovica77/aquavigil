"""
AquaVigil / fusion / evidence.py

Priprema dokaza pre kombinovanja.

Sirovi dokazi ne mogu da se kombinuju onako kako su emitovani, iz tri razloga:

  1. STAROST. Dokaz od pre tri dana ne vredi kao dokaz od pre sat vremena.
     Svaki dokaz se oslabljuje eksponencijalno sa vremenom (poluvreme iz
     konfiguracije), tako sto se oduzeta masa prebacuje na neznanje.

  2. POUZDANOST IZVORA. D4 (prognoza) gresi cesce od D5 (baterija).
     Shaferovo diskontovanje po pouzdanosti detektora sprecava da slab
     detektor sam donese presudu.

  3. ZAVISNOST. Dempsterovo pravilo pretpostavlja NEZAVISNE dokaze. Ako
     isti detektor emituje pet puta isti nalaz, kombinovanje bi ga
     petostruko pojacalo i lazno stvorilo sigurnost. Zato se dokazi
     grupisu po detektoru i po tvrdnji: iz svake grupe ulazi samo
     najjaci dokaz, a ponavljanje daje samo blago pojacanje.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable

from core.enums import DetectorId
from core.models import Evidence

from .dempster_shafer import THETA, MassMap, discount, normalize

REPEAT_BOOST = 0.06          # koliko ponavljanje istog nalaza pojacava pouzdanost
REPEAT_MAX = 0.18


@dataclass
class PreparedEvidence:
    """Dokaz spreman za kombinovanje, sa tragom sta mu je uradjeno."""

    evidence: Evidence
    masses: MassMap
    age_hours: float
    decay: float                    # faktor zbog starosti (1 = svez)
    reliability: float              # pouzdanost detektora
    repeats: int = 1
    weight: float = 1.0             # ukupan faktor: decay * reliability (+ ponavljanja)

    @property
    def detector(self) -> DetectorId:
        return self.evidence.detector

    @property
    def note(self) -> str:
        return self.evidence.note

    def top_claim(self) -> str:
        """Tvrdnja dokaza kao tekstualni kljuc — za grupisanje ponavljanja."""
        best = max((kv for kv in self.evidence.masses.items() if kv[0] != THETA),
                   key=lambda kv: kv[1], default=None)
        if best is None:
            return "theta"
        return "|".join(sorted(c.value for c in best[0]))


class EvidencePreparer:

    def __init__(self, settings: Any) -> None:
        cfg = settings.section("fusion")
        self.window = timedelta(hours=float(cfg.get("window_hours", 6)))
        self.half_life = float(cfg.get("decay_half_life_hours", 3.0))
        self.reliability: dict[str, float] = dict(cfg.get("detector_reliability", {}))
        self.default_reliability = 0.75
        self.min_weight = 0.05                # ispod ovoga dokaz nema uticaja

    def reliability_of(self, detector: DetectorId) -> float:
        return float(self.reliability.get(detector.value, self.default_reliability))

    def decay_factor(self, age_hours: float, detector: DetectorId | None = None) -> float:
        """
        Eksponencijalno opadanje. Dnevni nalazi (D3, D4, D7) traju duze,
        jer se i sami odnose na ceo dan — inace bi istekli pre nego sto
        stigne sledeci.
        """
        half = self.half_life
        if detector in (DetectorId.D3_ZONE_BALANCE, DetectorId.D4_FORECAST_BILLING,
                        DetectorId.D7_METER_HEALTH):
            half = max(half, 18.0)
        return math.pow(0.5, max(0.0, age_hours) / half)

    def prepare(self, items: Iterable[Evidence], now: datetime,
                window: timedelta | None = None) -> list[PreparedEvidence]:
        """
        Priprema dokaze za jedan subjekt: filtrira po prozoru, grupise po
        detektoru i tvrdnji, i vraca po jedan pripremljen dokaz iz grupe.
        """
        window = window or self.window
        groups: dict[tuple[str, str], list[tuple[Evidence, float]]] = {}

        for evidence in items:
            age = (now - evidence.ts).total_seconds() / 3600.0
            if age < -0.01 or evidence.ts < now - window:
                continue
            decay = self.decay_factor(age, evidence.detector)
            if decay < self.min_weight:
                continue
            key = (evidence.detector.value, self._claim(evidence))
            groups.setdefault(key, []).append((evidence, decay))

        prepared: list[PreparedEvidence] = []
        for (detector_value, _), entries in groups.items():
            # najjaci dokaz u grupi: jacina puta svezina
            entries.sort(key=lambda e: -(e[0].strength * e[1]))
            best, decay = entries[0]
            repeats = len(entries)
            reliability = self.reliability_of(best.detector)
            # ponavljanje istog nalaza iz vise nezavisnih trenutaka blago pojacava
            boost = min(REPEAT_MAX, REPEAT_BOOST * (repeats - 1))
            effective = min(0.98, reliability + boost) * decay
            masses = discount(normalize(dict(best.masses)), effective)
            age = (now - best.ts).total_seconds() / 3600.0
            prepared.append(PreparedEvidence(evidence=best, masses=masses, age_hours=age,
                                             decay=decay, reliability=reliability,
                                             repeats=repeats, weight=effective))

        prepared.sort(key=lambda p: -p.weight)
        return prepared

    @staticmethod
    def _claim(evidence: Evidence) -> str:
        best = max((kv for kv in evidence.masses.items() if kv[0] != THETA),
                   key=lambda kv: kv[1], default=None)
        if best is None:
            return "theta"
        return "|".join(sorted(c.value for c in best[0]))
