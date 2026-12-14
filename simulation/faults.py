"""
AquaVigil / simulation / faults.py

Prevodjenje ubacenih kvarova u fizicke efekte.

Scenario kaze "magnet na brojilu VM-Z1-08 od 6. do 12. juna". Ovaj modul
za svaki korak simulacije izracuna sta to znaci za fiziku: koliko vode
stvarno protice, koliko brojilo registruje, koje senzore okida, kako se
menja pritisak u zoni ili potrosnja baterije.

Kljucno razdvajanje koje ceo projekat pocinje odavde:
  * stvarna potrosnja  — voda koja fizicki protice kroz prikljucak
  * registrovana       — ono sto brojilo pokaze
  * merena u zoni      — ono sto vidi ulazno brojilo zone

Svaki tip kvara razlicito razmice ove tri velicine, i upravo na tim
razlikama detektori kasnije grade dokaze.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from core.enums import FaultType
from core.models import InjectedFault


@dataclass
class MeterEffects:
    """Efekti aktivnih kvarova na jedno merno mesto u jednom koraku."""

    demand_multiplier: float = 1.0      # 0 = odsustvo, 2.4 = povecana potrosnja
    extra_flow_lph: float = 0.0         # curenje ili pucanje posle brojila (registruje se)
    bypass_fraction: float = 0.0        # deo potrosnje koji zaobilazi brojilo
    registered_fraction: float = 1.0    # deo protoka koji brojilo registruje (magnet)
    frozen: bool = False                # zaglavljen mehanizam
    drift_fraction: float = 0.0         # sistematska greska merenja, npr. -0.12
    reverse_lph: float = 0.0            # obrnut protok
    magnet_flag: bool = False           # senzor magneta reagovao
    turbidity_add_ntu: float = 0.0
    temperature_add_c: float = 0.0
    battery_drain_multiplier: float = 1.0
    battery_force_pct: float | None = None   # jednokratno postavljanje stanja baterije
    packet_loss: float | None = None         # None = prema uslovima signala
    active_faults: list[str] = field(default_factory=list)

    @property
    def any(self) -> bool:
        return bool(self.active_faults)


@dataclass
class ZoneEffects:
    """Efekti na nivou zone: curenja u mrezi i poremecaji pritiska."""

    leaks_lph: dict[str, float] = field(default_factory=dict)   # cvor -> l/h
    pressure_offset_bar: float = 0.0
    active_faults: list[str] = field(default_factory=list)


class FaultEngine:
    """
    Primer:
        engine = FaultEngine(scenario.faults)
        m = engine.meter_effects("VM-Z1-08", ts)
        z = engine.zone_effects("Z1", ts)
    """

    def __init__(self, faults: list[InjectedFault]) -> None:
        self.faults = sorted(faults, key=lambda f: f.start_ts)
        self._applied_battery: set[str] = set()

    def active(self, ts: datetime) -> list[InjectedFault]:
        return [f for f in self.faults if f.is_active(ts)]

    def active_for(self, target_id: str, ts: datetime) -> list[InjectedFault]:
        return [f for f in self.faults if f.target_id == target_id and f.is_active(ts)]

    # -- merno mesto --------------------------------------------------------

    def meter_effects(self, meter_id: str, ts: datetime) -> MeterEffects:
        effects = MeterEffects()

        for fault in self.active_for(meter_id, ts):
            days = (ts - fault.start_ts).total_seconds() / 86400.0
            params = fault.params
            kind = fault.fault
            effects.active_faults.append(kind.value)

            if kind == FaultType.HOUSEHOLD_LEAK:
                flow = fault.magnitude
                if params.get("profile") == "growing":
                    flow += float(params.get("growth_lph_per_day", 0.0)) * days
                effects.extra_flow_lph += flow

            elif kind == FaultType.PIPE_BURST:
                effects.extra_flow_lph += fault.magnitude

            elif kind == FaultType.MAGNET_TAMPER:
                effects.registered_fraction = min(
                    effects.registered_fraction, float(params.get("registered_fraction", fault.magnitude))
                )
                effects.magnet_flag = effects.magnet_flag or bool(params.get("magnet_sensor_triggered", False))

            elif kind == FaultType.METER_BYPASS:
                effects.bypass_fraction = max(effects.bypass_fraction, float(params.get("bypass_fraction", 0.5)))

            elif kind == FaultType.REVERSE_FLOW:
                effects.reverse_lph += fault.magnitude

            elif kind == FaultType.STUCK_METER:
                effects.frozen = True

            elif kind == FaultType.CALIBRATION_DRIFT:
                per_week = float(params.get("drift_pct_per_week", 0.0)) / 100.0
                limit = float(params.get("max_drift_pct", fault.magnitude * 100.0)) / 100.0
                drift = per_week * (days / 7.0)
                # Drift raste do granice, a onda se ustali.
                drift = max(drift, limit) if limit < 0 else min(drift, limit)
                effects.drift_fraction += drift

            elif kind == FaultType.BATTERY_DEPLETION:
                effects.battery_drain_multiplier *= float(params.get("drain_multiplier", fault.magnitude))
                if fault.fault_id not in self._applied_battery and "start_battery_pct" in params:
                    effects.battery_force_pct = float(params["start_battery_pct"])
                    self._applied_battery.add(fault.fault_id)

            elif kind == FaultType.COMM_BLACKOUT:
                effects.packet_loss = float(params.get("packet_loss", 1.0))

            elif kind == FaultType.BACKFLOW_EVENT:
                effects.reverse_lph += fault.magnitude
                effects.turbidity_add_ntu += float(params.get("turbidity_ntu", 3.0))
                effects.temperature_add_c += float(params.get("temp_jump_c", 2.0))

            elif kind == FaultType.VACATION:
                effects.demand_multiplier = 0.0

            elif kind == FaultType.HIGH_CONSUMPTION:
                effects.demand_multiplier *= float(params.get("multiplier", fault.magnitude))

        return effects

    # -- zona ---------------------------------------------------------------

    def zone_effects(self, zone_id: str, ts: datetime) -> ZoneEffects:
        effects = ZoneEffects()

        for fault in self.active_for(zone_id, ts):
            kind = fault.fault
            params = fault.params
            effects.active_faults.append(kind.value)

            if kind == FaultType.NETWORK_LEAK:
                node = params.get("node", f"RAZVOD_{zone_id}")
                effects.leaks_lph[node] = effects.leaks_lph.get(node, 0.0) + fault.magnitude

            elif kind == FaultType.PRESSURE_DROP:
                effects.pressure_offset_bar -= fault.magnitude

            elif kind == FaultType.PRESSURE_SURGE:
                # Udar traje kratko: pun intenzitet na pocetku, pa opada.
                elapsed_min = (ts - fault.start_ts).total_seconds() / 60.0
                effects.pressure_offset_bar += fault.magnitude * max(0.2, 1.0 - elapsed_min / 60.0)

        return effects

    # -- pregled ------------------------------------------------------------

    def timeline(self) -> list[dict]:
        return [
            {
                "kvar": f.fault.label,
                "meta": f.target_id,
                "pocetak": f.start_ts,
                "kraj": f.end_ts,
                "mamac": f.fault.is_benign,
                "opis": f.description,
            }
            for f in self.faults
        ]

    def __len__(self) -> int:
        return len(self.faults)
