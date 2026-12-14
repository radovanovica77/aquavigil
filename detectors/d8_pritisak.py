"""
AquaVigil / detectors / d8_pritisak.py

D8 — Pritisak u mrezi i njegova optimizacija.

Nadzor:
  * pritisak kod potrosaca ispod zakonskog minimuma ili iznad dozvoljenog
  * hidraulicki udar — nagla promena izmedju dva uzastopna koraka
  * pritisak nizi nego sto blizanac ocekuje pri izmerenom protoku:
    nesto u mrezi trosi napor koji protok ne objasnjava

Optimizacija (modul 8):
  Curenje zavisi od pritiska: Q ~ p^N1, sa N1 oko 1.15 za mesovite
  mreze. Svaki bar koji se sme spustiti, a da najnizi pritisak u zoni
  ostane iznad minimuma, smanjuje gubitke. D8 svake noci racuna koliko
  prostora za spustanje ima i koliko bi to donelo; kontrolni sloj
  odlucuje da li da izda komandu.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from core.enums import CauseType, DetectorId

from .base import Detector, saturate, subset


class PressureDetector(Detector):
    id = DetectorId.D8_PRESSURE

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.min_service = float(self.cfg.get("min_service_bar", 2.0))
        self.max_service = float(self.cfg.get("max_service_bar", 6.0))
        self.surge = float(self.cfg.get("surge_bar", 1.5))
        self.n1 = float(self.cfg.get("n1_exponent", 1.15))
        self.opt_step = float(self.cfg.get("optimization_step_bar", 0.2))
        self.prev_avg: dict[str, float] = {}
        self.day_min: dict[str, float] = {}
        self.day_avg: dict[str, list[float]] = {}
        self.recommendations: dict[str, dict] = {}
        self._last_reco: dict[str, datetime] = {}
        self._own_change: dict[str, datetime] = {}       # kada je sistem sam promenio pritisak zone

    def on_command(self, command, executed: bool, ts: datetime) -> None:
        """Sopstvena regulacija pritiska nije hidraulicki udar."""
        from core.enums import CommandType
        if executed and command.command == CommandType.SET_ZONE_PRESSURE:
            self._own_change[command.target_id] = ts

    def on_tick(self, summary, ts: datetime) -> None:
        for zone_id, snap in summary.zone_snapshots.items():
            avg, low, high = snap.avg_pressure_bar, snap.min_pressure_bar, snap.max_pressure_bar
            if avg <= 0:
                continue

            # -- udar (osim ako je promenu izazvao sam sistem u poslednjih sat vremena)
            own = self._own_change.get(zone_id)
            recent_own = own is not None and (ts - own) <= timedelta(hours=1)
            prev = self.prev_avg.get(zone_id)
            if prev is not None and abs(avg - prev) >= self.surge and not recent_own:
                self.emit(zone_id, {CauseType.PRESSURE_ANOMALY: 0.7}, subject_kind="zone", strength=0.8, ts=ts,
                          features={"pre_bar": prev, "sada_bar": avg, "skok_bar": avg - prev},
                          note=f"Nagla promena pritiska za {avg - prev:+.2f} bar u jednom koraku (udar)")
            self.prev_avg[zone_id] = avg

            # -- granice usluge
            if ts.minute == 0:
                if low < self.min_service:
                    mass = 0.45 + saturate(self.min_service - low, 0.8, 0.4)
                    self.emit(zone_id, {CauseType.PRESSURE_ANOMALY: mass}, subject_kind="zone",
                              strength=min(1.0, 0.5 + (self.min_service - low)), ts=ts,
                              features={"min_bar": low, "granica_bar": self.min_service},
                              note=f"Pritisak kod potrosaca {low:.2f} bar, ispod minimuma {self.min_service} bar")
                elif high > self.max_service:
                    self.emit(zone_id, {CauseType.PRESSURE_ANOMALY: 0.4}, subject_kind="zone", strength=0.5, ts=ts,
                              features={"max_bar": high, "granica_bar": self.max_service},
                              note=f"Pritisak {high:.2f} bar iznad dozvoljenog")

                # -- odstupanje od blizanca pri datom protoku
                ztwin = self.ctx.twins.zone(zone_id)
                if ztwin.pressure_coef is not None:
                    flow_lph = snap.inlet_m3 * 1000.0 / self.ctx.step_hours
                    expected = ztwin.expected_pressure(flow_lph)
                    residual = avg - expected
                    if residual < -0.5:
                        self.emit(zone_id, {subset(CauseType.PRESSURE_ANOMALY, CauseType.NETWORK_LEAK): 0.35},
                                  subject_kind="zone", strength=0.45, ts=ts,
                                  features={"ocekivano_bar": expected, "izmereno_bar": avg, "odstupanje_bar": residual,
                                            "protok_lph": flow_lph},
                                  note=f"Pritisak {abs(residual):.2f} bar nizi nego sto protok objasnjava")

            # -- dnevni ekstremi za optimizaciju
            self.day_min[zone_id] = min(self.day_min.get(zone_id, 99.0), low)
            self.day_avg.setdefault(zone_id, []).append(avg)
            if ts.hour == 0 and ts.minute == 0 and ts >= self.ctx.warmup_end:
                self._recommend(zone_id, ts)

    def _recommend(self, zone_id: str, ts: datetime) -> None:
        low = self.day_min.get(zone_id, 99.0)
        avgs = self.day_avg.get(zone_id, [])
        if not avgs or low >= 99.0:
            return
        avg = sum(avgs) / len(avgs)
        zone = self.ctx.registry.zone(zone_id)
        margin = low - self.min_service - 0.2                 # sigurnosna rezerva 0.2 bar
        reduction = max(0.0, min(margin, 0.6))                # najvise 0.6 bar po danu: PRV se spusta postepeno
        reduction = round(reduction / self.opt_step) * self.opt_step
        target = avg - reduction                          # od STVARNOG proseka, ne od nominalnog
        leak_saving = 1.0 - ((avg - reduction) / avg) ** self.n1 if avg > reduction > 0 else 0.0
        self.recommendations[zone_id] = {
            "ts": ts, "min_bar_24h": round(low, 2), "prosek_bar": round(avg, 2),
            "moguce_spustanje_bar": round(reduction, 2), "ciljni_bar": round(target, 2), "ukupno_spusteno_bar": round(reduction, 2),
            "ocekivano_smanjenje_curenja_%": round(leak_saving * 100, 1),
        }
        self.day_min[zone_id] = 99.0
        self.day_avg[zone_id] = []
