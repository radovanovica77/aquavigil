"""
AquaVigil / simulation / hydraulics.py

Hidraulicki proracun mreze.

Dva solvera iza istog interfejsa:

  * EpanetHydraulics — WNTR / EPANET, stvarni inzenjerski proracun.
    U svakom koraku se u model upisu stvarne potrosnje svih cvorova
    i curenja u mrezi (kao emiteri), pa se resi staticko stanje.
    Jedan proracun traje oko 12 ms.

  * SimpleHydraulics — rezervni model bez spoljnih biblioteka: pritisak
    u zoni opada sa protokom po Hazen-Williamsovoj zavisnosti. Koristi
    se ako WNTR ne moze da se ucita, da projekat ne zavisi od jedne
    biblioteke.

Izlaz je HydraulicState: pritisak u svakom cvoru i protok na ulazu u
svaku zonu. Protok na ulazu je fizicki: zbir potrosnje cvorova i curenja,
onako kako ga vidi ulazno brojilo.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.loader import NetworkRegistry

logger = logging.getLogger("aquavigil.hydraulics")

M_PER_BAR = 10.197          # metara vodenog stuba po baru
INLET_PIPES = {"Z1": "P_MAG_Z1", "Z2": "P_MAG_Z2", "Z3": "P_MAG_Z3"}


@dataclass
class HydraulicState:
    """Resenje jednog koraka."""

    pressure_bar: dict[str, float] = field(default_factory=dict)      # cvor -> bar
    inlet_flow_lph: dict[str, float] = field(default_factory=dict)    # zona -> l/h
    leak_flow_lph: dict[str, float] = field(default_factory=dict)     # zona -> l/h stvarnog curenja u mrezi
    zone_pressure: dict[str, dict[str, float]] = field(default_factory=dict)  # zona -> {avg,min,max}
    solver: str = "epanet"
    solved: bool = True

    def pressure_at(self, node: str, default: float = 3.5) -> float:
        return self.pressure_bar.get(node, default)


class _BaseHydraulics:

    def __init__(self, registry: NetworkRegistry) -> None:
        self.registry = registry
        self.zone_nodes: dict[str, list[str]] = {
            z.zone_id: [s.meter.node for s in registry.by_zone(z.zone_id) if not s.is_inlet]
            for z in registry.zones
        }
        self.node_zone: dict[str, str] = {
            node: zone for zone, nodes in self.zone_nodes.items() for node in nodes
        }
        self.last: HydraulicState | None = None

    def zone_of(self, node: str) -> str | None:
        """Zona kojoj cvor pripada; za razvodne i ulazne cvorove po nastavku imena."""
        if node in self.node_zone:
            return self.node_zone[node]
        for zone_id in self.zone_nodes:
            if node.endswith(f"_{zone_id}"):
                return zone_id
        return None

    def _summarize(self, state: HydraulicState, offsets: dict[str, float]) -> HydraulicState:
        """Primenjuje pomeraj pritiska po zoni i racuna zbirne vrednosti."""
        for zone_id, nodes in self.zone_nodes.items():
            offset = offsets.get(zone_id, 0.0)
            if offset:
                for node in nodes + [self.registry.zone(zone_id).inlet_node]:
                    if node in state.pressure_bar:
                        state.pressure_bar[node] = max(0.0, state.pressure_bar[node] + offset)
            values = [state.pressure_bar[n] for n in nodes if n in state.pressure_bar]
            if values:
                state.zone_pressure[zone_id] = {
                    "avg": sum(values) / len(values), "min": min(values), "max": max(values),
                }
        self.last = state
        return state


class EpanetHydraulics(_BaseHydraulics):
    """WNTR / EPANET solver."""

    def __init__(self, inp_path: Path, registry: NetworkRegistry, workdir: Path | None = None) -> None:
        super().__init__(registry)
        import wntr  # uvoz ovde, da rezervni solver radi i bez WNTR-a

        self.wntr = wntr
        self.wn = wntr.network.WaterNetworkModel(str(inp_path))
        self.wn.options.time.duration = 0
        self.wn.options.time.report_timestep = 900
        self.wn.options.hydraulic.demand_model = "PDD"

        # Obrasci potrosnje iz .inp se uklanjaju: stvarne potrosnje se upisuju svaki korak.
        for name in self.wn.junction_name_list:
            junction = self.wn.get_node(name)
            if junction.demand_timeseries_list:
                junction.demand_timeseries_list[0].pattern_name = None
                junction.demand_timeseries_list[0].base_value = 0.0

        self.elevation = {n: float(self.wn.get_node(n).elevation) for n in self.wn.junction_name_list}
        self.sim = wntr.sim.EpanetSimulator(self.wn)
        self.workdir = workdir
        self._emitter_nodes: set[str] = set()
        self._fallback = SimpleHydraulics(inp_path, registry)
        self.failures = 0

    def solve(self, node_demand_lph: dict[str, float], leaks_lph: dict[str, float] | None = None,
              pressure_offsets: dict[str, float] | None = None) -> HydraulicState:
        leaks_lph = leaks_lph or {}
        pressure_offsets = pressure_offsets or {}

        # 1) potrosnja cvorova
        for name in self.wn.junction_name_list:
            junction = self.wn.get_node(name)
            if junction.demand_timeseries_list:
                junction.demand_timeseries_list[0].base_value = node_demand_lph.get(name, 0.0) / 3.6e6

        # 2) curenja kao emiteri: Q = C * p^0.5  -> C = Q / sqrt(p)
        for node in self._emitter_nodes:
            self.wn.get_node(node).emitter_coefficient = None
        self._emitter_nodes.clear()
        for node, lph in leaks_lph.items():
            if node not in self.wn.junction_name_list or lph <= 0:
                continue
            p_m = M_PER_BAR * (self.last.pressure_at(node, 3.2) if self.last else 3.2)
            self.wn.get_node(node).emitter_coefficient = (lph / 3.6e6) / math.sqrt(max(p_m, 1.0))
            self._emitter_nodes.add(node)

        # 3) proracun
        try:
            results = self.sim.run_sim(version=2.2)
        except Exception as exc:  # noqa: BLE001
            self.failures += 1
            logger.warning("EPANET nije konvergirao (%s) — koristi se rezervni solver.", exc)
            state = self._fallback.solve(node_demand_lph, leaks_lph, pressure_offsets)
            state.solver = "fallback"
            return state

        pressures_m = results.node["pressure"].iloc[0]
        flows = results.link["flowrate"].iloc[0]

        state = HydraulicState(solver="epanet")
        for name in self.wn.junction_name_list:
            state.pressure_bar[name] = max(0.0, float(pressures_m[name]) / M_PER_BAR)

        for zone_id, pipe in INLET_PIPES.items():
            state.inlet_flow_lph[zone_id] = abs(float(flows[pipe])) * 3.6e6

        # stvarni protok emitera pri izracunatom pritisku
        # Regulacija pritiska u zoni (PRV) deluje i na emitere: Q = C * sqrt(p).
        # Ofset zone se primenjuje pre racunanja curenja, pa spustanje pritiska
        # fizicki smanjuje gubitak — to je efekat koji modul 8 treba da pokaze.
        state.leak_flow_lph = {zone_id: 0.0 for zone_id in self.zone_nodes}
        for node in self._emitter_nodes:
            zone_id = self.zone_of(node)
            if zone_id is None:
                continue
            coeff = self.wn.get_node(node).emitter_coefficient or 0.0
            p_solved = max(float(pressures_m[node]), 0.0)
            p_actual = max(p_solved + pressure_offsets.get(zone_id, 0.0) * M_PER_BAR, 0.0)
            leak_solved = coeff * math.sqrt(p_solved) * 3.6e6
            leak_actual = coeff * math.sqrt(p_actual) * 3.6e6
            state.leak_flow_lph[zone_id] += leak_actual
            state.inlet_flow_lph[zone_id] = max(0.0, state.inlet_flow_lph[zone_id] - (leak_solved - leak_actual))

        return self._summarize(state, pressure_offsets)


class SimpleHydraulics(_BaseHydraulics):
    """
    Rezervni model bez spoljnih biblioteka.

    Napor na ulazu u zonu: H = H0 - k * Q^1.85 (Hazen-Williams).
    Pritisak u cvoru: p = (H - kota) / 10.2, umanjen za pad na prikljucku.
    Konstante su kalibrisane prema resenju EPANET-a za ovu mrezu.
    """

    H0 = 125.4                     # napor iza izvora, m
    K_MAIN = 0.55                  # koeficijent gubitka magistrale
    K_ZONE = {"Z1": 2.1, "Z2": 1.6, "Z3": 2.4}

    def __init__(self, inp_path: Path, registry: NetworkRegistry) -> None:
        super().__init__(registry)
        self.elevation = self._read_elevations(inp_path)

    @staticmethod
    def _read_elevations(inp_path: Path) -> dict[str, float]:
        elevations: dict[str, float] = {}
        section = None
        for line in Path(inp_path).read_text(encoding="utf-8", errors="ignore").splitlines():
            text = line.split(";")[0].strip()
            if not text:
                continue
            if text.startswith("["):
                section = text.upper()
                continue
            if section == "[JUNCTIONS]":
                parts = re.split(r"\s+", text)
                if len(parts) >= 2:
                    try:
                        elevations[parts[0]] = float(parts[1])
                    except ValueError:
                        pass
        return elevations

    def solve(self, node_demand_lph: dict[str, float], leaks_lph: dict[str, float] | None = None,
              pressure_offsets: dict[str, float] | None = None) -> HydraulicState:
        leaks_lph = leaks_lph or {}
        pressure_offsets = pressure_offsets or {}
        state = HydraulicState(solver="fallback")

        zone_flow_lps: dict[str, float] = {}
        for zone_id, nodes in self.zone_nodes.items():
            demand = sum(node_demand_lph.get(n, 0.0) for n in nodes)
            leak = sum(lph for node, lph in leaks_lph.items() if self.zone_of(node) == zone_id)
            state.inlet_flow_lph[zone_id] = demand + leak
            state.leak_flow_lph[zone_id] = leak
            zone_flow_lps[zone_id] = (demand + leak) / 3600.0

        total_lps = sum(zone_flow_lps.values())
        head_main = self.H0 - self.K_MAIN * total_lps ** 1.85

        for zone_id, nodes in self.zone_nodes.items():
            head = head_main - self.K_ZONE[zone_id] * zone_flow_lps[zone_id] ** 1.85
            inlet = self.registry.zone(zone_id).inlet_node
            state.pressure_bar[inlet] = max(0.0, (head - self.elevation.get(inlet, 90.0)) / M_PER_BAR)
            for node in nodes:
                service_loss = 0.02 * (node_demand_lph.get(node, 0.0) / 1000.0) ** 1.85
                p = (head - self.elevation.get(node, 90.0)) / M_PER_BAR - service_loss
                state.pressure_bar[node] = max(0.0, p)

        return self._summarize(state, pressure_offsets)


def build_hydraulics(inp_path: Path, registry: NetworkRegistry, settings: Any = None) -> _BaseHydraulics:
    """Bira solver: EPANET ako je dostupan, inace rezervni."""
    allow_fallback = True
    if settings is not None:
        allow_fallback = bool(settings.get("network_model.fallback_solver", True))
    try:
        model = EpanetHydraulics(inp_path, registry)
        logger.info("Hidraulika: EPANET (WNTR)")
        return model
    except Exception as exc:  # noqa: BLE001
        if not allow_fallback:
            raise
        logger.warning("WNTR nije dostupan (%s) — koristi se rezervni solver.", exc)
        return SimpleHydraulics(inp_path, registry)
