"""
AquaVigil / simulation / device.py

Virtuelni merni uredjaj: brojilo, senzori, baterija, ventil i firmver.

Uredjaj u svakom koraku dobija stvarno fizicko stanje na prikljucku
(koliko vode je proteklo, koliki je pritisak, kakva je voda) i pretvara
ga u ono sto bi stvarno brojilo pokazalo. Razlika izmedju to dvoje je
model mernog uredjaja:

  * prag pokretanja   — ispod 3 l/h mehanicko brojilo ne registruje nista
  * klasa tacnosti    — greska merenja zavisi od protoka
  * rezolucija        — brojilo prikazuje cele litre
  * kvarovi           — magnet, zaglavljen mehanizam, drift

Firmver odlucuje kada da salje. Uzorci se skupljaju, a paket ide kada
istekne interval javljanja ili kada senzor prijavi dogadjaj (magnet,
obrnut tok) — takozvano "alarmno javljanje", koje ne ceka raspored.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from config.loader import MeterSpec
from core.clock import Tick
from core.enums import CommandType, DeviceMode, ValveState
from core.models import Command, DeviceState
from network.payload import Packet, Sample

from .battery import Battery, BatteryUsage
from .faults import MeterEffects
from .valve import Valve


@dataclass
class Environment:
    """Fizicko stanje na prikljucku u jednom koraku — ulaz za uredjaj."""

    through_meter_l: float          # voda koja stvarno prolazi kroz brojilo
    pressure_bar: float
    temperature_c: float
    turbidity_ntu: float
    effects: MeterEffects


class VirtualMeter:

    def __init__(self, spec: MeterSpec, settings: Any, rng: np.random.Generator,
                 initial_volume_l: float = 0.0) -> None:
        self.spec = spec
        self.meter_id = spec.meter_id
        self.rng = rng
        self.settings = settings

        dev = settings.section("device")
        self.acc_normal = float(dev.get("accuracy_normal_pct", 2.0)) / 100.0
        self.acc_low = float(dev.get("accuracy_low_pct", 5.0)) / 100.0
        self.low_flow = float(dev.get("low_flow_threshold_lph", 30.0))
        self.start_flow = float(dev.get("start_flow_lph", 3.0))
        self.resolution = float(dev.get("resolution_liters", 1.0))
        sensors = dev.get("sensors", {})
        self.p_noise = float(sensors.get("pressure_noise_bar", 0.03))
        self.t_noise = float(sensors.get("temperature_noise_c", 0.25))
        self.turb_noise = float(sensors.get("turbidity_noise_ntu", 0.04))

        # Svako brojilo ima sopstvenu, stalnu gresku unutar klase tacnosti.
        self.bias = float(rng.normal(0.0, self.acc_normal / 2.5))

        link = spec.meter.link.value
        self.battery = Battery(settings.section("battery"), link=link,
                               initial_pct=float(rng.uniform(88.0, 100.0)))
        self.valve = Valve(rng, present=spec.meter.has_valve)

        self.mode = DeviceMode.NORMAL
        self.sample_min, self.report_min = settings.mode_intervals("normal")
        self.modes = settings.section("device_modes")

        self.volume_true_l = initial_volume_l
        self.volume_reg_l = initial_volume_l
        self._remainder_l = 0.0
        self.seq = 0
        self.last_report: datetime | None = None
        self.last_flow_lph = 0.0
        self._buffer: list[Sample] = []
        self._interval_l = 0.0
        self._pending_valve_cycles = 0
        self.rssi_dbm = -90.0
        self.alive = True

    # -- merenje --------------------------------------------------------------

    def _register(self, liters: float, hours: float, effects: MeterEffects) -> float:
        """Koliko litara brojilo stvarno upise za dati stvarni protok."""
        if effects.frozen or liters <= 0:
            return 0.0

        flow_lph = liters / hours if hours > 0 else 0.0
        if flow_lph < self.start_flow:
            return 0.0                                    # ispod praga pokretanja

        error = self.acc_low if flow_lph < self.low_flow else self.acc_normal
        noise = float(self.rng.normal(0.0, error / 2.0))
        registered = liters * (1.0 + self.bias + noise + effects.drift_fraction)
        registered *= effects.registered_fraction

        # Rezolucija: brojilo prikazuje cele litre, ostatak se prenosi.
        registered += self._remainder_l
        whole = np.floor(registered / self.resolution) * self.resolution
        self._remainder_l = registered - whole
        return max(0.0, float(whole))

    def step(self, tick: Tick, env: Environment) -> Packet | None:
        """Jedan korak: meri, trosi bateriju, odlucuje da li salje."""
        if not self.alive:
            return None

        hours = tick.step_hours
        eff = env.effects

        if eff.battery_force_pct is not None:
            self.battery.set_pct(eff.battery_force_pct)
        self.battery.drain_multiplier = eff.battery_drain_multiplier

        # -- protok kroz brojilo
        through = env.through_meter_l * self.valve.flow_factor
        reverse_l = eff.reverse_lph * hours
        self.volume_true_l += through - reverse_l

        registered = self._register(through, hours, eff)
        if reverse_l > 0 and not eff.frozen:
            registered -= reverse_l * (1.0 + self.bias)       # brojilo ide unazad
        self.volume_reg_l = max(0.0, self.volume_reg_l + registered)
        self._interval_l += registered
        self.last_flow_lph = registered / hours if hours > 0 else 0.0

        # -- senzori
        pressure = max(0.0, env.pressure_bar + float(self.rng.normal(0.0, self.p_noise)))
        temperature = env.temperature_c + eff.temperature_add_c + float(self.rng.normal(0.0, self.t_noise))
        turbidity = max(0.0, 0.15 + eff.turbidity_add_ntu + float(self.rng.normal(0.0, self.turb_noise)))

        event = eff.magnet_flag or reverse_l > 0.5
        sample = Sample(
            ts=tick.ts,
            volume_l=self.volume_reg_l,
            flow_lph=self.last_flow_lph,
            interval_l=max(0.0, self._interval_l),
            pressure_bar=pressure,
            temperature_c=temperature,
            turbidity_ntu=turbidity,
            reverse=reverse_l > 0.5,
            magnet=eff.magnet_flag,
            has_quality=self.spec.meter.has_quality_sensors,
            battery_pct=self.battery.pct,
            rssi_dbm=self.rssi_dbm,
            mode=self.mode,
            valve=self.valve.state,
            alarm_push=event,
        )
        self._buffer.append(sample)
        self._interval_l = 0.0

        # -- baterija: merenja u ovom koraku zavise od rezima
        samples_now = max(1, int(round(tick.step_seconds / 60.0 / self.sample_min)))
        usage = BatteryUsage(sleep_hours=hours, samples=samples_now,
                             valve_cycles=self._pending_valve_cycles)
        self._pending_valve_cycles = 0
        self.battery.consume(usage)
        if self.battery.depleted:
            self.alive = False
            return None

        # -- javljanje
        due = (self.last_report is None
               or (tick.ts - self.last_report) >= timedelta(minutes=self.report_min))
        if due or event:
            return self._make_packet(tick.ts, alarm=event)
        return None

    def _make_packet(self, ts: datetime, alarm: bool = False) -> Packet:
        self.seq += 1
        packet = Packet(meter_id=self.meter_id, seq=self.seq, samples=list(self._buffer),
                        sent_at=ts, is_alarm=alarm)
        self._buffer.clear()
        self.last_report = ts
        return packet

    def account_transmission(self, attempts: int, delivered: bool, payload_bytes: int) -> None:
        """Naknadni obracun baterije za slanje, kada je kanal javio ishod."""
        usage = BatteryUsage(packets=1 if delivered else 0,
                             failed_packets=attempts - (1 if delivered else 0),
                             payload_bytes=payload_bytes)
        self.battery.consume(usage)

    def restore_buffer(self, packet: Packet) -> None:
        """Neisporucen paket: uzorci se vracaju u bafer i idu sa sledecim javljanjem."""
        self._buffer = packet.samples + self._buffer
        self._buffer = self._buffer[-96:]          # memorija uredjaja: najvise 24 h uzoraka

    # -- komande --------------------------------------------------------------

    def apply_command(self, command: Command) -> tuple[bool, str]:
        kind = command.command
        params = command.params or {}

        if kind == CommandType.SET_DEVICE_MODE:
            return self.set_mode(DeviceMode.parse(params.get("mode", "normal")))

        if kind in (CommandType.CLOSE_VALVE, CommandType.OPEN_VALVE, CommandType.THROTTLE_VALVE):
            target = {CommandType.CLOSE_VALVE: ValveState.CLOSED,
                      CommandType.OPEN_VALVE: ValveState.OPEN,
                      CommandType.THROTTLE_VALVE: ValveState.THROTTLED}[kind]
            ok, msg = self.valve.command(target)
            self._pending_valve_cycles += 1
            return ok, msg

        if kind == CommandType.REQUEST_DIAGNOSTIC:
            return True, "dijagnostika ce stici sa sledecim paketom"

        if kind == CommandType.ROTATE_KEY:
            return True, "kljuc zamenjen"

        return False, f"nepodrzana komanda {kind.value}"

    def set_mode(self, mode: DeviceMode) -> tuple[bool, str]:
        if mode == self.mode:
            return True, "vec u tom rezimu"
        entry = self.modes.get(mode.value, {})
        self.mode = mode
        self.sample_min = int(entry.get("sample_min", 15))
        self.report_min = int(entry.get("report_min", 360))
        return True, f"rezim {mode.value}: merenje {self.sample_min} min, javljanje {self.report_min} min"

    # -- stanje ---------------------------------------------------------------

    def state(self, run_id: str, ts: datetime, sent: int, lost: int, risk: float = 0.0) -> DeviceState:
        return DeviceState(
            run_id=run_id, meter_id=self.meter_id, ts=ts, mode=self.mode,
            sample_interval_min=self.sample_min, report_interval_min=self.report_min,
            battery_pct=round(self.battery.pct, 3), battery_mah_used=round(self.battery.used_mah, 3),
            packets_sent=sent, packets_lost=lost, valve_state=self.valve.state,
            risk_score=risk, last_seen=self.last_report,
        )

    def __repr__(self) -> str:
        return (f"VirtualMeter({self.meter_id}, {self.mode.value}, "
                f"{self.volume_reg_l:.0f} l, {self.battery})")
