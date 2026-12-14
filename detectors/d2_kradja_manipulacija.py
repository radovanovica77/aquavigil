"""
AquaVigil / detectors / d2_kradja_manipulacija.py

D2 — Kradja vode i manipulacija brojilom.

Cetiri traga, od ociglednog ka suptilnom:

  * senzor magneta   — neposredan i jak dokaz manipulacije
  * obrnut protok    — brojilo ide unazad: ili je okrenuto naopako, ili
    je rec o povratnom toku iz instalacije. D2 ne moze da ih razdvoji,
    pa masu dodeljuje SKUPU {manipulacija, povratni tok}; kvalitet vode
    (D6) i zonski bilans (D3) presudjuju.
  * nulta potrosnja  — stanje brojila se ne menja danima. Moze biti
    odmor, zaglavljeno brojilo ili magnet. D2 to iskreno prijavljuje
    kao trojnu neizvesnost.
  * nagli pad        — potrosnja preko noci padne na deo uobicajene,
    a ne na nulu: slabiji magnet ili obilazni vod. Sporo opadanje nije
    ovaj slucaj — to je drift, koji prati D7.
"""

from __future__ import annotations

from datetime import datetime

from core.enums import CauseType, DetectorId
from core.models import Reading

from .base import Detector, saturate, subset


class TheftTamperDetector(Detector):
    id = DetectorId.D2_THEFT_TAMPER

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.reverse_liters = float(self.cfg.get("reverse_flow_liters", 5.0))
        self.zero_hours = float(self.cfg.get("zero_consumption_hours", 48))
        self.drop_ratio = float(self.cfg.get("profile_drop_ratio", 0.35))
        self._reverse_acc: dict[str, float] = {}

    def on_readings(self, readings: list[Reading], arrival: datetime) -> None:
        meter_id = readings[0].meter_id
        if not self.is_consumer(meter_id):
            return
        twin = self.ctx.twins.meter(meter_id)
        step_h = self.ctx.step_hours

        for r in readings:
            if r.magnet_detected:
                self.emit(meter_id, {CauseType.METER_TAMPERING: 0.85}, strength=0.95, ts=arrival,
                          features={"senzor_magneta": True, "vreme": r.ts.isoformat()},
                          note="Senzor magneta aktiviran")

            if r.reverse_flow:
                acc = self._reverse_acc.get(meter_id, 0.0) + abs(min(0.0, r.flow_lph)) * step_h + 1.0
                self._reverse_acc[meter_id] = acc
                if acc >= self.reverse_liters:
                    self.emit(meter_id, {subset(CauseType.METER_TAMPERING, CauseType.BACKFLOW): 0.65},
                              strength=0.7, ts=arrival,
                              features={"obrnuto_l": acc, "vreme": r.ts.isoformat()},
                              note="Obrnut smer protoka: brojilo okrenuto ili povratni tok")
            else:
                self._reverse_acc[meter_id] = 0.0

        # -- nulta potrosnja: stanje brojila se ne menja
        last = readings[-1]
        silent_h = twin.hours_since_volume_change(last.ts)
        if silent_h >= self.zero_hours and twin.expected_daily(last.ts.date()) > 40.0:
            mass = min(0.7, 0.45 + saturate(silent_h - self.zero_hours, 96.0, 0.25))
            self.emit(meter_id,
                      {subset(CauseType.VACATION, CauseType.STUCK_METER, CauseType.METER_TAMPERING): mass},
                      strength=min(1.0, 0.5 + silent_h / 240.0), ts=arrival,
                      features={"bez_promene_h": silent_h, "ocekivano_dnevno_l": twin.expected_daily()},
                      note=f"Stanje brojila nepromenjeno {silent_h:.0f} h uz ocekivanu potrosnju")

    def on_day_closed(self, meter_id: str, day, record) -> None:
        """Nagli pad potrosnje na deo uobicajene — ali ne na nulu."""
        if not self.is_consumer(meter_id):
            return
        twin = self.ctx.twins.meter(meter_id)
        history = twin.recent_days(8, before=day)
        ratio = record.ratio
        if ratio is None or len(history) < 6:
            return
        # Dva uzastopna niska dana naspram pet dana koji im prethode (sa razmakom od
        # jednog dana, da pocetak kvara ne "zagadi" referencu). Sum jednog dana kod
        # malih potrosaca ume da bude 30-40%, pa jedan dan nije dovoljan. Odnos je
        # vec normalizovan po tipu dana (radni/vikend) kroz blizanca.
        recent = [ratio] + [r.ratio for r in history[-2:] if r.ratio is not None]
        prev = [r.ratio for r in history[-8:-3] if r.ratio is not None]
        if len(recent) < 3 or len(prev) < 3:
            return
        prev_mean = sum(prev) / len(prev)
        low_limit = self.drop_ratio + 0.30
        run = sum(recent) / len(recent)
        # TRI uzastopna niska dana: kod domacinstva dnevni sum ide i do 50%, pa su
        # dva niska dana zaredom sasvim moguca slucajno. Tri vise nisu.
        if (prev_mean > 0.75 and all(0.03 < r < low_limit for r in recent)
                and run < 0.6 * prev_mean):
            drop = 1.0 - run / prev_mean
            mass = 0.35 + saturate(drop - 0.5, 0.3, 0.3)
            ts = datetime.combine(day, datetime.min.time()).replace(hour=23, minute=59)
            self.emit(meter_id, {subset(CauseType.METER_TAMPERING, CauseType.ILLEGAL_CONNECTION): mass},
                      strength=0.55 + 0.3 * drop, ts=ts,
                      features={"odnos_danas": ratio, "prosek_3_dana": run, "odnos_pre": prev_mean,
                                "pad": drop, "dan": str(day)},
                      note=f"Potrosnja tri dana zaredom na {run*100:.0f}% ocekivane, bez postepenog prelaza")
