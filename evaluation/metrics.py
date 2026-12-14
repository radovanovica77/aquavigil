"""
AquaVigil / evaluation / metrics.py

Merenje tacnosti sistema.

Ovaj modul poredi ono sto je scenario UBACIO (tabela injected_faults,
kojoj detektori nemaju pristup) sa onim sto je sistem ZAKLJUCIO (tabele
hypotheses i alarms). Odatle se racunaju pokazatelji kojima se projekat
brani:

  * tacnost po uzroku      — da li je pogodjen tacan uzrok
  * tacnost po postupku    — da li je pogodjena AKCIONA GRUPA; kada se
    zaglavljeno brojilo ne moze razluciti od manipulacije, operater u
    oba slucaja salje ekipu, pa je odluka ispravna iako uzrok nije
    jednoznacno utvrdjen
  * kasnjenje detekcije    — sati od pocetka kvara do prve tacne presude
  * lazni alarmi           — alarmi na mernim mestima bez ijednog kvara
  * mamci                  — dogadjaji koji lice na kvar (odmor, povecana
    potrosnja) i NE SMEJU da proizvedu alarm
  * matrica konfuzije      — sta je sistem rekao kada je stvarno bilo X
  * energija               — usteda javljanja u odnosu na fiksan raspored
  * voda                   — udeo vode koja se ne naplacuje po zoni

Sve se upisuje u tabelu evaluation_metrics, pa dashboard i izvestaji
citaju gotove brojeve.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pandas as pd

from core.enums import FAULT_TO_CAUSE, CauseType
from core.models import InjectedFault
from storage.repository import Store

# Akcione grupe: uzroci koji vode istom postupku operatera.
# Presuda unutar iste grupe se racuna kao ispravna odluka.
ACTION_GROUPS: dict[str, set[CauseType]] = {
    "izlazak_ekipe_krada": {CauseType.METER_TAMPERING, CauseType.ILLEGAL_CONNECTION,
                            CauseType.STUCK_METER},
    "izlazak_ekipe_voda": {CauseType.PIPE_BURST, CauseType.NETWORK_LEAK, CauseType.BACKFLOW},
    "obavestenje_korisniku": {CauseType.HOUSEHOLD_LEAK},
    "servis_uredjaja": {CauseType.BATTERY_FAILURE, CauseType.COMM_FAILURE,
                        CauseType.CALIBRATION_DRIFT},
    "bez_radnje": {CauseType.NORMAL, CauseType.VACATION},
    "mreza": {CauseType.PRESSURE_ANOMALY, CauseType.WATER_QUALITY},
}


def action_group_of(cause: CauseType) -> str:
    """Ime akcione grupe kojoj uzrok pripada."""
    for name, causes in ACTION_GROUPS.items():
        if cause in causes:
            return name
    return "nepoznato"


def same_action(a: CauseType, b: CauseType) -> bool:
    """Da li dva uzroka vode istom postupku operatera."""
    return action_group_of(a) == action_group_of(b) != "nepoznato"


@dataclass
class FaultOutcome:
    """Ishod za jedan ubaceni kvar."""

    target_id: str
    fault: str
    expected: CauseType
    predicted: CauseType | None = None
    confidence: float = 0.0
    delay_hours: float | None = None
    exact_hit: bool = False
    group_hit: bool = False
    alarmed: bool = False
    is_benign: bool = False
    note: str = ""

    def to_row(self) -> dict[str, Any]:
        return {
            "merno_mesto": self.target_id,
            "kvar": self.fault,
            "ocekivano": self.expected.label,
            "presuda": self.predicted.label if self.predicted else "—",
            "poverenje": round(self.confidence, 3),
            "kasnjenje_h": None if self.delay_hours is None else round(self.delay_hours, 1),
            "tacan_uzrok": self.exact_hit,
            "tacan_postupak": self.group_hit,
            "alarm": self.alarmed,
            "mamac": self.is_benign,
            "napomena": self.note,
        }


@dataclass
class EvaluationResult:
    run_id: str
    scenario: str = ""
    outcomes: list[FaultOutcome] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    confusion: pd.DataFrame | None = None
    per_cause: pd.DataFrame | None = None
    false_alarms: pd.DataFrame | None = None

    def outcomes_df(self) -> pd.DataFrame:
        return pd.DataFrame([o.to_row() for o in self.outcomes])

    def headline(self) -> str:
        s = self.summary
        return (f"{s.get('kvarova_ukupno', 0)} kvarova: "
                f"{s.get('tacan_uzrok', 0)} tacnih uzroka, "
                f"{s.get('tacan_postupak', 0)} tacnih postupaka, "
                f"{s.get('laznih_alarma', 0)} laznih alarma, "
                f"prosecno kasnjenje {s.get('prosecno_kasnjenje_h', '—')} h")


# Zadrzano radi saglasnosti sa ranijim imenom klase.
RunEvaluation = EvaluationResult


class Evaluator:
    """
    Primer:
        ev = Evaluator(store, settings)
        rezultat = ev.evaluate(run_id)
        print(rezultat.headline())
    """

    def __init__(self, store: Store, settings: Any = None) -> None:
        self.store = store
        cfg = settings.section("evaluation") if settings is not None else {}
        self.min_confidence = float(cfg.get("detection_confidence", 0.45))
        self.match_window = timedelta(hours=float(cfg.get("match_window_hours", 24)))
        self.count_benign_as_normal = bool(cfg.get("count_benign_as_normal", True))

    # -- glavni ulaz ---------------------------------------------------------

    def evaluate(self, run_id: str, persist: bool = True) -> EvaluationResult:
        run = self.store.runs.get(run_id)
        faults = self.store.faults.for_run(run_id)
        hypotheses = self._hypotheses(run_id)
        alarms = self.store.alarms.df(run_id)
        if not alarms.empty:
            alarms = alarms.copy()
            alarms["ts"] = pd.to_datetime(alarms["ts"])

        result = EvaluationResult(run_id=run_id, scenario=run.scenario if run else "")
        result.outcomes = [self._score_fault(f, hypotheses, alarms) for f in faults]
        result.confusion = self._confusion(result.outcomes)
        result.per_cause = self._per_cause(result.outcomes)
        result.false_alarms = self._false_alarms(alarms, faults)
        result.summary = self._summarize(run_id, result, hypotheses, alarms)

        if persist:
            self._persist(run_id, result)
        return result

    # -- pojedinacni kvar ----------------------------------------------------

    def _hypotheses(self, run_id: str) -> pd.DataFrame:
        df = self.store.hypotheses.timeline_df(run_id)
        if not df.empty:
            df = df.copy()
            df["ts"] = pd.to_datetime(df["ts"])
        return df

    def _score_fault(self, fault: InjectedFault, hypotheses: pd.DataFrame,
                     alarms: pd.DataFrame) -> FaultOutcome:
        expected = FAULT_TO_CAUSE[fault.fault]
        outcome = FaultOutcome(target_id=fault.target_id, fault=fault.fault.label,
                               expected=expected, is_benign=fault.fault.is_benign)

        if hypotheses.empty:
            outcome.note = "nema nijedne presude"
            return self._finish_benign(outcome, fault, alarms)

        window_end = (fault.end_ts or hypotheses["ts"].max()) + self.match_window
        subset = hypotheses[(hypotheses["subject_id"] == fault.target_id)
                            & (hypotheses["ts"] >= fault.start_ts)
                            & (hypotheses["ts"] <= window_end)]
        if subset.empty:
            outcome.note = "nijedna presuda o ovom mernom mestu u prozoru kvara"
            return self._finish_benign(outcome, fault, alarms)

        # tacan uzrok: prva presuda koja ga pogadja sa dovoljnim poverenjem
        exact = subset[(subset["top_cause"] == expected.value)
                       & (subset["confidence"] >= self.min_confidence)]
        if not exact.empty:
            first = exact.iloc[0]
            outcome.exact_hit = outcome.group_hit = True
            outcome.predicted = expected
            outcome.confidence = float(first["confidence"])
            outcome.delay_hours = (first["ts"] - fault.start_ts).total_seconds() / 3600.0
        else:
            group = {c.value for c in ACTION_GROUPS.get(action_group_of(expected), set())}
            grouped = subset[(subset["top_cause"].isin(group))
                             & (subset["confidence"] >= self.min_confidence)]
            best = subset.sort_values("confidence", ascending=False).iloc[0]
            outcome.predicted = CauseType.parse(best["top_cause"])
            outcome.confidence = float(best["confidence"])
            if not grouped.empty:
                first = grouped.iloc[0]
                outcome.group_hit = True
                outcome.predicted = CauseType.parse(first["top_cause"])
                outcome.confidence = float(first["confidence"])
                outcome.delay_hours = (first["ts"] - fault.start_ts).total_seconds() / 3600.0
                outcome.note = "uzrok nije jednoznacno utvrdjen, ali je postupak ispravan"
            else:
                outcome.note = f"najbolja presuda: {outcome.predicted.label} ({outcome.confidence:.0%})"

        return self._finish_benign(outcome, fault, alarms)

    def _finish_benign(self, outcome: FaultOutcome, fault: InjectedFault,
                       alarms: pd.DataFrame) -> FaultOutcome:
        """Alarm i posebno pravilo za mamce: uspeh je ODSUSTVO alarma."""
        if not alarms.empty:
            window_end = (fault.end_ts or alarms["ts"].max()) + self.match_window
            hit = alarms[(alarms["subject_id"] == fault.target_id)
                         & (alarms["ts"] >= fault.start_ts)
                         & (alarms["ts"] <= window_end)]
            outcome.alarmed = not hit.empty

        if outcome.is_benign and self.count_benign_as_normal:
            quiet = not outcome.alarmed
            outcome.exact_hit = outcome.exact_hit or quiet
            outcome.group_hit = outcome.group_hit or quiet
            if quiet:
                outcome.note = "mamac ispravno nije proizveo alarm"
        return outcome

    # -- zbirni pokazatelji --------------------------------------------------

    def _confusion(self, outcomes: list[FaultOutcome]) -> pd.DataFrame:
        rows = [{"stvarno": o.expected.label,
                 "presuda": o.predicted.label if o.predicted else "bez presude"}
                for o in outcomes]
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        return pd.crosstab(df["stvarno"], df["presuda"])

    def _per_cause(self, outcomes: list[FaultOutcome]) -> pd.DataFrame:
        rows = []
        for cause in sorted({o.expected for o in outcomes}, key=lambda c: c.value):
            group = [o for o in outcomes if o.expected == cause]
            delays = [o.delay_hours for o in group if o.delay_hours is not None]
            rows.append({
                "uzrok": cause.label,
                "slucajeva": len(group),
                "tacan_uzrok": sum(o.exact_hit for o in group),
                "tacan_postupak": sum(o.group_hit for o in group),
                "prosecno_kasnjenje_h": round(sum(delays) / len(delays), 1) if delays else None,
                "najbrze_h": round(min(delays), 1) if delays else None,
            })
        return pd.DataFrame(rows)

    def _false_alarms(self, alarms: pd.DataFrame, faults: list[InjectedFault]) -> pd.DataFrame:
        if alarms.empty:
            return pd.DataFrame()
        targets = {f.target_id for f in faults if not f.fault.is_benign}
        false = alarms[~alarms["subject_id"].isin(targets)]
        if false.empty:
            return pd.DataFrame()
        return (false.groupby(["subject_id", "cause"]).size()
                .reset_index(name="alarma").sort_values("alarma", ascending=False))

    def _summarize(self, run_id: str, result: EvaluationResult,
                   hypotheses: pd.DataFrame, alarms: pd.DataFrame) -> dict[str, Any]:
        outcomes = result.outcomes
        real = [o for o in outcomes if not o.is_benign]
        delays = [o.delay_hours for o in outcomes if o.delay_hours is not None]
        false_count = (int(result.false_alarms["alarma"].sum())
                       if result.false_alarms is not None and not result.false_alarms.empty else 0)
        total = len(outcomes)

        summary: dict[str, Any] = {
            "kvarova_ukupno": total,
            "stvarnih_kvarova": len(real),
            "mamaca": total - len(real),
            "tacan_uzrok": sum(o.exact_hit for o in outcomes),
            "tacan_postupak": sum(o.group_hit for o in outcomes),
            "tacnost_uzroka_%": round(100.0 * sum(o.exact_hit for o in outcomes) / total, 1) if total else 0.0,
            "tacnost_postupka_%": round(100.0 * sum(o.group_hit for o in outcomes) / total, 1) if total else 0.0,
            "prosecno_kasnjenje_h": round(sum(delays) / len(delays), 1) if delays else None,
            "najduze_kasnjenje_h": round(max(delays), 1) if delays else None,
            "alarma_ukupno": 0 if alarms.empty else len(alarms),
            "laznih_alarma": false_count,
            "presuda_ukupno": 0 if hypotheses.empty else len(hypotheses),
            "prosecan_sukob": round(float(hypotheses["conflict"].mean()), 3) if not hypotheses.empty else 0.0,
            "prosecno_poverenje": round(float(hypotheses["confidence"].mean()), 3) if not hypotheses.empty else 0.0,
        }
        summary.update(self.energy_metrics(run_id))
        summary.update(self.water_metrics(run_id))
        return summary

    # -- energija i voda -----------------------------------------------------

    def energy_metrics(self, run_id: str) -> dict[str, Any]:
        """
        Usteda baterije iz zapisa o rezimima uredjaja.

        Fiksan raspored bi znacio da svaki uredjaj stalno radi u uobicajenom
        rezimu (javljanje na 360 minuta). Poredi se broj javljanja koji bi
        tada nastao sa stvarnim brojem javljanja.
        """
        df = self.store.states.battery_df(run_id)
        if df.empty:
            return {}
        df = df.copy()
        df["ts"] = pd.to_datetime(df["ts"])
        df = df.sort_values(["meter_id", "ts"])
        df["trajanje_h"] = (df.groupby("meter_id")["ts"].shift(-1) - df["ts"]).dt.total_seconds() / 3600.0
        df["trajanje_h"] = df["trajanje_h"].fillna(1.0).clip(lower=0.0, upper=24.0)
        df["javljanja"] = df["trajanje_h"] * 60.0 / df["report_interval_min"].clip(lower=1)

        adaptive = float(df["javljanja"].sum())
        fixed = float((df["trajanje_h"] * 60.0 / 360.0).sum())
        battery = df.groupby("meter_id")["battery_pct"].last()

        return {
            "javljanja_adaptivno": round(adaptive),
            "javljanja_fiksno": round(fixed),
            "usteda_javljanja_%": round(100.0 * (fixed - adaptive) / fixed, 1) if fixed else 0.0,
            "baterija_min_%": round(float(battery.min()), 1),
            "baterija_prosek_%": round(float(battery.mean()), 1),
            "uredjaja_ispod_25_%": int((battery < 25).sum()),
        }

    def water_metrics(self, run_id: str) -> dict[str, Any]:
        """Voda koja se ne naplacuje (NRW) po zoni i ukupno."""
        df = self.store.zones.balance_df(run_id)
        if df.empty:
            return {}
        by_zone = df.groupby("zone_id")[["inlet_m3", "billed_m3", "loss_m3"]].sum()
        inlet = float(by_zone["inlet_m3"].sum())
        loss = float(by_zone["loss_m3"].sum())
        out: dict[str, Any] = {
            "ulaz_m3": round(inlet, 1),
            "obracunato_m3": round(float(by_zone["billed_m3"].sum()), 1),
            "gubitak_m3": round(loss, 1),
            "nrw_%": round(100.0 * loss / inlet, 2) if inlet else 0.0,
        }
        for zone_id, row in by_zone.iterrows():
            if row["inlet_m3"] > 0:
                out[f"nrw_{zone_id}_%"] = round(100.0 * row["loss_m3"] / row["inlet_m3"], 2)
        return out

    # -- upis ----------------------------------------------------------------

    def _persist(self, run_id: str, result: EvaluationResult) -> None:
        numeric = {k: v for k, v in result.summary.items()
                   if isinstance(v, (int, float)) and not isinstance(v, bool)}
        self.store.metrics.save_many(run_id, numeric, scope="run")

        if result.per_cause is not None and not result.per_cause.empty:
            for row in result.per_cause.to_dict("records"):
                if row["slucajeva"]:
                    self.store.metrics.save(run_id, "tacnost_postupka_%",
                                            100.0 * row["tacan_postupak"] / row["slucajeva"],
                                            scope=row["uzrok"], detail=row)

        self.store.metrics.save(run_id, "detalji", 0.0, scope="outcomes",
                                detail={"stavke": [o.to_row() for o in result.outcomes]})


def evaluate_run(run_id: str, store: Store | None = None, settings: Any = None,
                 persist: bool = True) -> EvaluationResult:
    """Ocena jednog pokretanja u jednom pozivu."""
    from config.loader import Settings
    from storage.repository import Store as _Store
    store = store or _Store()
    settings = settings or Settings.load()
    return Evaluator(store, settings).evaluate(run_id, persist=persist)
