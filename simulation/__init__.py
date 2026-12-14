"""
AquaVigil / simulation

Fizicka simulacija: mreza, potrosnja, uredjaji i kvarovi.

  * demand.py      — stohasticka potrosnja po uredjajima u domacinstvu
  * faults.py      — prevodjenje kvarova iz scenarija u fizicke efekte
  * hydraulics.py  — EPANET (WNTR) proracun sa rezervnim solverom
  * battery.py     — model baterije mernog uredjaja
  * valve.py       — daljinski ventil
  * device.py      — virtuelno brojilo sa senzorima i firmverom
  * engine.py      — orkestracija jednog koraka i cele simulacije
"""

from .battery import Battery, BatteryUsage
from .demand import DemandGenerator
from .device import Environment, VirtualMeter
from .engine import SimulationEngine, StepSummary, run_scenario
from .faults import FaultEngine, MeterEffects, ZoneEffects
from .hydraulics import EpanetHydraulics, HydraulicState, SimpleHydraulics, build_hydraulics
from .valve import Valve

__all__ = [
    "SimulationEngine", "StepSummary", "run_scenario",
    "DemandGenerator", "FaultEngine", "MeterEffects", "ZoneEffects",
    "build_hydraulics", "EpanetHydraulics", "SimpleHydraulics", "HydraulicState",
    "VirtualMeter", "Environment", "Battery", "BatteryUsage", "Valve",
]
