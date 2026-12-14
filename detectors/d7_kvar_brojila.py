"""
AquaVigil / detectors / d7_kvar_brojila.py

D7 — Ispravnost samog brojila.

Brojilo je merni instrument i moze da gresi na dva nacina:

  * zaglavljen mehanizam — stanje se ne menja iako se voda trosi.
    D7 to prijavljuje kao neizvesnost izmedju kvara, odsustva i
    manipulacije; presudjuje D3 kroz zonski bilans.

  * drift kalibracije — brojilo radi, ali sistematski gresi. Nema
    alarma, nema sumnje, potrosnja izgleda uredno. Otkriva se jedino
    kroz POSTEPENO klizanje odnosa registrovane i ocekivane potrosnje
    kroz vise dana. Nagli pad nije drift (to je magnet ili obilazni
    vod, za koje je zaduzen D2) — zato D7 proverava da je promena
    glatka, bez skoka.

Drift je posebno vazan kada je pozitivan: brojilo tada meri vise
nego sto protice i korisnik placa vodu koju nije potrosio.
"""

from __future__ import annotations

import math
import statistics
from datetime import date, datetime

from core.enums import CauseType, DetectorId
from core.models import Reading

from .base import Detector, saturate, subset


class MeterHealthDetector(Detector):
    id = DetectorId.D7_METER_HEALTH

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.stuck_hours = float(self.cfg.get("stuck_hours", 36))
        self.drift_window = int(self.cfg.get("drift_window_days", 5))
        self.drift_threshold = float(self.cfg.get("drift_threshold_pct", 8.0)) / 100.0
        self.min_daily_l = float(self.cfg.get("drift_min_daily_l", 1500.0))
        self.drift_streak: dict[str, int] = {}

    def on_readings(self, readings: list[Reading], arrival: datetime) -> None:
        meter_id = readings[0].meter_id
        if not self.is_consumer(meter_id):
            return
        twin = self.ctx.twins.meter(meter_id)
        last = readings[-1]
        silent_h = twin.hours_since_volume_change(last.ts)
        if silent_h >= self.stuck_hours and twin.expected_daily(last.ts.date()) > 40.0:
            mass = 0.4 + saturate(silent_h - self.stuck_hours, 72.0, 0.3)
            # D7 vidi samo da se stanje ne menja. Da li voda ipak protice zna
            # jedino zonski bilans, pa D7 ne sme da favorizuje nijedan od tri
            # uzroka — to bi bila pretpostavka, a ne merenje.
            masses = {subset(CauseType.STUCK_METER, CauseType.VACATION, CauseType.METER_TAMPERING): mass}
            note = f"Stanje brojila zamrznuto {silent_h:.0f} h"
            self.emit(meter_id, masses, strength=min(1.0, 0.5 + silent_h / 200.0), ts=arrival,
                      features={"bez_promene_h": silent_h, "stanje_m3": last.volume_m3},
                      note=note)

    def on_day_closed(self, meter_id: str, day: date, record) -> None:
        if not self.is_consumer(meter_id):
            return
        twin = self.ctx.twins.meter(meter_id)
        if not twin.reference_complete:
            return                                 # referentni odnos jos nije utvrdjen
        # Drift se prati samo na velikim brojilima. Kod domacinstva dnevni sum
        # (40-50%) prevazilazi svaki realan drift, pa test nema statisticku snagu;
        # kod zgrada, privrede i industrije (sum 10-20%) ima — i tamo drift najvise kosta.
        if twin.expected_daily() < self.min_daily_l:
            return
        # Svi dani se preracunavaju ISTIM, zamrznutim profilom (rec.ratio je racunat
        # profilom kakav je bio tog dana, dok je jos ucio, pa nije uporediv).
        # Referenca su dani ucenja; posle njih se meri odstupanje.
        cutoff = twin.FAST_LEARN_DAYS
        all_days = twin.recent_days(40)

        def frozen_ratio(rec):
            expected = twin.expected_daily(rec.day)
            return rec.registered_l / expected if expected > 1e-6 else None

        all_recs = [(r, frozen_ratio(r)) for r in all_days]
        all_recs = [(r, q) for r, q in all_recs if q is not None]
        learn = [q for _, q in all_recs[:cutoff] if 0.4 < q < 2.5]
        post = [(r, q) for r, q in all_recs[cutoff:] if 0.03 < q < 2.5][-14:]
        if len(learn) < 5 or len(post) < self.drift_window + 2:
            return

        reference = sum(learn) / len(learn)
        recs = [r for r, _ in post]
        ratios = [q / reference for _, q in post]        # 1.0 = kao u periodu ucenja
        recent = ratios[-self.drift_window:]
        mean_recent = sum(recent) / len(recent)
        deviation = mean_recent - 1.0

        # Dnevni odnos ima sum od 15-20%; test je kumulativan nad celim prozorom
        # (kao CUSUM): zbir odstupanja u odnosu na sum * sqrt(n).
        # sum se ne uzima samo iz naucenog (5 dana je malo), nego i iz tipa potrosaca
        std = twin.daily_ratio.std if math.isfinite(twin.daily_ratio.std) else 0.25
        std = max(std, twin.variability + 0.06)
        cumulative = sum(r - 1.0 for r in ratios)
        z_cum = cumulative / (std * math.sqrt(len(ratios)))
        if abs(deviation) < self.drift_threshold or abs(z_cum) < 2.0 or cumulative * deviation <= 0:
            self.drift_streak[meter_id] = 0
            return
        noise_limit = 2.0 * std / math.sqrt(len(ratios))

        # test se ponavlja svaki dan na 30+ brojila: da slucajnost ne bi prosla,
        # uslov mora da vazi tri dana zaredom
        self.drift_streak[meter_id] = self.drift_streak.get(meter_id, 0) + 1
        if self.drift_streak[meter_id] < 3:
            return

        # nagla promena nivoa (magnet, obilazni vod) nije drift: odnos padne na deo
        # uobicajenog i tu ostane. Drift nikad ne ide toliko daleko tako brzo.
        late = sorted(ratios[-4:])[len(ratios[-4:]) // 2]
        abrupt = late < 0.62
        if abrupt:
            return

        # trend: da li se odnos monotono udaljava od 1
        n = len(ratios)
        xs = range(n)
        x_mean = (n - 1) / 2.0
        slope = sum((x - x_mean) * (r - 1.0) for x, r in zip(xs, ratios)) / max(1e-9, sum((x - x_mean) ** 2 for x in xs))
        trending = slope * deviation > 0

        mass = 0.25 + saturate(abs(deviation) - self.drift_threshold, 0.08, 0.3) + (0.1 if trending else 0.0)
        mass *= min(1.0, abs(z_cum) / 3.5)
        masses = {CauseType.CALIBRATION_DRIFT: mass}
        if deviation < 0:
            # brojilo meri manje: drift ili obilazni vod — ali obilazni je nagao, sto smo iskljucili
            masses = {CauseType.CALIBRATION_DRIFT: mass * 0.85,
                      subset(CauseType.CALIBRATION_DRIFT, CauseType.ILLEGAL_CONNECTION): mass * 0.15}
        ts = datetime.combine(day, datetime.min.time()).replace(hour=23, minute=59)
        self.emit(meter_id, masses, strength=min(1.0, 0.4 + abs(deviation) * 3), ts=ts,
                  features={"odnos_prosek": mean_recent, "referentni_odnos": reference, "odstupanje_%": deviation * 100,
                            "nagib_po_danu": slope, "z_kumulativno": z_cum, "prag_suma": noise_limit, "dana": len(recs)},
                  note=f"Brojilo sistematski meri {deviation*100:+.1f}% u odnosu na ocekivano, bez naglih promena")
