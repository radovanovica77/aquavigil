"""
AquaVigil / detectors / d5_energija.py

D5 — Energija baterije i dostupnost uredjaja.

Dva pitanja:

  * Koliko je jos ostalo? Nagib praznjenja iz blizanca daje procenu
    dana do kraja; upozorenje stize dovoljno rano da ekipa zameni
    bateriju pri redovnom obilasku, a ne vanredno.

  * Zasto uredjaj cuti? Kada javljanje izostane duze od ocekivanog,
    D5 razlikuje dva uzroka po poslednjem poznatom stanju: ako je
    baterija bila pri kraju, kriva je baterija; ako je signal bio
    slab, kriva je veza. Razlika odredjuje koga slati na teren.

D5 uz to daje kontrolnom sloju ulaz za energetski svesno upravljanje:
koliko bi koji rezim javljanja kostao u danima veka baterije.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from core.enums import CauseType, DetectorId, DeviceMode
from core.models import Reading

from .base import Detector, saturate, subset


class EnergyDetector(Detector):
    id = DetectorId.D5_ENERGY

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.warn_pct = float(self.cfg.get("warn_battery_pct", 25.0))
        self.crit_pct = float(self.cfg.get("critical_battery_pct", 10.0))
        self.silence_h = float(self.cfg.get("silence_hours", 12))
        self.min_days = float(self.cfg.get("min_days_left", 30))
        self.weak_dbm = float(ctx.settings.get("communication.weak_signal_dbm", -108.0))
        self.modes = ctx.settings.section("device_modes")
        self.last_mode: dict[str, DeviceMode] = {}
        self._cmd_mode: dict[str, DeviceMode] = {}
        self.silent: dict[str, datetime] = {}

    def on_readings(self, readings: list[Reading], arrival: datetime) -> None:
        meter_id = readings[0].meter_id
        last = readings[-1]
        # uzorci iz bafera nose rezim u trenutku merenja, pre eventualne komande;
        # rezim iz izvrsene komande je merodavan dok ne stigne uzorak koji ga potvrdjuje
        known = self.last_mode.get(meter_id)
        if known is None or last.device_mode == known or meter_id not in self._cmd_mode:
            self.last_mode[meter_id] = last.device_mode
        self.silent.pop(meter_id, None)
        twin = self.ctx.twins.meter(meter_id)
        days_left = twin.battery_days_left()

        if last.battery_pct <= self.crit_pct:
            mass = 0.6 + saturate(self.crit_pct - last.battery_pct, 5.0, 0.3)
            note = f"Baterija {last.battery_pct:.0f}% — kriticno"
        elif last.battery_pct <= self.warn_pct or (days_left is not None and days_left < self.min_days):
            mass = 0.3 + saturate(self.warn_pct - last.battery_pct, 10.0, 0.25)
            note = f"Baterija {last.battery_pct:.0f}%" + (f", procena {days_left:.0f} dana" if days_left else "")
        else:
            return
        self.emit(meter_id, {CauseType.BATTERY_FAILURE: mass}, strength=min(1.0, mass + 0.1), ts=arrival,
                  features={"baterija_%": last.battery_pct, "dana_preostalo": days_left,
                            "nagib_%_dan": twin.battery_slope_pct_per_day(), "rezim": last.device_mode.value},
                  note=note)

    def on_command(self, command, executed: bool, ts: datetime) -> None:
        """Promena rezima menja dozvoljeno cutanje — bez ovoga bi ECO uredjaj bio 'nestao'."""
        from core.enums import CommandType
        if executed and command.command == CommandType.SET_DEVICE_MODE:
            mode = DeviceMode.parse(command.params.get("mode", "normal"))
            self.last_mode[command.target_id] = mode
            self._cmd_mode[command.target_id] = mode

    def on_tick(self, summary, ts: datetime) -> None:
        if ts.minute != 0:
            return
        for spec in self.ctx.registry.specs:
            meter_id = spec.meter_id
            twin = self.ctx.twins.meter(meter_id)
            if twin.last_arrival is None:
                continue
            mode = self.last_mode.get(meter_id, DeviceMode.NORMAL)
            report_min = int(self.modes.get(mode.value, {}).get("report_min", 360))
            allowed = max(self.silence_h, 2.5 * report_min / 60.0)
            silent_h = (ts - twin.last_arrival).total_seconds() / 3600.0
            if silent_h < allowed:
                continue

            self.silent.setdefault(meter_id, twin.last_arrival)
            last = twin.last_reading
            if last is not None and last.battery_pct <= self.warn_pct:
                masses = {CauseType.BATTERY_FAILURE: 0.55 + saturate(silent_h - allowed, 48.0, 0.3)}
                note = f"Uredjaj cuti {silent_h:.0f} h; poslednja baterija {last.battery_pct:.0f}%"
            elif twin.rssi.mean <= self.weak_dbm + 6.0:
                masses = {CauseType.COMM_FAILURE: 0.55 + saturate(silent_h - allowed, 48.0, 0.3)}
                note = f"Uredjaj cuti {silent_h:.0f} h; signal je bio slab ({twin.rssi.mean:.0f} dBm)"
            else:
                masses = {subset(CauseType.COMM_FAILURE, CauseType.BATTERY_FAILURE): 0.6}
                note = f"Uredjaj cuti {silent_h:.0f} h bez najave (baterija i signal bili u redu)"
            self.emit(meter_id, masses, strength=min(1.0, 0.5 + silent_h / 96.0), ts=ts,
                      features={"cuti_h": silent_h, "dozvoljeno_h": allowed,
                                "poslednja_baterija_%": last.battery_pct if last else None,
                                "rssi_prosek": twin.rssi.mean}, note=note)

    def mode_cost_days(self, meter_id: str) -> dict[str, float]:
        """Procena veka baterije (dana) za svaki rezim — ulaz za kontrolni sloj."""
        battery = self.ctx.settings.section("battery")
        spec = self.ctx.registry.by_id(meter_id)
        link = spec.meter.link.value if spec else "nb_iot"
        packet = float(battery.get("packet_cost_mah", {}).get(link, 0.11))
        sample = float(battery.get("sample_cost_mah", 0.004))
        sleep = float(battery.get("sleep_current_ua", 12.0)) * 24.0 / 1000.0
        twin = self.ctx.twins.meter(meter_id)
        pct = twin.last_reading.battery_pct if twin.last_reading else 100.0
        remaining = float(battery.get("capacity_mah", 8500.0)) * pct / 100.0
        result = {}
        for mode, entry in self.modes.items():
            samples = 1440.0 / float(entry.get("sample_min", 15))
            packets = 1440.0 / float(entry.get("report_min", 360))
            size = 1.0 + max(0.0, (samples / packets) * 25.0 - 24.0) / 200.0
            per_day = sleep + samples * sample + packets * packet * size
            result[mode] = round(remaining / per_day, 0)
        return result
