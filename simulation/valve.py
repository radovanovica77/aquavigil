"""
AquaVigil / simulation / valve.py

Daljinski upravljani ventil na prikljucku.

Tri stanja: otvoren, zatvoren, prigusen. Komanda ne uspeva uvek —
mehanicki ventil u zemlji ume da zaglavi, pa model ima malu verovatnocu
kvara. Detektor mora da proveri efekat komande, ne samo da je poslata.
"""

from __future__ import annotations

import numpy as np

from core.enums import ValveState


class Valve:

    THROTTLE_FACTOR = 0.45          # prigusen ventil propusta 45% protoka

    def __init__(self, rng: np.random.Generator, fault_probability: float = 0.02,
                 present: bool = True) -> None:
        self.rng = rng
        self.present = present
        self.fault_probability = fault_probability
        self.state = ValveState.OPEN
        self.cycles = 0

    @property
    def flow_factor(self) -> float:
        """Koliki deo potrosnje stvarno prolazi kroz ventil."""
        if self.state == ValveState.CLOSED:
            return 0.0
        if self.state == ValveState.THROTTLED:
            return self.THROTTLE_FACTOR
        return 1.0

    def command(self, target: ValveState) -> tuple[bool, str]:
        """
        Pokusaj promene stanja.

        Vraca (uspeh, poruka). Neuspeh prevodi ventil u stanje FAULT,
        koje ostaje dok ga servis ne otkloni.
        """
        if not self.present:
            return False, "merno mesto nema ventil"
        if self.state == ValveState.FAULT:
            return False, "ventil u kvaru, ne odgovara na komande"
        if self.state == target:
            return True, "vec u trazenom stanju"

        self.cycles += 1
        if self.rng.random() < self.fault_probability:
            self.state = ValveState.FAULT
            return False, "ventil zaglavio pri pokretanju"

        self.state = target
        return True, f"ventil {target.value}"

    def repair(self) -> None:
        self.state = ValveState.OPEN

    def __repr__(self) -> str:
        return f"Valve({self.state.value}, ciklusa={self.cycles})"
