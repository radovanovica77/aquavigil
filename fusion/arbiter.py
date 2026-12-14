"""
AquaVigil / fusion / arbiter.py

Arbitar uzroka — mesto na kome sistem donosi presudu.

Tok:
  1. dokaz stigne na magistralu i uđe u prozor subjekta
  2. arbitar uzme sve vazece dokaze o tom subjektu (brojilo ili zona)
  3. dokazi se pripreme: oslabe po starosti i pouzdanosti, grupisu po
     tvrdnji da se zavisni ne bi brojali vise puta
  4. kombinuju se Dempsterovim pravilom
  5. racunaju se uverenje, moguce i pignisticka verovatnoca po uzroku
  6. sastavlja se objasnjenje: koji dokaz je presudio i sta je iskljuceno
  7. hipoteza ide u bazu i na magistralu, gde je preuzima kontrolni sloj

Dve zastite od nepotrebnog rada:
  * presuda se ne pravi za svaki dokaz, nego kada se stanje BITNO promeni
    (nov dokaz jaci od praga, promena pobednika ili poverenja)
  * ako svi dokazi isteknu, subjekt se vraca u "uredno stanje" — bez toga
    bi alarm ostao otvoren zauvek

Kada nema nijednog dokaza, arbitar ne izmislja presudu: vraca uredno
stanje sa poverenjem koje odgovara odsustvu nalaza.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from config.loader import AppConfig
from core.bus import Event, EventBus
from core.enums import CauseType, Topic
from core.models import CauseScore, Evidence, Hypothesis
from storage.repository import Store

from .dempster_shafer import THETA, belief, belief_of_set, combine, entropy, pignistic, plausibility
from .evidence import EvidencePreparer, PreparedEvidence
from .explain import build_explanation, contributions

logger = logging.getLogger("aquavigil.fusion")

MAX_GROUP = 3          # najveci broj uzroka u akcionoj grupi
GROUP_GAIN = 0.08      # koliko grupa mora da nadmasi pojedinacnu presudu


def best_action_group(masses, ranking, max_group: int = MAX_GROUP):
    """
    Najbolja grupa nerazlucivih uzroka koji traze isti postupak.

    Kada se zaglavljeno brojilo ne moze razluciti od manipulacije, uverenje u
    svaki pojedinacno je nula, a u tvrdnju "jedno od to dvoje" visoko — i tacno.
    Posto obe mogucnosti traze isti izlazak na teren, ta tvrdnja je dovoljna za
    odluku, pa je sistem prijavljuje umesto da nasumicno bira pobednika.

    Grupa je prihvatljiva samo ako svi clanovi zahtevaju istu radnju i istu
    vrstu problema — inace bi se spajali nespojivi zakljucci.
    """
    candidates = [r.cause for r in ranking[:max_group]
                  if r.pignistic > 0.05 and r.cause not in (CauseType.NORMAL, CauseType.UNKNOWN)]
    best: list[CauseType] = []
    best_belief = 0.0
    for size in (2, 3):
        if len(candidates) < size:
            break
        group = candidates[:size]
        if len({c.requires_field_visit for c in group}) != 1:
            continue
        if len({c.is_loss for c in group}) != 1:
            continue
        value = belief_of_set(masses, group)
        if value > best_belief:
            best, best_belief = group, value
    return best, best_belief


@dataclass
class SubjectBuffer:
    """Dokazi o jednom subjektu unutar vremenskog prozora."""

    subject_id: str
    subject_kind: str = "meter"
    items: list[Evidence] = field(default_factory=list)
    last_hypothesis: Hypothesis | None = None
    last_ts: datetime | None = None
    dirty: bool = False

    def add(self, evidence: Evidence) -> None:
        self.items.append(evidence)
        self.subject_kind = evidence.subject_kind
        self.dirty = True

    def prune(self, cutoff: datetime) -> None:
        self.items = [e for e in self.items if e.ts >= cutoff]


class CauseArbiter:
    """
    Primer:
        arbiter = CauseArbiter(config, store, run_id, bus)
        ... engine.run() ...
        arbiter.flush()
    """

    MIN_INTERVAL = timedelta(minutes=30)      # najkrace vreme izmedju dve presude o istom subjektu
    CHANGE_THRESHOLD = 0.10                   # promena poverenja koja opravdava novu presudu
    MAX_GROUP = 3                             # najveci broj uzroka u akcionoj grupi
    GROUP_GAIN = 0.08                         # koliko grupa mora da nadmasi pojedinacnu presudu

    def __init__(self, config: AppConfig, store: Store, run_id: str, bus: EventBus) -> None:
        self.config = config
        self.settings = config.settings
        self.store = store
        self.run_id = run_id
        self.bus = bus

        cfg = self.settings.section("fusion")
        self.preparer = EvidencePreparer(self.settings)
        self.window = self.preparer.window
        self.min_evidence = int(cfg.get("min_evidence_count", 1))
        self.conflict_threshold = float(cfg.get("conflict_threshold", 0.75))
        self.min_confidence = float(cfg.get("min_confidence_for_alarm", 0.55))

        self.buffers: dict[str, SubjectBuffer] = {}
        self.writer = store.hypotheses.writer()
        self.produced = 0
        self.suppressed = 0
        self.cleared = 0

        bus.subscribe(Topic.EVIDENCE_EMITTED, self._on_evidence, name="fusion.evidence", priority=60)
        bus.subscribe(Topic.TICK, self._on_tick, name="fusion.tick", priority=60)
        bus.subscribe(Topic.RUN_FINISHED, lambda e: self.flush(), name="fusion.finish", priority=60)

    # -- ulaz -------------------------------------------------------------------

    def _on_evidence(self, event: Event) -> None:
        evidence: Evidence = event.payload
        buffer = self.buffers.setdefault(evidence.subject_id,
                                         SubjectBuffer(evidence.subject_id, evidence.subject_kind))
        buffer.add(evidence)
        # jak dokaz trazi presudu odmah; slab ceka sledecu proveru
        if evidence.strength >= 0.6 or self._is_urgent(evidence):
            self.arbitrate(evidence.subject_id, event.ts or evidence.ts)

    @staticmethod
    def _is_urgent(evidence: Evidence) -> bool:
        """Dokazi koji ne smeju da cekaju: pucanje i povratni tok."""
        for subset, mass in evidence.masses.items():
            if subset == THETA or mass < 0.4:
                continue
            if subset <= {CauseType.PIPE_BURST, CauseType.BACKFLOW}:
                return True
        return False

    def _on_tick(self, event: Event) -> None:
        now = event.ts
        if now.minute % 30 != 0:
            return
        for subject_id, buffer in list(self.buffers.items()):
            before = len(buffer.items)
            buffer.prune(now - (self.window * 2 if buffer.subject_kind == "zone" else self.window))
            if buffer.dirty or len(buffer.items) != before:
                self.arbitrate(subject_id, now)

    # -- presuda ----------------------------------------------------------------

    def arbitrate(self, subject_id: str, now: datetime, force: bool = False) -> Hypothesis | None:
        buffer = self.buffers.get(subject_id)
        if buffer is None:
            return None

        # Zonski nalazi se odnose na 24-satni bilans, pa im prozor mora biti duzi
        # od prozora za pojedinacna brojila — inace istice pre nego sto stigne
        # sledeci nalaz i alarm se stalno otvara i zatvara.
        window = self.window * 2 if buffer.subject_kind == "zone" else self.window
        buffer.prune(now - window)
        prepared = self.preparer.prepare(buffer.items, now, window)
        buffer.dirty = False

        if len(prepared) < self.min_evidence:
            return self._clear(buffer, now)

        result = combine([p.masses for p in prepared])
        masses = result.masses
        bet = pignistic(masses)

        ranking = [
            CauseScore(cause=cause, belief=belief(masses, cause),
                       plausibility=plausibility(masses, cause), pignistic=score)
            for cause, score in sorted(bet.items(), key=lambda kv: -kv[1])
        ][:6]
        if not ranking:
            return self._clear(buffer, now)

        winner = ranking[0].cause
        confidence = ranking[0].pignistic

        # Akciona grupa: ako se prva dva ili tri uzroka ne mogu razluciti, a svi
        # traze isti postupak, sistem ne bira nasumicno nego prijavljuje tvrdnju
        # u koju stvarno veruje ("jedno od to dvoje") — i to sa punim poverenjem.
        group, group_belief = self._action_group(masses, ranking)
        if group and group_belief >= confidence + self.GROUP_GAIN:
            confidence = group_belief

        # visok sukob: presuda se ne prikazuje kao sigurna
        if result.conflict >= self.conflict_threshold:
            confidence *= (1.0 - result.conflict)
            winner_score = ranking[0]
            ranking[0] = CauseScore(winner_score.cause, winner_score.belief,
                                    winner_score.plausibility, confidence)

        if not force and not self._worth_publishing(buffer, winner, confidence, now):
            self.suppressed += 1
            return None

        contribs = contributions(prepared, winner, ranking[0].pignistic)
        explanation = build_explanation(winner, ranking, prepared, result.conflict, contribs)
        if group and group_belief >= ranking[0].pignistic + self.GROUP_GAIN:
            names = " ili ".join(c.label.lower() for c in group)
            explanation.insert(1, f"Ne moze se razluciti {names} ({group_belief:.0%} u tu tvrdnju), "
                                  f"ali sve mogucnosti traze isti postupak.")

        hypothesis = Hypothesis(
            run_id=self.run_id, ts=now, subject_id=subject_id, subject_kind=buffer.subject_kind,
            ranking=ranking, confidence=confidence, conflict=result.conflict,
            evidence_ids=[p.evidence.evidence_id for p in prepared],
            explanation=explanation,
        )
        self._publish(buffer, hypothesis, now)
        return hypothesis

    def _action_group(self, masses, ranking) -> tuple[list[CauseType], float]:
        return best_action_group(masses, ranking, self.MAX_GROUP)

    def _clear(self, buffer: SubjectBuffer, now: datetime) -> Hypothesis | None:
        """Svi dokazi istekli: subjekt se vraca u uredno stanje."""
        last = buffer.last_hypothesis
        if last is None or last.top_cause in (CauseType.NORMAL, CauseType.UNKNOWN):
            return None
        if buffer.last_ts and (now - buffer.last_ts) < self.MIN_INTERVAL:
            return None
        ranking = [CauseScore(CauseType.NORMAL, 0.7, 1.0, 0.7)]
        hypothesis = Hypothesis(
            run_id=self.run_id, ts=now, subject_id=buffer.subject_id, subject_kind=buffer.subject_kind,
            ranking=ranking, confidence=0.7, conflict=0.0, evidence_ids=[],
            explanation=[f"Svi dokazi o dogadjaju '{last.top_cause.label}' su istekli "
                         f"({self.window.total_seconds()/3600:.0f} h bez novog nalaza) — stanje uredno."],
        )
        self.cleared += 1
        self._publish(buffer, hypothesis, now)
        return hypothesis

    def _worth_publishing(self, buffer: SubjectBuffer, winner: CauseType,
                          confidence: float, now: datetime) -> bool:
        last = buffer.last_hypothesis
        if last is None:
            return True
        if buffer.last_ts and (now - buffer.last_ts) < self.MIN_INTERVAL:
            # unutar minimalnog razmaka samo bitna promena prolazi
            return (winner != last.top_cause and confidence >= self.min_confidence)
        if winner != last.top_cause:
            return True
        return abs(confidence - last.confidence) >= self.CHANGE_THRESHOLD

    def _publish(self, buffer: SubjectBuffer, hypothesis: Hypothesis, now: datetime) -> None:
        buffer.last_hypothesis = hypothesis
        buffer.last_ts = now
        self.writer.add(hypothesis.to_row())
        self.produced += 1
        self.bus.publish(Topic.HYPOTHESIS_FORMED, hypothesis, ts=now, source="fusion")

    # -- uvid -------------------------------------------------------------------

    def current(self, subject_id: str) -> Hypothesis | None:
        buffer = self.buffers.get(subject_id)
        return buffer.last_hypothesis if buffer else None

    def inspect(self, subject_id: str, now: datetime) -> dict[str, Any]:
        """
        Rastavljena presuda za stranicu Arbitraza uzroka: svaki dokaz, njegova
        tezina, doprinos i sta iskljucuje.
        """
        buffer = self.buffers.get(subject_id)
        if buffer is None or not buffer.items:
            return {"subjekt": subject_id, "dokazi": [], "presuda": None}

        prepared = self.preparer.prepare(buffer.items, now)
        if not prepared:
            return {"subjekt": subject_id, "dokazi": [], "presuda": None}

        result = combine([p.masses for p in prepared])
        bet = pignistic(result.masses)
        winner = max(bet, key=bet.get)
        contribs = contributions(prepared, winner, bet[winner])

        return {
            "subjekt": subject_id,
            "presuda": winner.label,
            "poverenje": round(bet[winner], 3),
            "sukob": round(result.conflict, 3),
            "neodredjenost": round(entropy(result.masses), 3),
            "neznanje": round(result.masses.get(THETA, 0.0), 3),
            "dokazi": [
                {
                    "detektor": p.detector.label,
                    "nalaz": p.note,
                    "jacina": round(p.evidence.strength, 2),
                    "starost_h": round(p.age_hours, 1),
                    "pouzdanost": round(p.reliability, 2),
                    "tezina": round(p.weight, 3),
                    "ponavljanja": p.repeats,
                    "doprinos": round(next((c.delta for c in contribs if c.note == p.note), 0.0), 3),
                    "obelezja": p.evidence.features,
                }
                for p in prepared
            ],
            "rangirano": [{"uzrok": c.label, "uverenje": round(belief(result.masses, c), 3),
                           "moguce": round(plausibility(result.masses, c), 3), "betp": round(s, 3)}
                          for c, s in sorted(bet.items(), key=lambda kv: -kv[1])[:6]],
        }

    def flush(self) -> None:
        self.writer.flush()

    def stats(self) -> dict[str, int]:
        return {"presuda": self.produced, "potisnuto": self.suppressed,
                "vraceno_u_uredno": self.cleared, "subjekata": len(self.buffers)}
