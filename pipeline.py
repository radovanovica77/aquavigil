"""
AquaVigil / pipeline.py

Jedinstveni pokretac celog sistema.

Motor simulacije namerno ne zna za detektore, fuziju i kontrolu — oni se
pretplacuju na magistralu. Zahvaljujuci tome motor moze da radi i sam
(za generisanje podataka), ali za pun rad neko mora da sastavi sve
slojeve. To radi ovaj modul.

Redosled pretplate odredjuje prioritet na magistrali:
    blizanac i detektori (50) -> fuzija (60) -> kontrola (70)
Tako svaki sloj vidi azuran ulaz prethodnog u istom koraku.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from config.loader import AppConfig
from core.bus import EventBus
from core.models import Run
from storage.repository import Store


@dataclass
class PipelineResult:
    run: Run
    engine: Any
    detectors: Any
    arbiter: Any
    control: Any
    seconds: float

    @property
    def run_id(self) -> str:
        return self.run.run_id

    def stats(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "trajanje_s": round(self.seconds, 1),
            "dokaza": self.detectors.stats(),
            "fuzija": self.arbiter.stats(),
            "kontrola": self.control.summary(),
        }


def run_full(scenario_name: str, store: Store | None = None, label: str = "",
             config: AppConfig | None = None,
             progress: Callable[[float, Any], None] | None = None,
             max_steps: int | None = None) -> PipelineResult:
    """
    Pokrece simulaciju sa svim slojevima: uredjaji, detektori, fuzija, kontrola.

    Primer:
        rezultat = run_full("11_kombinovani", store)
        print(rezultat.stats())
    """
    from control import ControlLayer
    from detectors import DetectorSuite
    from fusion import CauseArbiter
    from simulation import SimulationEngine

    config = config or AppConfig.load()
    store = store or Store()
    scenario = config.scenario(scenario_name)
    bus = EventBus()

    engine = SimulationEngine(config, scenario, store, bus=bus, label=label or scenario.name)
    step_hours = scenario.step.total_seconds() / 3600.0

    detectors = DetectorSuite(config, store, engine.run_id, bus, scenario.start, step_hours)
    arbiter = CauseArbiter(config, store, engine.run_id, bus)
    control = ControlLayer(config, store, engine, bus, detectors=detectors)

    started = time.time()
    run = engine.run(progress=progress, max_steps=max_steps)
    detectors.flush()
    arbiter.flush()

    return PipelineResult(run=run, engine=engine, detectors=detectors, arbiter=arbiter,
                          control=control, seconds=time.time() - started)
