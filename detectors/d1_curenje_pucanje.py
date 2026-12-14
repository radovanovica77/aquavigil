"""
AquaVigil / detectors / d1_curenje_pucanje.py

D1 — Curenje i pucanje cevi.

Dva razlicita fizicka potpisa:

  * curenje  — mali, ali NEPREKIDAN protok. Nocu (02-04h) legitimna
    potrosnja domacinstva pada na nulu; ako minimalni protok u tom
    prozoru ostane iznad nule vise noci zaredom, voda negde otice.
    Dokaz jaca sa svakom noci.

  * pucanje  — nagli skok protoka daleko iznad svega sto blizanac
    ocekuje za taj sat. Dokaz je trenutan i jak.

Dnevna potrosnja je previse "siljasta" (tus, ves masina) da bi se
curenje videlo u njoj; zato D1 namerno ne gleda dnevne intervale, nego
iskljucivo nocni minimum i nagle skokove.
"""

from __future__ import annotations

from datetime import datetime

from core.enums import CauseType, DetectorId
from core.models import Reading

from .base import Detector, saturate, subset


class LeakBurstDetector(Detector):
    id = DetectorId.D1_LEAK_BURST

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.leak_min = float(self.cfg.get("leak_min_lph", 8.0))
        self.persist = int(self.cfg.get("leak_persist_nights", 2))
        self.burst_factor = float(self.cfg.get("burst_factor", 6.0))
        self.burst_abs = float(self.cfg.get("burst_abs_lph", 900.0))
        self.streak: dict[str, int] = {}
        self.burst_active: dict[str, datetime] = {}
        self.burst_run: dict[str, int] = {}

    def on_readings(self, readings: list[Reading], arrival: datetime) -> None:
        meter_id = readings[0].meter_id
        if not self.is_consumer(meter_id):
            return
        twin = self.ctx.twins.meter(meter_id)
        step_h = self.ctx.step_hours

        for r in readings:
            if not r.is_usable:
                continue
            expected_l = twin.expected_liters(r.ts)
            expected_lph = expected_l / step_h

            # -- pucanje: nagli skok
            threshold = max(self.burst_abs, self.burst_factor * max(expected_lph, 20.0))
            above = r.flow_lph > threshold
            self.burst_run[meter_id] = self.burst_run.get(meter_id, 0) + 1 if above else 0
            # kada i ves masina u istom kvartu daju 1000+ l/h, ali ne dva kvarta zaredom
            if above and self.burst_run[meter_id] >= 2:
                ratio = r.flow_lph / threshold
                mass = 0.55 + saturate(ratio - 1.0, 1.5, 0.35)
                twin.frozen_learning = True
                self.burst_active[meter_id] = r.ts
                self.emit(meter_id, {CauseType.PIPE_BURST: mass}, strength=min(1.0, 0.6 + 0.1 * ratio),
                          ts=arrival, features={"protok_lph": r.flow_lph, "prag_lph": threshold,
                                                "ocekivano_lph": expected_lph, "vreme": r.ts.isoformat()},
                          note=f"Protok {r.flow_lph:.0f} l/h, {ratio:.1f}x iznad praga pucanja")
            elif meter_id in self.burst_active and (r.ts - self.burst_active[meter_id]).total_seconds() > 3600:
                twin.frozen_learning = False
                del self.burst_active[meter_id]

    def on_day_closed(self, meter_id: str, day, record) -> None:
        if not self.is_consumer(meter_id) or record.night_min_lph is None:
            return
        twin = self.ctx.twins.meter(meter_id)
        night_min = record.night_min_lph
        baseline = twin.night_baseline.mean
        excess = night_min - baseline
        limit = max(self.leak_min, baseline + max(4.0, 2.0 * twin.night_baseline.std))

        # arrival ~ pocetak sledeceg dana kada je dan zatvoren
        ts = datetime.combine(day, datetime.min.time()).replace(hour=23, minute=59)
        # Ako je i dnevna potrosnja porasla u istoj meri kao nocna, cela potrosnja je
        # skalirana (pogon radi jace) — curenje dodaje KONSTANTU, ne mnozi profil.
        day_ratio = record.ratio or 1.0
        scaled = (baseline > 20.0 and day_ratio > 1.4
                  and abs((night_min / max(baseline, 1.0)) / day_ratio - 1.0) < 0.4)

        if night_min >= limit and excess > 0 and scaled:
            ts = datetime.combine(day, datetime.min.time()).replace(hour=23, minute=59)
            self.emit(meter_id, {CauseType.NORMAL: 0.35, CauseType.HOUSEHOLD_LEAK: 0.1}, strength=0.4, ts=ts,
                      features={"nocni_min_lph": night_min, "osnova_lph": baseline, "dnevni_odnos": day_ratio, "dan": str(day)},
                      note=f"Nocni protok {night_min:.0f} l/h, ali i dnevna potrosnja {day_ratio:.1f}x: cela potrosnja skalirana")
            return

        if night_min >= limit and excess > 0:
            self.streak[meter_id] = self.streak.get(meter_id, 0) + 1
            n = self.streak[meter_id]
            if night_min > self.burst_abs:
                masses = {CauseType.PIPE_BURST: 0.7}
                note = f"Nocni protok {night_min:.0f} l/h — razmere pucanja"
            else:
                base = 0.35 if n < self.persist else 0.55
                mass = min(0.88, base + 0.08 * (n - 1) + saturate(excess, 40.0, 0.2))
                masses = {CauseType.HOUSEHOLD_LEAK: mass}
                note = f"Nocni minimum {night_min:.1f} l/h (uobicajeno {baseline:.1f}), {n}. noc zaredom"
            twin.frozen_learning = True
            self.emit(meter_id, masses, strength=min(1.0, 0.45 + 0.12 * n), ts=ts,
                      features={"nocni_min_lph": night_min, "osnova_lph": baseline,
                                "visak_lph": excess, "noci_zaredom": n, "dan": str(day)}, note=note)
        else:
            if self.streak.get(meter_id, 0) > 0:
                twin.frozen_learning = False
            self.streak[meter_id] = 0
