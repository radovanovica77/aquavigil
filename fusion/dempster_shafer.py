"""
AquaVigil / fusion / dempster_shafer.py

Kombinovanje dokaza po teoriji Dempster-Shafera.

Zasto ne obicna verovatnoca: detektor cesto zna manje nego sto bi
verovatnoca zahtevala. Kada D2 vidi nultu potrosnju, on iskreno zna
samo da je rec o JEDNOM OD TROJE — odsustvu, zaglavljenom brojilu ili
manipulaciji. Verovatnocom bi morao da izmisli podelu (33/33/33), a
masom moze da kaze tacno ono sto zna: 0.6 na ceo skup {A,B,C}, ostatak
na neznanje.

Kada zatim D3 kaze "nije odsustvo, jer zona ima visak", presek dva
skupa iskljucuje odsustvo — i odgovor se dobija bez ijedne izmisljene
pretpostavke. To je razlog zbog koga je ceo sistem gradjen ovako.

Tri velicine se racunaju za svaku hipotezu:
  * uverenje (belief)      — donja granica: masa koja NUZNO potvrdjuje
  * moguce (plausibility)  — gornja granica: masa koja joj NE PROTIVRECI
  * pignisticka verovatnoca (BetP) — vrednost za odlucivanje; masa skupa
    se ravnomerno deli na clanove, jer u trenutku odluke moramo izabrati

Uz to se meri SUKOB (K): koliko se dokazi medjusobno iskljucuju. Visok
sukob znaci da detektori govore razlicite price — presuda se tada
proglasava nepouzdanom umesto da se lazno prikaze kao sigurna.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from core.enums import FRAME_OF_DISCERNMENT, CauseType

Subset = frozenset[CauseType]
MassMap = dict[Subset, float]

THETA: Subset = FRAME_OF_DISCERNMENT


@dataclass
class Combination:
    """Rezultat kombinovanja."""

    masses: MassMap = field(default_factory=dict)
    conflict: float = 0.0              # K poslednjeg spajanja
    total_conflict: float = 0.0        # najveci sukob viđen tokom spajanja
    sources: int = 0

    @property
    def ignorance(self) -> float:
        return self.masses.get(THETA, 0.0)


def normalize(masses: MassMap) -> MassMap:
    """Uklanja prazan skup i nule, pa skalira na zbir 1."""
    clean = {s: m for s, m in masses.items() if s and m > 1e-12}
    total = sum(clean.values())
    if total <= 0:
        return {THETA: 1.0}
    if abs(total - 1.0) > 1e-9:
        clean = {s: m / total for s, m in clean.items()}
    return clean


def discount(masses: MassMap, reliability: float) -> MassMap:
    """
    Shaferovo diskontovanje: dokaz nepouzdanog izvora se oslabljuje.

    Sa pouzdanoscu r, svaka masa se mnozi sa r, a oduzeti deo (1-r) ide
    na neznanje. Detektor pouzdanosti 0.65 ne moze sam da donese presudu
    ma koliko bio odlucan — sto je i ispravno.
    """
    reliability = max(0.0, min(1.0, reliability))
    if reliability >= 1.0:
        return dict(masses)
    result: MassMap = {}
    for subset, mass in masses.items():
        if subset == THETA:
            continue
        result[subset] = mass * reliability
    result[THETA] = result.get(THETA, 0.0) + (1.0 - reliability * (1.0 - masses.get(THETA, 0.0)))
    return normalize(result)


def combine_pair(m1: MassMap, m2: MassMap) -> tuple[MassMap, float]:
    """
    Dempsterovo pravilo za dva dokaza.

    Masa se dodeljuje PRESEKU skupova: to je mesto gde se dva iskaza
    slazu. Masa koja padne na prazan skup je sukob (K) i normalizuje se.
    """
    combined: MassMap = {}
    conflict = 0.0
    for s1, v1 in m1.items():
        for s2, v2 in m2.items():
            product = v1 * v2
            if product <= 1e-15:
                continue
            inter = s1 & s2
            if inter:
                combined[inter] = combined.get(inter, 0.0) + product
            else:
                conflict += product

    if conflict >= 1.0 - 1e-9:
        # potpuno protivrecni dokazi: sistem se vraca na neznanje
        return {THETA: 1.0}, 1.0
    scale = 1.0 / (1.0 - conflict)
    return {s: v * scale for s, v in combined.items()}, conflict


def combine(evidence_masses: Iterable[MassMap]) -> Combination:
    """Uzastopno kombinovanje svih dokaza."""
    items = [normalize(m) for m in evidence_masses if m]
    if not items:
        return Combination(masses={THETA: 1.0})

    current = items[0]
    last_conflict = 0.0
    max_conflict = 0.0
    for nxt in items[1:]:
        current, k = combine_pair(current, nxt)
        last_conflict = k
        max_conflict = max(max_conflict, k)
    return Combination(masses=normalize(current), conflict=last_conflict,
                       total_conflict=max_conflict, sources=len(items))


# ---------------------------------------------------------------------------
# Mere nad raspodelom masa
# ---------------------------------------------------------------------------

def belief(masses: MassMap, cause: CauseType) -> float:
    """Zbir masa skupova koji su SADRZANI u hipotezi: donja granica."""
    target = frozenset([cause])
    return sum(m for s, m in masses.items() if s <= target)


def belief_of_set(masses: MassMap, causes: Iterable[CauseType]) -> float:
    """
    Uverenje u UNIJU vise hipoteza: zbir masa skupova sadrzanih u njoj.

    Ovo je mera koja resava sustinski problem: kada se zaglavljeno brojilo
    ne moze razluciti od manipulacije, uverenje u svaki pojedinacno je nula,
    a uverenje u tvrdnju "jedno od to dvoje" je visoko — i tacno. Posto obe
    mogucnosti traze isti postupak (izlazak ekipe na teren), ta tvrdnja je
    dovoljna za odluku.
    """
    target = frozenset(causes)
    return sum(m for s, m in masses.items() if s <= target and s)


def plausibility(masses: MassMap, cause: CauseType) -> float:
    """Zbir masa skupova koji SEKU hipotezu: gornja granica."""
    return sum(m for s, m in masses.items() if cause in s)


def pignistic(masses: MassMap) -> dict[CauseType, float]:
    """
    Pignisticka transformacija (BetP).

    Masa skupa se deli ravnomerno na njegove clanove. Ovo je korak u kome
    se od "znam da je jedno od troje" prelazi na broj kojim se odlucuje —
    i jedino mesto gde se uvodi pretpostavka.
    """
    result: dict[CauseType, float] = {c: 0.0 for c in FRAME_OF_DISCERNMENT}
    for subset, mass in masses.items():
        if not subset:
            continue
        share = mass / len(subset)
        for cause in subset:
            result[cause] = result.get(cause, 0.0) + share
    return result


def uncertainty_interval(masses: MassMap, cause: CauseType) -> tuple[float, float]:
    return belief(masses, cause), plausibility(masses, cause)


def entropy(masses: MassMap) -> float:
    """
    Mera rasutosti presude (0 = potpuno odredjena).

    Koristi se za prikaz: visoka vrednost znaci da sistem jos nema
    dovoljno podataka, a ne da su detektori u sukobu (za to sluzi K).
    """
    import math
    probs = [p for p in pignistic(masses).values() if p > 1e-12]
    if not probs:
        return 0.0
    h = -sum(p * math.log(p, 2) for p in probs)
    return h / math.log(len(FRAME_OF_DISCERNMENT), 2)


def top_causes(masses: MassMap, limit: int = 5) -> list[tuple[CauseType, float, float, float]]:
    """Rangirana lista: (uzrok, uverenje, moguce, pignisticka)."""
    bet = pignistic(masses)
    rows = [(c, belief(masses, c), plausibility(masses, c), bet.get(c, 0.0)) for c in FRAME_OF_DISCERNMENT]
    rows.sort(key=lambda r: (-r[3], -r[1]))
    return rows[:limit]


def describe(masses: MassMap, limit: int = 4) -> str:
    """Kratak citljiv zapis raspodele, za dnevnik i ispis."""
    items = sorted(masses.items(), key=lambda kv: -kv[1])[:limit]
    parts = []
    for subset, mass in items:
        if subset == THETA:
            parts.append(f"neznanje {mass:.2f}")
        else:
            names = " ili ".join(c.label for c in sorted(subset, key=lambda x: x.value))
            parts.append(f"{names} {mass:.2f}")
    return "; ".join(parts)
