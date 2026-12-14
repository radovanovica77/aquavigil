"""
AquaVigil / evaluation / comparator.py

Poredjenje vise pokretanja.

Jedno pokretanje pokazuje da sistem radi. Poredjenje pokazuje KOLIKO
dobro radi i sta se menja kada se promeni podesavanje — a to je razlika
izmedju demonstracije i merenja.

Tri upotrebe:

  * pregled svih pokretanja u bazi sa kljucnim pokazateljima
  * poredjenje istog scenarija pod razlicitim podesavanjima
    (na primer: sa ukljucenom i iskljucenom optimizacijom pritiska,
    ili sa razlicitim pragom poverenja za alarm)
  * osetljivost na prag: kako se tacnost i broj laznih alarma menjaju
    kada se pomera prag poverenja — klasican kompromis izmedju
    propustenih kvarova i laznih uzbuna

Ponovljivost je obezbedjena semenom scenarija: isto seme daje isti niz
dogadjaja, pa se razlika u rezultatu moze pripisati samo promeni
podesavanja, a ne slucajnosti.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

import pandas as pd

from core.enums import FAULT_TO_CAUSE
from storage.repository import Store

from .metrics import ACTION_GROUPS, Evaluator, action_group_of

# Pokazatelji koji se prikazuju u uporednoj tabeli, redom.
HEADLINE_METRICS = [
    "tacnost_uzroka_%", "tacnost_postupka_%", "prosecno_kasnjenje_h",
    "laznih_alarma", "alarma_ukupno", "usteda_javljanja_%",
    "nrw_%", "baterija_min_%", "prosecan_sukob",
]


@dataclass
class RunSummary:
    run_id: str
    scenario: str
    label: str
    metrics: dict[str, float]

    def row(self) -> dict[str, Any]:
        row = {"run_id": self.run_id[-8:], "scenario": self.scenario, "oznaka": self.label}
        row.update({m: self.metrics.get(m) for m in HEADLINE_METRICS})
        return row


class RunComparator:
    """
    Primer:
        cmp = RunComparator(store, settings)
        print(cmp.overview().to_string(index=False))
        print(cmp.compare(["run_a", "run_b"]).to_string(index=False))
    """

    def __init__(self, store: Store, settings: Any = None) -> None:
        self.store = store
        self.settings = settings
        self.evaluator = Evaluator(store, settings)

    # -- pregled -------------------------------------------------------------

    def summarize(self, run_id: str, reevaluate: bool = False) -> RunSummary:
        run = self.store.runs.get(run_id)
        metrics = {} if reevaluate else self._stored_metrics(run_id)
        if not metrics:
            metrics = {k: v for k, v in self.evaluator.evaluate(run_id).summary.items()
                       if isinstance(v, (int, float))}
        return RunSummary(run_id=run_id,
                          scenario=run.scenario if run else "",
                          label=run.label if run else "",
                          metrics=metrics)

    def _stored_metrics(self, run_id: str) -> dict[str, float]:
        df = self.store.metrics.df(run_id)
        if df.empty:
            return {}
        df = df[df["scope"] == "run"]
        return {row["metric"]: row["value"] for _, row in df.iterrows()}

    def overview(self, limit: int = 25, reevaluate: bool = False) -> pd.DataFrame:
        """Tabela svih pokretanja u bazi sa kljucnim pokazateljima."""
        rows = []
        for run in self.store.runs.list_all(limit=limit):
            try:
                rows.append(self.summarize(run.run_id, reevaluate).row())
            except Exception:  # noqa: BLE001 — neuspesno pokretanje ne sme da sruci pregled
                rows.append({"run_id": run.run_id[-8:], "scenario": run.scenario,
                             "oznaka": run.label})
        return pd.DataFrame(rows)

    # -- poredjenje ----------------------------------------------------------

    def compare(self, run_ids: Iterable[str], reevaluate: bool = False) -> pd.DataFrame:
        """Uporedna tabela zadatih pokretanja."""
        return pd.DataFrame([self.summarize(r, reevaluate).row() for r in run_ids])

    def compare_scenario(self, scenario: str, reevaluate: bool = False) -> pd.DataFrame:
        """Sva pokretanja istog scenarija — za poredjenje podesavanja."""
        runs = [r for r in self.store.runs.list_all(limit=100) if r.scenario == scenario]
        if not runs:
            return pd.DataFrame()
        return self.compare([r.run_id for r in runs], reevaluate)

    def delta(self, base_run: str, other_run: str) -> pd.DataFrame:
        """
        Razlika izmedju dva pokretanja, pokazatelj po pokazatelj.

        Pozitivna razlika ne znaci uvek poboljsanje: kod laznih alarma i
        kasnjenja manje je bolje, pa je smer naznacen.
        """
        lower_is_better = {"prosecno_kasnjenje_h", "najduze_kasnjenje_h", "laznih_alarma",
                           "nrw_%", "prosecan_sukob", "javljanja_adaptivno"}
        a = self.summarize(base_run).metrics
        b = self.summarize(other_run).metrics
        rows = []
        for key in sorted(set(a) | set(b)):
            va, vb = a.get(key), b.get(key)
            if va is None or vb is None:
                continue
            change = vb - va
            better = (change < 0) if key in lower_is_better else (change > 0)
            rows.append({"pokazatelj": key, "osnovno": round(va, 3), "novo": round(vb, 3),
                         "razlika": round(change, 3),
                         "smer": "bolje" if change and better else ("gore" if change else "isto")})
        return pd.DataFrame(rows)

    # -- osetljivost na prag -------------------------------------------------

    def threshold_sweep(self, run_id: str,
                        thresholds: Iterable[float] = (0.25, 0.30, 0.35, 0.40,
                                                       0.45, 0.50, 0.55, 0.60)) -> pd.DataFrame:
        """
        Kako se tacnost i lazne uzbune menjaju sa pragom poverenja.

        Ne pokrece simulaciju ponovo: presude vec postoje u bazi, menja se
        samo prag na kome se presuda prihvata. Rezultat je kriva kompromisa
        po kojoj se bira radna tacka sistema.
        """
        faults = self.store.faults.for_run(run_id)
        hypotheses = self.store.hypotheses.timeline_df(run_id)
        if hypotheses.empty or not faults:
            return pd.DataFrame()
        hypotheses = hypotheses.copy()
        hypotheses["ts"] = pd.to_datetime(hypotheses["ts"])
        targets = {f.target_id for f in faults if not f.fault.is_benign}

        rows = []
        for threshold in thresholds:
            hits = group_hits = 0
            delays: list[float] = []
            for fault in faults:
                expected = FAULT_TO_CAUSE[fault.fault]
                group = {c.value for c in ACTION_GROUPS.get(action_group_of(expected), set())}
                subset = hypotheses[(hypotheses["subject_id"] == fault.target_id)
                                    & (hypotheses["ts"] >= fault.start_ts)
                                    & (hypotheses["confidence"] >= threshold)]
                exact = subset[subset["top_cause"] == expected.value]
                if not exact.empty:
                    hits += 1
                    group_hits += 1
                    delays.append((exact.iloc[0]["ts"] - fault.start_ts).total_seconds() / 3600.0)
                elif not subset[subset["top_cause"].isin(group)].empty:
                    group_hits += 1

            # lazne uzbune: presude iznad praga o mernim mestima bez kvara,
            # koje nisu "uredno stanje"
            noise = hypotheses[(~hypotheses["subject_id"].isin(targets))
                               & (hypotheses["confidence"] >= threshold)
                               & (~hypotheses["top_cause"].isin(["normal", "vacation"]))]
            rows.append({
                "prag": threshold,
                "tacan_uzrok": hits,
                "tacan_postupak": group_hits,
                "od_ukupno": len(faults),
                "prosecno_kasnjenje_h": round(sum(delays) / len(delays), 1) if delays else None,
                "laznih_presuda": len(noise),
                "laznih_mernih_mesta": noise["subject_id"].nunique() if not noise.empty else 0,
            })
        return pd.DataFrame(rows)

    # -- razrada po detektorima ---------------------------------------------

    def detector_contribution(self, run_id: str) -> pd.DataFrame:
        """
        Koliko je koji detektor doprineo: broj dokaza, prosecna jacina i
        koliko je puta bio medju presudnima u objasnjenjima.
        """
        activity = self.store.evidence.activity_df(run_id)
        rows = self.store.db.query(
            "SELECT explanation FROM hypotheses WHERE run_id = ?", (run_id,))
        mentions: dict[str, int] = {}
        for row in rows:
            for line in json.loads(row["explanation"] or "[]"):
                if line.startswith("D") and "—" in line:
                    key = line.split("—")[0].strip()
                    mentions[key] = mentions.get(key, 0) + 1
        if activity.empty:
            return pd.DataFrame()
        activity = activity.copy()
        activity["presudan_u_objasnjenju"] = activity["detector"].map(
            lambda d: mentions.get(d.split("_")[0].upper(), 0))
        return activity.sort_values("dokaza", ascending=False)

    def alarm_timeline(self, run_id: str) -> pd.DataFrame:
        """Alarmi uporedo sa ubacenim kvarovima — za vizuelnu proveru."""
        alarms = self.store.alarms.df(run_id)
        faults = self.store.faults.df(run_id)
        if not alarms.empty:
            alarms = alarms.assign(vrsta="alarm").rename(columns={"subject_id": "meta"})
        if not faults.empty:
            faults = faults.assign(vrsta="kvar", ts=faults["start_ts"]).rename(
                columns={"target_id": "meta", "fault": "cause"})
        columns = ["ts", "meta", "cause", "vrsta"]
        parts = [df[columns] for df in (faults, alarms) if not df.empty]
        if not parts:
            return pd.DataFrame()
        return pd.concat(parts).sort_values("ts")
