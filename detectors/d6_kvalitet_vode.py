"""
AquaVigil / detectors / d6_kvalitet_vode.py

D6 — Kvalitet vode i povratni tok.

Povratni tok je najozbiljniji dogadjaj u sistemu: voda iz korisnicke
instalacije ulazi nazad u javnu mrezu. Potpis su tri istovremena
znaka: obrnut smer, skok mutnoce i skok temperature (voda iz zgrade
je toplija od vode u mrezi). Kada se pojave zajedno, D6 daje jak dokaz
za povratni tok — i time razresava dvosmislenost koju D2 ostavlja
(obrnut smer moze biti i okrenuto brojilo).

Mutnoca bez obrnutog smera je odstupanje kvaliteta samo po sebi.
Senzore kvaliteta nemaju sva brojila, pa D6 radi sa onim sto ima:
temperaturni skok je dostupan svuda.
"""

from __future__ import annotations

from datetime import datetime

from core.enums import CauseType, DetectorId
from core.models import Reading

from .base import Detector, saturate, subset


class WaterQualityDetector(Detector):
    id = DetectorId.D6_WATER_QUALITY

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.turb_warn = float(self.cfg.get("turbidity_warn_ntu", 1.0))
        self.turb_crit = float(self.cfg.get("turbidity_critical_ntu", 4.0))
        self.temp_jump = float(self.cfg.get("temp_jump_c", 3.0))
        self.pressure_drop = float(self.cfg.get("pressure_drop_bar", 1.0))

    def on_readings(self, readings: list[Reading], arrival: datetime) -> None:
        meter_id = readings[0].meter_id
        twin = self.ctx.twins.meter(meter_id)

        for r in readings:
            turb = r.turbidity_ntu
            temp_delta = (r.temperature_c - twin.temperature.mean) if r.temperature_c is not None else 0.0
            temp_jump = temp_delta >= self.temp_jump
            pressure_low = (r.pressure_bar is not None
                            and r.pressure_bar < twin.pressure.mean - self.pressure_drop)
            turb_high = turb is not None and turb >= self.turb_warn
            turb_crit = turb is not None and turb >= self.turb_crit

            features = {"mutnoca_ntu": turb, "temp_skok_c": temp_delta, "pritisak_bar": r.pressure_bar,
                        "obrnut": r.reverse_flow, "vreme": r.ts.isoformat()}

            if r.reverse_flow and (turb_high or temp_jump):
                signs = sum([r.reverse_flow, turb_high, temp_jump, pressure_low])
                mass = 0.55 + 0.1 * (signs - 2) + (0.1 if turb_crit else 0.0)
                self.emit(meter_id, {CauseType.BACKFLOW: min(0.9, mass)}, strength=min(1.0, 0.7 + 0.1 * signs),
                          ts=arrival, features=features,
                          note=f"Povratni tok: obrnut smer uz {'mutnocu' if turb_high else ''}"
                               f"{' i ' if turb_high and temp_jump else ''}{'skok temperature' if temp_jump else ''}")
            elif turb_crit and (pressure_low or temp_jump):
                self.emit(meter_id, {subset(CauseType.BACKFLOW, CauseType.WATER_QUALITY): 0.6},
                          strength=0.7, ts=arrival, features=features,
                          note="Kriticna mutnoca uz pad pritiska — moguce usisavanje iz instalacije")
            elif turb_high:
                mass = 0.35 + saturate(turb - self.turb_warn, 2.0, 0.4)
                self.emit(meter_id, {CauseType.WATER_QUALITY: mass}, strength=0.5 + 0.1 * (turb or 0),
                          ts=arrival, features=features, note=f"Mutnoca {turb:.2f} NTU iznad praga")
            elif r.reverse_flow and not turb_high and not temp_jump:
                # Voda iz korisnicke instalacije je toplija i mutnija od mrezne.
                # Obrnut smer BEZ ijednog od ta dva znaka govori protiv povratnog
                # toka — pre je rec o brojilu okrenutom naopako.
                self.emit(meter_id, {CauseType.METER_TAMPERING: 0.45}, strength=0.6, ts=arrival,
                          features=features,
                          note=("Obrnut smer bez porasta temperature i mutnoce: voda je mrezna, "
                                "sto govori protiv povratnog toka iz instalacije"
                                if turb is not None else
                                "Obrnut smer bez porasta temperature vode: govori protiv povratnog toka"))
            elif temp_jump and not r.reverse_flow and temp_delta >= self.temp_jump + 1.5:
                self.emit(meter_id, {subset(CauseType.WATER_QUALITY, CauseType.BACKFLOW): 0.3},
                          strength=0.35, ts=arrival, features=features,
                          note=f"Skok temperature vode za {temp_delta:.1f} C")
