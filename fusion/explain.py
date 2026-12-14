"""
AquaVigil / fusion / explain.py

Objasnjenje presude.

Sistem koji kaze "manipulacija brojilom, 71%" bez obrazlozenja nije
upotrebljiv: operater ne moze da proveri zakljucak, pa ce ga ili slepo
pratiti ili ignorisati. Zato svaka presuda nosi tri vrste objasnjenja:

  * KOJI DOKAZ JE PRESUDIO — doprinos svakog dokaza se meri tako sto se
    presuda izracuna PONOVO bez njega; koliko padne verovatnoca pobednika,
    toliko je taj dokaz vredeo. To je poznato kao izostavljanje jednog
    (leave-one-out) i pravedno je prema dokazima koji sami ne tvrde
    pobednika, ali iskljucuju takmace.

  * STA JE ISKLJUCENO — kandidat koji je bio u igri pa je ispao, i koji
    ga je dokaz izbacio. Ovo je najvredniji deo za korisnika: ne samo
    "zaglavljeno brojilo", nego i "nije odmor, jer zona ima visak".

  * KOLIKO SE VERUJE — poverenje, razlika u odnosu na drugoplasiranog,
    i sukob medju detektorima.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from core.enums import CauseType

from .dempster_shafer import THETA, MassMap, combine, pignistic
from .evidence import PreparedEvidence


@dataclass
class Contribution:
    """Doprinos jednog dokaza konacnoj presudi."""

    detector: str
    note: str
    delta: float                # koliko bi pobednik izgubio bez ovog dokaza
    supports: bool              # da li dokaz uopste pominje pobednika
    excludes: list[CauseType]   # kandidati koje ovaj dokaz iskljucuje
    weight: float
    age_hours: float
    repeats: int


def contributions(prepared: Sequence[PreparedEvidence], winner: CauseType,
                  final_score: float) -> list[Contribution]:
    """Doprinos svakog dokaza metodom izostavljanja jednog."""
    result: list[Contribution] = []
    if len(prepared) <= 1:
        for item in prepared:
            result.append(Contribution(item.detector.label, item.note, final_score,
                                       winner in _mentioned(item.masses), [], item.weight,
                                       item.age_hours, item.repeats))
        return result

    for index, item in enumerate(prepared):
        rest = [p.masses for j, p in enumerate(prepared) if j != index]
        without = pignistic(combine(rest).masses).get(winner, 0.0)
        mentioned = _mentioned(item.masses)
        excluded = [c for c in _mentioned_all(prepared, index) if c not in mentioned]
        result.append(Contribution(
            detector=item.detector.label, note=item.note, delta=final_score - without,
            supports=winner in mentioned, excludes=excluded[:3],
            weight=item.weight, age_hours=item.age_hours, repeats=item.repeats,
        ))
    result.sort(key=lambda c: -c.delta)
    return result


def _mentioned(masses: MassMap) -> set[CauseType]:
    """Uzroci koje dokaz smatra mogucim (izvan neznanja)."""
    causes: set[CauseType] = set()
    for subset, mass in masses.items():
        if subset != THETA and mass > 1e-6:
            causes |= set(subset)
    return causes


def _mentioned_all(prepared: Sequence[PreparedEvidence], skip: int) -> set[CauseType]:
    causes: set[CauseType] = set()
    for index, item in enumerate(prepared):
        if index != skip:
            causes |= _mentioned(item.masses)
    return causes


def build_explanation(winner: CauseType, ranking, prepared: Sequence[PreparedEvidence],
                      conflict: float, contribs: Sequence[Contribution]) -> list[str]:
    """Objasnjenje u recenicama, spremno za prikaz."""
    lines: list[str] = []
    if not ranking:
        return ["Nema dovoljno dokaza za presudu."]

    top = ranking[0]
    lines.append(f"Presuda: {winner.label} ({top.pignistic:.0%}), "
                 f"raspon uverenja {top.belief:.0%}\u2013{top.plausibility:.0%}.")

    decisive = [c for c in contribs if c.delta > 0.02][:3]
    for contrib in decisive:
        age = "upravo" if contrib.age_hours < 1 else f"pre {contrib.age_hours:.0f} h"
        repeat = f", potvrdjeno {contrib.repeats}x" if contrib.repeats > 1 else ""
        role = "potvrdjuje" if contrib.supports else "suzava izbor"
        lines.append(f"{contrib.detector} {role} (+{contrib.delta:.0%}, {age}{repeat}): {contrib.note}")

    # sta je iskljuceno
    eliminated = _eliminated(ranking, contribs)
    if eliminated:
        lines.append(eliminated)

    if len(ranking) > 1:
        second = ranking[1]
        margin = top.pignistic - second.pignistic
        if margin < 0.15:
            lines.append(f"Presuda je tesna: {second.cause.label} ({second.pignistic:.0%}) "
                         f"je blizu, razlika svega {margin:.0%}.")

    if conflict > 0.5:
        lines.append(f"Detektori se ne slazu (sukob {conflict:.0%}) — presudu treba proveriti.")
    ignorance = sum(m for s, m in _last_masses(prepared).items() if s == THETA)
    if ignorance > 0.5:
        lines.append("Malo podataka: sistem jos nema dovoljno dokaza za pouzdan zakljucak.")
    return lines


def _eliminated(ranking, contribs: Sequence[Contribution]) -> str:
    """Prvi kandidat koji je izbacen i ko ga je izbacio."""
    for contrib in contribs:
        for cause in contrib.excludes:
            score = next((r.pignistic for r in ranking if r.cause == cause), 0.0)
            if score < 0.12:
                return f"Iskljuceno: {cause.label} — {contrib.detector.split('—')[0].strip()}: {contrib.note}"
    return ""


def _last_masses(prepared: Sequence[PreparedEvidence]) -> MassMap:
    return combine([p.masses for p in prepared]).masses if prepared else {THETA: 1.0}
