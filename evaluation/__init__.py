"""
AquaVigil / evaluation

Merenje tacnosti sistema.

Poredi ono sto je scenario ubacio (injected_faults — prava istina, kojoj
detektori nemaju pristup) sa onim sto je sistem zakljucio (hypotheses,
alarms). Time projekat ne pokazuje samo da radi, nego i koliko dobro.

  * metrics.py     — tacnost, kasnjenje detekcije, lazni alarmi, energija, NRW
  * comparator.py  — poredjenje pokretanja i osetljivost na prag poverenja
"""

from .comparator import HEADLINE_METRICS, RunComparator, RunSummary
from .metrics import (
    ACTION_GROUPS,
    EvaluationResult,
    Evaluator,
    FaultOutcome,
    action_group_of,
    evaluate_run,
)

__all__ = [
    "Evaluator", "EvaluationResult", "FaultOutcome", "evaluate_run",
    "ACTION_GROUPS", "action_group_of",
    "RunComparator", "RunSummary", "HEADLINE_METRICS",
]
