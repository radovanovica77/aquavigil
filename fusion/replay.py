"""
AquaVigil / fusion / replay.py

Ponovna analiza vec prikupljenih dokaza.

Dokazi su u bazi, pa se presuda moze izracunati IZNOVA sa drugim
parametrima — bez ponovnog pokretanja simulacije. Jedno ponovno
racunanje traje sekundu-dve umesto pola minuta.

Odatle dve mogucnosti koje sistem inace ne bi imao:

  1. "Sta ako" — sta bi se desilo da je detektor D4 pouzdaniji, da je
     prozor duzi, ili da D3 uopste ne postoji. Odgovor se dobija odmah,
     nad istim podacima, pa je poredjenje posteno.

  2. Poredjenje ARBITRAZE sa NEZAVISNIM DETEKTOROM. U nezavisnom rezimu
     svaki dokaz odmah postaje presuda, bez kombinovanja — tako radi
     sistem sa osam odvojenih pravila, kakvi su uobicajeni u praksi.
     Razlika u tacnosti i broju laznih uzbuna izmedju ta dva rezima je
     merljiv dokaz da fuzija nesto vredi.

Podaci se ne menjaju: ponovna analiza nista ne upisuje u bazu.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable

import pandas as pd

from core.enums import FAULT_TO_CAUSE, CauseType, DetectorId
from core.models import CauseScore, Evidence
from storage.repository import Store

from .arbiter import GROUP_GAIN, best_action_group
from .dempster_shafer import THETA, belief, combine, pignistic, plausibility
from .evidence import EvidencePreparer

ARBITRATION = "arbitraza"
INDEPENDENT = "nezavisno"


@dataclass
class ReplayParams:
    """Parametri jedne ponovne analize."""

    mode: str = ARBITRATION
    window_hours: float = 6.0
    half_life_hours: float = 3.0
    reliability: dict[str, float] = field(default_factory=dict)
    disabled: set[str] = field(default_factory=set)
    min_confidence: float = 0.40
    conflict_threshold: float = 0.75
    use_action_group: bool = True

    def label(self) -> str:
        parts = ["arbitraza" if self.mode == ARBITRATION else "nezavisni detektori"]
        if self.disabled:
            parts.append("bez " + ", ".join(sorted(self.disabled)))
        if not self.use_action_group and self.mode == ARBITRATION:
            parts.append("bez akcione grupe")
        parts.append(f"prag {self.min_confidence:.2f}")
        return " · ".join(parts)


@dataclass
class ReplayResult:
    params: ReplayParams
    hypotheses: pd.DataFrame
    summary: dict[str, Any]
    outcomes: pd.DataFrame

    @property
    def headline(self) -> str:
        s = self.summary
        return (f"{s['tacan_uzrok']}/{s['kvarova']} tacnih uzroka, "
                f"{s['tacan_postupak']}/{s['kvarova']} tacnih postupaka, "
                f"{s['laznih_mernih_mesta']} mernih mesta sa laznom presudom")


class Reanalyzer:
    """
    Primer:
        analyzer = Reanalyzer(store, settings)
        osnovni = analyzer.run(run_id, ReplayParams())
        bez_fuzije = analyzer.run(run_id, ReplayParams(mode=INDEPENDENT))
        print(analyzer.compare(run_id))
    """

    def __init__(self, store: Store, settings: Any = None) -> None:
        self.store = store
        self.settings = settings
        cfg = settings.section("fusion") if settings is not None else {}
        self.base_reliability = dict(cfg.get("detector_reliability", {}))
        self.default_params = ReplayParams(
            window_hours=float(cfg.get("window_hours", 6)),
            half_life_hours=float(cfg.get("decay_half_life_hours", 3.0)),
            reliability=dict(self.base_reliability),
            min_confidence=float(cfg.get("min_confidence_for_alarm", 0.40)),
            conflict_threshold=float(cfg.get("conflict_threshold", 0.75)),
        )

    # -- ucitavanje -----------------------------------------------------------

    def load_evidence(self, run_id: str) -> list[Evidence]:
        rows = self.store.db.query(
            "SELECT * FROM evidence WHERE run_id = ? ORDER BY ts", (run_id,))
        return [Evidence.from_row(row) for row in rows]

    # -- glavna analiza -------------------------------------------------------

    def run(self, run_id: str, params: ReplayParams | None = None) -> ReplayResult:
        params = params or self.default_params
        items = [e for e in self.load_evidence(run_id) if e.detector.value not in params.disabled]
        faults = self.store.faults.for_run(run_id)

        if not items:
            empty = pd.DataFrame(columns=["ts", "subject_id", "top_cause", "confidence", "conflict"])
            return ReplayResult(params, empty, self._score(empty, faults, params), pd.DataFrame())

        preparer = self._preparer(params)
        rows = (self._independent(items, preparer) if params.mode == INDEPENDENT
                else self._arbitrate(items, preparer, params))

        hypotheses = pd.DataFrame(rows)
        summary = self._score(hypotheses, faults, params)
        outcomes = self._outcomes(hypotheses, faults, params)
        return ReplayResult(params, hypotheses, summary, outcomes)

    def _preparer(self, params: ReplayParams) -> EvidencePreparer:
        class _Shim:
            def section(self, _name: str) -> dict[str, Any]:
                return {"window_hours": params.window_hours,
                        "decay_half_life_hours": params.half_life_hours,
                        "detector_reliability": params.reliability}
        return EvidencePreparer(_Shim())

    def _arbitrate(self, items: list[Evidence], preparer: EvidencePreparer,
                   params: ReplayParams) -> list[dict[str, Any]]:
        """Presuda se racuna u trenutku svakog dokaza, nad svim vazecim dokazima."""
        by_subject: dict[str, list[Evidence]] = {}
        for evidence in items:
            by_subject.setdefault(evidence.subject_id, []).append(evidence)

        rows: list[dict[str, Any]] = []
        for subject_id, group in by_subject.items():
            kind = group[0].subject_kind
            window = timedelta(hours=params.window_hours * (2 if kind == "zone" else 1))
            for index, trigger in enumerate(group):
                now = trigger.ts
                active = [e for e in group[:index + 1] if e.ts >= now - window]
                prepared = preparer.prepare(active, now, window)
                if not prepared:
                    continue
                result = combine([p.masses for p in prepared])
                bet = pignistic(result.masses)
                ranking = [CauseScore(cause, belief(result.masses, cause),
                                      plausibility(result.masses, cause), score)
                           for cause, score in sorted(bet.items(), key=lambda kv: -kv[1])][:6]
                if not ranking:
                    continue
                winner = ranking[0].cause
                confidence = ranking[0].pignistic

                if params.use_action_group:
                    group_causes, group_belief = best_action_group(result.masses, ranking)
                    if group_causes and group_belief >= confidence + GROUP_GAIN:
                        confidence = group_belief

                if result.conflict >= params.conflict_threshold:
                    confidence *= (1.0 - result.conflict)

                rows.append({"ts": now, "subject_id": subject_id, "subject_kind": kind,
                             "top_cause": winner.value, "confidence": confidence,
                             "conflict": result.conflict, "dokaza": len(prepared)})
        return rows

    @staticmethod
    def _independent(items: list[Evidence], preparer: EvidencePreparer) -> list[dict[str, Any]]:
        """
        Nezavisni rezim: svaki dokaz sam postaje presuda.

        Dokaz se i dalje umanjuje po pouzdanosti detektora, da poredjenje ne bi
        bilo nepravedno; jedina razlika je sto se dokazi NE kombinuju. Time se
        veran nacin oponasa sistem sa osam odvojenih pravila, gde svako pravilo
        samo dize svoj alarm.
        """
        rows: list[dict[str, Any]] = []
        for evidence in items:
            prepared = preparer.prepare([evidence], evidence.ts)
            if not prepared:
                continue
            masses = prepared[0].masses
            bet = pignistic(masses)
            winner = max(bet, key=bet.get)
            rows.append({"ts": evidence.ts, "subject_id": evidence.subject_id,
                         "subject_kind": evidence.subject_kind, "top_cause": winner.value,
                         "confidence": bet[winner], "conflict": 0.0, "dokaza": 1,
                         "detector": evidence.detector.value})
        return rows

    # -- ocena ----------------------------------------------------------------

    @staticmethod
    def _score(hypotheses: pd.DataFrame, faults, params: ReplayParams) -> dict[str, Any]:
        from evaluation.metrics import ACTION_GROUPS, action_group_of

        real = [f for f in faults if not f.fault.is_benign]
        targets = {f.target_id for f in real}
        hits = group_hits = 0
        delays: list[float] = []

        for fault in faults:
            expected = FAULT_TO_CAUSE[fault.fault]
            if hypotheses.empty:
                continue
            subset = hypotheses[(hypotheses["subject_id"] == fault.target_id)
                                & (hypotheses["ts"] >= fault.start_ts)
                                & (hypotheses["confidence"] >= params.min_confidence)]
            exact = subset[subset["top_cause"] == expected.value]
            if not exact.empty:
                hits += 1
                group_hits += 1
                delays.append((exact["ts"].min() - fault.start_ts).total_seconds() / 3600.0)
                continue
            names = {c.value for c in ACTION_GROUPS.get(action_group_of(expected), set())}
            if not subset[subset["top_cause"].isin(names)].empty:
                group_hits += 1

        if hypotheses.empty:
            false_rows = pd.DataFrame()
        else:
            false_rows = hypotheses[(~hypotheses["subject_id"].isin(targets))
                                    & (hypotheses["confidence"] >= params.min_confidence)
                                    & (~hypotheses["top_cause"].isin(["normal", "vacation"]))]

        total = len(faults)
        return {
            "rezim": params.label(),
            "kvarova": total,
            "tacan_uzrok": hits,
            "tacan_postupak": group_hits,
            "tacnost_uzroka_%": round(100.0 * hits / total, 1) if total else 0.0,
            "tacnost_postupka_%": round(100.0 * group_hits / total, 1) if total else 0.0,
            "prosecno_kasnjenje_h": round(sum(delays) / len(delays), 1) if delays else None,
            "presuda_ukupno": len(hypotheses),
            "laznih_presuda": len(false_rows),
            "laznih_mernih_mesta": int(false_rows["subject_id"].nunique()) if len(false_rows) else 0,
            "prosecno_poverenje": round(float(hypotheses["confidence"].mean()), 3)
                                  if not hypotheses.empty else 0.0,
        }

    @staticmethod
    def _outcomes(hypotheses: pd.DataFrame, faults, params: ReplayParams) -> pd.DataFrame:
        from evaluation.metrics import ACTION_GROUPS, action_group_of

        rows = []
        for fault in faults:
            expected = FAULT_TO_CAUSE[fault.fault]
            record = {"merno_mesto": fault.target_id, "kvar": fault.fault.label,
                      "ocekivano": expected.label, "mamac": fault.fault.is_benign,
                      "presuda": "—", "poverenje": 0.0, "kasnjenje_h": None,
                      "tacan_uzrok": False, "tacan_postupak": False}
            if not hypotheses.empty:
                subset = hypotheses[(hypotheses["subject_id"] == fault.target_id)
                                    & (hypotheses["ts"] >= fault.start_ts)
                                    & (hypotheses["confidence"] >= params.min_confidence)]
                exact = subset[subset["top_cause"] == expected.value]
                names = {c.value for c in ACTION_GROUPS.get(action_group_of(expected), set())}
                grouped = subset[subset["top_cause"].isin(names)]
                source = exact if not exact.empty else grouped
                if not source.empty:
                    first = source.sort_values("ts").iloc[0]
                    record.update({
                        "presuda": CauseType.parse(first["top_cause"]).label,
                        "poverenje": round(float(first["confidence"]), 3),
                        "kasnjenje_h": round((first["ts"] - fault.start_ts).total_seconds() / 3600, 1),
                        "tacan_uzrok": not exact.empty,
                        "tacan_postupak": True,
                    })
                elif not subset.empty:
                    best = subset.sort_values("confidence", ascending=False).iloc[0]
                    record.update({"presuda": CauseType.parse(best["top_cause"]).label,
                                   "poverenje": round(float(best["confidence"]), 3)})
            rows.append(record)
        return pd.DataFrame(rows)

    # -- poredjenje rezima ----------------------------------------------------

    def compare_modes(self, run_id: str) -> pd.DataFrame:
        """
        Kljucno poredjenje projekta: arbitraza naspram osam nezavisnih detektora.

        Isti podaci, isti dokazi, iste pouzdanosti — jedina razlika je da li se
        dokazi kombinuju ili svaki sam dize alarm.
        """
        variants = [
            ReplayParams(**{**self.default_params.__dict__, "mode": ARBITRATION}),
            ReplayParams(**{**self.default_params.__dict__, "mode": ARBITRATION,
                            "use_action_group": False}),
            ReplayParams(**{**self.default_params.__dict__, "mode": INDEPENDENT}),
        ]
        return pd.DataFrame([self.run(run_id, v).summary for v in variants])

    def mode_curve(self, run_id: str,
                   thresholds: Iterable[float] = (0.20, 0.25, 0.30, 0.35, 0.40,
                                                  0.45, 0.50, 0.55, 0.60, 0.65)) -> pd.DataFrame:
        """
        Kriva kompromisa za oba rezima.

        Poredjenje u jednoj tacki nije posteno: nezavisni rezim daje nize
        poverenje (masa se ne kombinuje), pa pri istom pragu prijavljuje manje
        svega — i kvarova i laznih uzbuna. Zato se oba rezima prolaze kroz ceo
        opseg pragova. Rezim koji pri istom broju laznih uzbuna hvata vise
        kvarova je bolji, bez obzira na izbor radne tacke.
        """
        rows = []
        for mode in (ARBITRATION, INDEPENDENT):
            # dokazi se ucitavaju jednom po rezimu, pragovi se primenjuju naknadno
            params = ReplayParams(**{**self.default_params.__dict__, "mode": mode})
            result = self.run(run_id, params)
            faults = self.store.faults.for_run(run_id)
            for threshold in thresholds:
                scoped = ReplayParams(**{**params.__dict__, "min_confidence": threshold})
                summary = self._score(result.hypotheses, faults, scoped)
                rows.append({
                    "rezim": "arbitraza" if mode == ARBITRATION else "nezavisni detektori",
                    "prag": threshold,
                    "tacan_uzrok": summary["tacan_uzrok"],
                    "tacan_postupak": summary["tacan_postupak"],
                    "od_ukupno": summary["kvarova"],
                    "laznih_mernih_mesta": summary["laznih_mernih_mesta"],
                    "laznih_presuda": summary["laznih_presuda"],
                    "prosecno_kasnjenje_h": summary["prosecno_kasnjenje_h"],
                })
        return pd.DataFrame(rows)

    def detector_ablation(self, run_id: str) -> pd.DataFrame:
        """Sta se gubi kada se svaki detektor redom iskljuci."""
        rows = [dict(self.run(run_id, self.default_params).summary, iskljucen="—")]
        for detector in DetectorId:
            params = ReplayParams(**{**self.default_params.__dict__,
                                     "disabled": {detector.value}})
            rows.append(dict(self.run(run_id, params).summary, iskljucen=detector.label))
        frame = pd.DataFrame(rows)
        base = frame.iloc[0]
        frame["gubitak_tacnosti"] = (base["tacan_postupak"] - frame["tacan_postupak"]).astype(int)
        return frame[["iskljucen", "tacan_uzrok", "tacan_postupak", "gubitak_tacnosti",
                      "laznih_mernih_mesta", "prosecno_kasnjenje_h", "presuda_ukupno"]]
