"""
AquaVigil / simulation / engine.py

Orkestracija simulacije: povezuje sat, potrosnju, kvarove, hidrauliku,
uredjaje, radio kanal i gateway u jedan korak koji se ponavlja.

Redosled u svakom koraku:
  1. kvarovi      — koji efekti vaze u ovom trenutku
  2. potrosnja    — koliko vode svako domacinstvo stvarno trosi
  3. hidraulika   — pritisci u cvorovima i protok na ulazu u zone
  4. uredjaji     — sta brojila registruju i da li salju
  5. kanal        — da li je paket stigao
  6. gateway      — upis ocitavanja, isporuka komandi uredjaju
  7. bilans zona  — ulaz u zonu naspram zbira brojila
  8. objava TICK  — ostali moduli (detektori, fuzija, kontrola) reaguju

Detektori i kontrolni sloj nisu deo motora. Oni se pretplacuju na
magistralu i motor ne zna za njih — moze da radi i sam, sto se koristi
za generisanje podataka i testiranje.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

import numpy as np

from config.loader import AppConfig, Scenario
from core.bus import EventBus
from core.clock import SimulationClock, Tick
from core.enums import CommandType, RunStatus, Topic
from core.models import Command, Run, ZoneSnapshot
from network.gateway import Gateway
from network.ledger import IntegrityService
from network.payload import KeyRing, encode_packet
from network.transport import RadioChannel
from storage.repository import Store

from .demand import DemandGenerator
from .device import Environment, VirtualMeter
from .faults import FaultEngine
from .hydraulics import HydraulicState, build_hydraulics

logger = logging.getLogger("aquavigil.engine")


@dataclass
class StepSummary:
    """Sazetak jednog koraka — sadrzaj TICK dogadjaja na magistrali."""

    tick: Tick
    hydraulics: HydraulicState
    true_liters: dict[str, float]           # stvarna potrosnja po mernom mestu
    registered_liters: dict[str, float]     # sta su brojila upisala
    packets_sent: int = 0
    packets_lost: int = 0
    active_faults: list[str] = field(default_factory=list)
    zone_snapshots: dict[str, ZoneSnapshot] = field(default_factory=dict)


class SimulationEngine:
    """
    Primer:
        cfg = AppConfig.load()
        store = Store()
        engine = SimulationEngine(cfg, cfg.scenario("03_pucanje_cevi"), store)
        engine.run()
    """

    def __init__(self, config: AppConfig, scenario: Scenario, store: Store,
                 bus: EventBus | None = None, label: str = "") -> None:
        self.config = config
        self.settings = config.settings
        self.registry = config.registry
        self.scenario = scenario
        self.store = store
        self.bus = bus or EventBus()

        self.run_record = Run(scenario=scenario.scenario_id, label=label or scenario.name,
                       seed=scenario.seed, sim_start=scenario.start, sim_end=scenario.end,
                       step_minutes=int(scenario.step.total_seconds() // 60),
                       config={"faults": len(scenario.faults), "meters": len(self.registry)})
        self.run_id = self.run_record.run_id
        for fault in scenario.faults:
            fault.run_id = self.run_id

        self.clock = SimulationClock(start=scenario.start, step=scenario.step,
                                     duration=scenario.duration,
                                     pace=float(self.settings.get("simulation.pace", 0.0)))
        self.master_rng = np.random.default_rng(scenario.seed)

        self.faults = FaultEngine(scenario.faults)
        self.demand = DemandGenerator(self.registry, config.households, seed=scenario.seed)
        self.hydraulics = build_hydraulics(config.inp_path, self.registry, self.settings)

        comm = self.settings.section("communication")
        self.keys = KeyRing(comm.get("master_key_hex", "00" * 16))
        self.channel = RadioChannel(comm, seed=scenario.seed, bus=self.bus)
        self.gateway = Gateway(store, self.keys, self.run_id, bus=self.bus,
                               nominal_flows={s.meter_id: s.meter.nominal_flow_lph for s in self.registry.specs},
                               ledger_enabled=bool(comm.get("ledger_enabled", True)))
        self.integrity = IntegrityService(store, self.run_id, bus=self.bus)

        self.devices: dict[str, VirtualMeter] = {}
        for index, spec in enumerate(self.registry.specs):
            rng = np.random.default_rng(scenario.seed * 1000 + index)
            self.devices[spec.meter_id] = VirtualMeter(
                spec, self.settings, rng, initial_volume_l=float(rng.uniform(50_000, 900_000))
            )
            self.devices[spec.meter_id].rssi_dbm = self.channel.rssi_for(spec.meter_id)

        # Spoljni sloj (kontrola) upisuje ovde: rizik po uredjaju i ciljni pritisak po zoni.
        self.risk_scores: dict[str, float] = {}
        self.zone_pressure_offsets: dict[str, float] = {}

        self._sent: dict[str, int] = {m: 0 for m in self.devices}
        self._lost: dict[str, int] = {m: 0 for m in self.devices}
        self._zone_writer = store.zones.writer()
        self._state_writer = store.states.writer()
        self._last_state_write: datetime | None = None
        self.stopped = False
        self.elapsed_s = 0.0

    # -- priprema -----------------------------------------------------------------

    def prepare(self) -> None:
        self.store.network.save_zones(self.registry.zones)
        self.store.network.save_meters(self.registry.meters)
        self.store.runs.create(self.run_record)
        self.store.faults.add_many(self.scenario.faults)
        self.bus.publish(Topic.RUN_STARTED, self.run_record, ts=self.scenario.start, source="engine")
        logger.info("Pokretanje %s: %s", self.run_id, self.scenario.summary())

    # -- jedan korak --------------------------------------------------------------

    def step(self, tick: Tick) -> StepSummary:
        ts = tick.ts
        hours = tick.step_hours

        # 1) kvarovi po zoni
        zone_eff = {z: self.faults.zone_effects(z, ts) for z in self.registry.zone_ids}
        leaks: dict[str, float] = {}
        offsets: dict[str, float] = dict(self.zone_pressure_offsets)
        active: list[str] = []
        for zone_id, eff in zone_eff.items():
            leaks.update(eff.leaks_lph)
            offsets[zone_id] = offsets.get(zone_id, 0.0) + eff.pressure_offset_bar
            active.extend(f"{zone_id}:{f}" for f in eff.active_faults)

        # 2) stvarna potrosnja i efekti po mernom mestu
        base = self.demand.step(tick)
        meter_eff = {m: self.faults.meter_effects(m, ts) for m in self.devices}
        true_liters: dict[str, float] = {}
        through_meter: dict[str, float] = {}
        node_demand_lph: dict[str, float] = {}

        for spec in self.registry.consumer_specs:
            mid = spec.meter_id
            eff = meter_eff[mid]
            device = self.devices[mid]
            liters = base.get(mid, 0.0) * eff.demand_multiplier + eff.extra_flow_lph * hours
            liters *= device.valve.flow_factor              # zatvoren ventil: nista ne protice
            true_liters[mid] = liters
            through_meter[mid] = liters * (1.0 - eff.bypass_fraction)
            node_demand_lph[spec.meter.node] = liters / hours if hours > 0 else 0.0
            active.extend(f"{mid}:{f}" for f in eff.active_faults)

        # 3) hidraulika
        hyd = self.hydraulics.solve(node_demand_lph, leaks, offsets)
        water_temp = self.demand.water_temperature(tick)

        # ulazna brojila zone mere stvaran protok na ulazu
        for spec in self.registry.inlet_specs:
            liters = hyd.inlet_flow_lph.get(spec.meter.zone_id, 0.0) * hours
            true_liters[spec.meter_id] = liters
            through_meter[spec.meter_id] = liters

        # 4-6) uredjaji, kanal, gateway
        summary = StepSummary(tick=tick, hydraulics=hyd, true_liters=true_liters,
                              registered_liters={}, active_faults=sorted(set(active)))
        for spec in self.registry.specs:
            mid = spec.meter_id
            device = self.devices[mid]
            eff = meter_eff[mid]
            before = device.volume_reg_l

            env = Environment(through_meter_l=through_meter.get(mid, 0.0),
                              pressure_bar=hyd.pressure_at(spec.meter.node),
                              temperature_c=water_temp, turbidity_ntu=0.15, effects=eff)
            packet = device.step(tick, env)
            summary.registered_liters[mid] = device.volume_reg_l - before

            if packet is not None:
                raw = encode_packet(packet, self.keys.key_for(mid))
                outcome = self.channel.send(mid, raw, ts, forced_loss=eff.packet_loss)
                device.account_transmission(outcome.attempts, outcome.delivered, len(raw))
                device.rssi_dbm = outcome.rssi_dbm
                if outcome.delivered:
                    self._sent[mid] += 1
                    summary.packets_sent += 1
                    self.gateway.receive(raw, ts)
                    self._deliver_commands(device, ts)
                else:
                    self._lost[mid] += 1
                    summary.packets_lost += 1
                    device.restore_buffer(packet)

        # 7) bilans zona
        for zone in self.registry.zones:
            consumers = [s.meter_id for s in self.registry.by_zone(zone.zone_id) if not s.is_inlet]
            inlet_id = f"VM-{zone.zone_id}-IN"
            billed = sum(summary.registered_liters.get(m, 0.0) for m in consumers)
            zp = hyd.zone_pressure.get(zone.zone_id, {"avg": 0.0, "min": 0.0, "max": 0.0})
            silent = sum(1 for m in consumers
                         if self.devices[m].last_report is None
                         or (ts - self.devices[m].last_report) > timedelta(hours=12))
            snap = ZoneSnapshot(
                run_id=self.run_id, zone_id=zone.zone_id, ts=ts,
                inlet_m3=summary.registered_liters.get(inlet_id, 0.0) / 1000.0,
                billed_m3=billed / 1000.0,
                avg_pressure_bar=zp["avg"], min_pressure_bar=zp["min"], max_pressure_bar=zp["max"],
                active_meters=len(consumers) - silent, silent_meters=silent,
            )
            summary.zone_snapshots[zone.zone_id] = snap
            self._zone_writer.add(snap.to_row())

        # stanje uredjaja na svakih sat vremena
        if self._last_state_write is None or ts - self._last_state_write >= timedelta(hours=1):
            for mid, device in self.devices.items():
                self._state_writer.add(device.state(
                    self.run_id, ts, self._sent[mid], self._lost[mid], self.risk_scores.get(mid, 0.0)
                ).to_row())
            self._last_state_write = ts

        # zonske komande (regulacija pritiska) izvrsavaju se odmah
        self._deliver_zone_commands(ts)

        self.bus.publish(Topic.TICK, summary, ts=ts, source="engine")
        return summary

    # -- komande ------------------------------------------------------------------

    def _deliver_commands(self, device: VirtualMeter, ts: datetime) -> None:
        for command in self.gateway.pending_commands(device.meter_id):
            ok, message = device.apply_command(command)
            self.gateway.confirm_command(command, ok, ts)
            logger.debug("%s <- %s: %s", device.meter_id, command.command.value, message)

    def _deliver_zone_commands(self, ts: datetime) -> None:
        for zone in self.registry.zones:
            for command in self.store.commands.pending_for(self.run_id, zone.zone_id):
                if command.command == CommandType.SET_ZONE_PRESSURE:
                    # PRV: ofset u odnosu na NEREGULISANI prosek zone (ono sto bi hidraulika dala bez PRV-a)
                    target = float(command.params.get("target_bar", zone.nominal_pressure_bar))
                    last = self.hydraulics.last
                    measured = last.zone_pressure.get(zone.zone_id, {}).get("avg", zone.nominal_pressure_bar) if last else zone.nominal_pressure_bar
                    unregulated = measured - self.zone_pressure_offsets.get(zone.zone_id, 0.0)
                    self.zone_pressure_offsets[zone.zone_id] = min(0.0, target - unregulated)
                    self.store.network.set_target_pressure(zone.zone_id, target)
                    self.gateway.confirm_command(command, True, ts)
                else:
                    self.gateway.confirm_command(command, False, ts)

    def issue_command(self, command: Command) -> None:
        """Ulazna tacka za kontrolni sloj: komanda se upisuje i ceka kontakt sa uredjajem."""
        command.run_id = self.run_id
        self.store.commands.add(command)
        self.bus.publish(Topic.COMMAND_ISSUED, command, ts=command.ts, source="engine")

    # -- petlja -------------------------------------------------------------------

    def run(self, progress: Callable[[float, Tick], None] | None = None,
            max_steps: int | None = None) -> Run:
        self.prepare()
        started = time.time()
        status = RunStatus.COMPLETED
        try:
            for tick in self.clock.ticks(max_steps=max_steps):
                self.step(tick)
                if progress is not None and tick.index % 24 == 0:
                    progress(self.clock.progress, tick)
                if self.stopped:
                    status = RunStatus.ABORTED
                    break
        except Exception:
            status = RunStatus.FAILED
            self.finish(status)
            raise
        self.elapsed_s = time.time() - started
        return self.finish(status)

    def finish(self, status: RunStatus = RunStatus.COMPLETED) -> Run:
        self.gateway.flush()
        self._zone_writer.flush()
        self._state_writer.flush()
        summary = self.summary()
        self.store.runs.finish(self.run_id, status, summary)
        self.run_record.status = status
        self.run_record.summary = summary
        self.bus.publish(Topic.RUN_FINISHED, self.run_record, ts=self.clock.now, source="engine")
        return self.run_record

    def stop(self) -> None:
        self.stopped = True
        self.clock.stop()

    def summary(self) -> dict[str, Any]:
        batteries = [d.battery.pct for d in self.devices.values()]
        return {
            "koraka": self.clock.index,
            "trajanje_s": round(self.elapsed_s, 1),
            "solver": getattr(self.hydraulics.last, "solver", "?") if self.hydraulics.last else "?",
            "kanal": self.channel.summary(),
            "gateway": self.gateway.summary(),
            "baterija_min_%": round(min(batteries), 2) if batteries else None,
            "baterija_prosek_%": round(sum(batteries) / len(batteries), 2) if batteries else None,
            "ugasenih_uredjaja": sum(1 for d in self.devices.values() if not d.alive),
            "lanac": self.integrity.verify(),
        }


def run_scenario(scenario_name: str, store: Store | None = None, bus: EventBus | None = None,
                 label: str = "", progress: Callable[[float, Tick], None] | None = None) -> tuple[Run, SimulationEngine]:
    """Pokretanje iz komandne linije ili dashboarda u jednom pozivu."""
    config = AppConfig.load()
    store = store or Store()
    scenario = config.scenario(scenario_name)
    engine = SimulationEngine(config, scenario, store, bus=bus, label=label)
    run = engine.run(progress=progress)
    return run, engine
