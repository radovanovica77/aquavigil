"""
AquaVigil / detectors / d4_prognoza_obracun.py

D4 — Prognoza potrosnje i obracun.

Dve uloge:

  * analiticka — dnevna potrosnja se poredi sa ocekivanom iz blizanca.
    Odstupanje navise moze biti curenje, ali i opravdano (gosti, radovi),
    pa D4 masu deli sa hipotezom "uredno stanje". Odstupanje nanize je
    slab dokaz za citav skup uzroka koji smanjuju registraciju.

  * poslovna — projekcija mesecnog racuna za svako merno mesto:
    eksponencijalno izravnanje (Holt) nad dnevnim potrosnjama, uz
    oznaku kada projekcija bitno odstupa od istorije. Rezultat ide u
    tabelu billing i na stranicu Obracun.
"""

from __future__ import annotations

import warnings
from datetime import date, datetime, timedelta

from core.enums import CauseType, DetectorId

from .base import Detector, saturate, subset


class ForecastBillingDetector(Detector):
    id = DetectorId.D4_FORECAST_BILLING

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.history_days = int(self.cfg.get("history_days", 7))
        self.z_limit = float(self.cfg.get("anomaly_z_score", 3.0))
        self.period_days = int(self.cfg.get("billing_period_days", 30))
        billing = ctx.settings.section("billing")
        self.tariffs = billing.get("tariffs", {})
        self.vat = float(billing.get("vat_pct", 10.0)) / 100.0
        self._last_billing: dict[str, date] = {}

    def on_day_closed(self, meter_id: str, day: date, record) -> None:
        if not self.is_consumer(meter_id) or record.ratio is None:
            return
        twin = self.ctx.twins.meter(meter_id)
        std = max(0.08, twin.daily_ratio.std if twin.daily_ratio.std < 1 else 0.25)
        z = (record.ratio - 1.0) / std
        ts = datetime.combine(day, datetime.min.time()).replace(hour=23, minute=59)

        if z > self.z_limit:
            mass = 0.2 + saturate(z - self.z_limit, 3.0, 0.3)
            self.emit(meter_id, {subset(CauseType.HOUSEHOLD_LEAK, CauseType.PIPE_BURST): mass,
                                 CauseType.NORMAL: 0.15},
                      strength=min(1.0, 0.3 + 0.1 * z), ts=ts,
                      features={"dnevno_l": record.registered_l, "ocekivano_l": record.expected_l, "z": z},
                      note=f"Dnevna potrosnja {record.ratio:.2f}x ocekivane (z={z:.1f})")
        elif z < -self.z_limit and record.registered_l > 1.0:
            self.emit(meter_id, {subset(CauseType.VACATION, CauseType.STUCK_METER, CauseType.METER_TAMPERING,
                                        CauseType.ILLEGAL_CONNECTION, CauseType.CALIBRATION_DRIFT): 0.25},
                      strength=0.3, ts=ts,
                      features={"dnevno_l": record.registered_l, "ocekivano_l": record.expected_l, "z": z},
                      note=f"Dnevna potrosnja samo {record.ratio:.2f}x ocekivane")

        # projekcija racuna svakih 7 dana
        last = self._last_billing.get(meter_id)
        if last is None or (day - last).days >= 7:
            self._project_bill(meter_id, day)
            self._last_billing[meter_id] = day

    def _project_bill(self, meter_id: str, day: date) -> None:
        twin = self.ctx.twins.meter(meter_id)
        recs = twin.recent_days(self.history_days + 7)
        if len(recs) < 3:
            return
        daily = [r.registered_l for r in recs]
        forecast_daily = self._smooth(daily)
        consumed = sum(daily) / 1000.0
        forecast_month = forecast_daily * self.period_days / 1000.0

        spec = self.ctx.registry.by_id(meter_id)
        tariff = self.tariffs.get(spec.meter.tariff_id, {"price_per_m3": 0.0, "fixed_monthly": 0.0})
        amount = (forecast_month * float(tariff["price_per_m3"]) + float(tariff["fixed_monthly"])) * (1 + self.vat)
        expected_month = twin.expected_daily() * self.period_days / 1000.0
        anomaly = expected_month > 0 and abs(forecast_month / expected_month - 1.0) > 0.35

        self.ctx.store.billing.save(
            self.ctx.run_id, meter_id, recs[0].day, day, consumed, forecast_month, amount,
            spec.meter.tariff_id, anomaly,
            note=f"{len(recs)} dana istorije; ocekivano {expected_month:.1f} m3/mesec",
        )

    @staticmethod
    def _smooth(values: list[float]) -> float:
        """Holtovo izravnanje sa trendom; za kratke nizove prosek."""
        if len(values) < 6:
            return sum(values) / len(values)
        try:
            from statsmodels.tsa.holtwinters import ExponentialSmoothing
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                model = ExponentialSmoothing(values, trend="add", damped_trend=True).fit()
                return max(0.0, float(model.forecast(1)[0]))
        except Exception:  # noqa: BLE001
            return sum(values[-7:]) / len(values[-7:])
