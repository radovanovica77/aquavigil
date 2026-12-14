"""
AquaVigil / fusion

Arbitraza uzroka — jezgro sistema.

Osam detektora emituje dokaze koji sami po sebi nisu presuda: svaki
raspodeljuje masu uverenja po skupovima hipoteza i iskreno prijavljuje
sta ne zna. Ovaj sloj ih kombinuje po teoriji Dempster-Shafera i daje
JEDAN odgovor: rangiranu listu uzroka sa poverenjem i objasnjenjem koji
je dokaz presudio i sta je iskljuceno.

  * dempster_shafer.py — kombinovanje, uverenje, moguce, pignisticka verovatnoca, sukob
  * evidence.py        — starost, pouzdanost izvora, grupisanje zavisnih dokaza
  * explain.py         — doprinos svakog dokaza i sta je iskljuceno
  * arbiter.py         — pretplata na magistralu i donosenje presude
"""

from .arbiter import CauseArbiter, SubjectBuffer, best_action_group
from .dempster_shafer import (
    THETA,
    Combination,
    belief,
    belief_of_set,
    combine,
    combine_pair,
    describe,
    discount,
    entropy,
    normalize,
    pignistic,
    plausibility,
    top_causes,
)
from .evidence import EvidencePreparer, PreparedEvidence
from .replay import ARBITRATION, INDEPENDENT, Reanalyzer, ReplayParams, ReplayResult
from .explain import Contribution, build_explanation, contributions

__all__ = [
    "CauseArbiter", "SubjectBuffer", "best_action_group",
    "combine", "combine_pair", "discount", "normalize", "belief", "belief_of_set", "plausibility",
    "pignistic", "entropy", "top_causes", "describe", "Combination", "THETA",
    "EvidencePreparer", "PreparedEvidence",
    "Reanalyzer", "ReplayParams", "ReplayResult", "ARBITRATION", "INDEPENDENT",
    "contributions", "build_explanation", "Contribution",
]
