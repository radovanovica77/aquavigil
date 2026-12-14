"""
Sta ako — ponovna analiza vec prikupljenih dokaza.

Dokazi su u bazi, pa se presuda moze izracunati iznova sa drugim
parametrima za par sekundi, bez ponovnog pokretanja simulacije. Odatle
i najvazniji dokaz projekta: poredjenje arbitraze sa osam nezavisnih
detektora nad potpuno istim podacima.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from core.enums import DetectorId
from dashboard.components.ui import (
    empty_state,
    get_settings,
    get_store,
    page_setup,
    require_run,
)

page_setup("Sta ako", "🧪")
run = require_run()
st.title("Sta ako")
st.caption("Presuda se racuna iznova nad istim dokazima. Nista se ne upisuje u bazu, pa se "
           "parametri mogu menjati koliko god puta.")

store = get_store()
settings = get_settings()
from fusion import ARBITRATION, INDEPENDENT, Reanalyzer, ReplayParams  # noqa: E402

analyzer = Reanalyzer(store, settings)
evidence_count = store.db.scalar("SELECT COUNT(*) FROM evidence WHERE run_id = ?", (run.run_id,))
if not evidence_count:
    empty_state("Ovo pokretanje nema dokaza.", "python run.py simulate 11_kombinovani --fresh")

tab_modes, tab_ablation, tab_custom = st.tabs(
    ["Arbitraza naspram nezavisnih detektora", "Koliko vredi koji detektor", "Sopstvena podesavanja"])

# ---------------------------------------------------------------------------
with tab_modes:
    st.markdown("""
Ceo sistem pociva na tvrdnji da **kombinovanje dokaza vredi vise od osam nezavisnih
pravila**. Ovde se ta tvrdnja meri: isti podaci, isti dokazi, iste pouzdanosti
detektora — jedina razlika je da li se dokazi kombinuju ili svaki sam dize alarm.
""")
    if st.button("Izracunaj poredjenje", type="primary"):
        st.session_state["modes_done"] = True

    if st.session_state.get("modes_done"):
        with st.spinner("Ponovna analiza u oba rezima..."):
            comparison = analyzer.compare_modes(run.run_id)
            curve = analyzer.mode_curve(run.run_id)

        st.subheader("Pri istom pragu poverenja")
        view = comparison[["rezim", "tacan_uzrok", "tacan_postupak", "tacnost_postupka_%",
                           "laznih_mernih_mesta", "prosecno_kasnjenje_h", "prosecno_poverenje"]]
        st.dataframe(view, hide_index=True, use_container_width=True)

        st.subheader("Kriva kompromisa")
        st.caption("Poredjenje u jednoj tacki nije posteno: nezavisni rezim daje nize "
                   "poverenje, jer se masa ne kombinuje, pa pri istom pragu prijavljuje manje "
                   "svega — i kvarova i laznih uzbuna. Zato se oba rezima prolaze kroz ceo "
                   "opseg pragova. **Bolji je onaj koji pri istom broju laznih uzbuna hvata "
                   "vise kvarova**, bez obzira na izbor radne tacke.")

        figure = go.Figure()
        for mode, color in (("arbitraza", "#1b6ca8"), ("nezavisni detektori", "#c62828")):
            part = curve[curve["rezim"] == mode]
            figure.add_scatter(x=part["laznih_mernih_mesta"], y=part["tacan_postupak"],
                               mode="lines+markers+text", name=mode,
                               text=[f"{p:.2f}" for p in part["prag"]],
                               textposition="top center", textfont=dict(size=9),
                               line=dict(color=color, width=2), marker=dict(size=8))
        figure.update_layout(
            height=420, margin=dict(l=10, r=10, t=10, b=10),
            xaxis_title="mernih mesta sa laznom presudom",
            yaxis_title="prepoznatih kvarova (tacan postupak)",
            legend=dict(orientation="h", y=-0.18))
        st.plotly_chart(figure, use_container_width=True)
        st.caption("Brojevi uz tacke su prag poverenja. Kriva koja je **gore i levo** je bolja.")

        pivot = curve.pivot(index="prag", columns="rezim",
                            values=["tacan_postupak", "laznih_mernih_mesta"])
        pivot.columns = [f"{a} — {b}" for a, b in pivot.columns]
        st.dataframe(pivot.reset_index(), hide_index=True, use_container_width=True)

        best_arb = curve[curve["rezim"] == "arbitraza"]["tacan_postupak"].max()
        best_ind = curve[curve["rezim"] == "nezavisni detektori"]["tacan_postupak"].max()
        total = int(curve["od_ukupno"].iloc[0])
        st.info(f"**Najbolji ishod:** arbitraza {best_arb}/{total}, "
                f"nezavisni detektori {best_ind}/{total}. Razlika nastaje na slucajevima u "
                f"kojima nijedan detektor sam ne zna odgovor — zaglavljeno brojilo naspram "
                f"odsustva, obilazni vod, povratni tok naspram okrenutog brojila.")

# ---------------------------------------------------------------------------
with tab_ablation:
    st.markdown("Svaki detektor se redom **iskljucuje** i presuda se racuna bez njega. "
                "Gubitak tacnosti pokazuje koliko taj detektor stvarno nosi.")
    if st.button("Izracunaj doprinos detektora"):
        st.session_state["ablation_done"] = True

    if st.session_state.get("ablation_done"):
        with st.spinner("Devet ponovnih analiza..."):
            ablation = analyzer.detector_ablation(run.run_id)
        st.dataframe(ablation, hide_index=True, use_container_width=True)

        plot = ablation[ablation["iskljucen"] != "—"].sort_values("gubitak_tacnosti")
        figure = px.bar(plot, x="gubitak_tacnosti", y="iskljucen", orientation="h",
                        text="gubitak_tacnosti", color="gubitak_tacnosti",
                        color_continuous_scale="Reds",
                        labels={"gubitak_tacnosti": "izgubljeno prepoznatih kvarova",
                                "iskljucen": ""})
        figure.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10),
                             coloraxis_showscale=False)
        st.plotly_chart(figure, use_container_width=True)
        st.caption("Detektor sa najvecim gubitkom je nezamenljiv. Detektor sa nulom nije "
                   "nekoristan — njegov doprinos je u ovom scenariju pokrio neko drugi, "
                   "ili njegovi kvarovi u ovom scenariju nisu ni ubaceni.")

# ---------------------------------------------------------------------------
with tab_custom:
    st.markdown("Promeni parametre i vidi kako se presuda menja. Podrazumevane vrednosti su "
                "one iz `config/settings.yaml`.")

    base = analyzer.default_params
    left, right = st.columns(2)

    with left:
        mode = st.radio("Rezim", [ARBITRATION, INDEPENDENT],
                        format_func=lambda m: "arbitraza (kombinovanje dokaza)"
                        if m == ARBITRATION else "nezavisni detektori (bez kombinovanja)")
        threshold = st.slider("Prag poverenja za prepoznavanje", 0.10, 0.80,
                              float(base.min_confidence), 0.05)
        window = st.slider("Prozor dokaza (sati)", 2.0, 48.0, float(base.window_hours), 1.0)
        half_life = st.slider("Poluvreme opadanja dokaza (sati)", 0.5, 24.0,
                              float(base.half_life_hours), 0.5)
        use_group = st.checkbox("Koristi akcionu grupu", value=True,
                                help="Kada se dva uzroka ne mogu razluciti, a traze isti "
                                     "postupak, poverenje se racuna za njihovu uniju.")

    with right:
        st.markdown("**Pouzdanost detektora**")
        reliability = {}
        disabled = set()
        for detector in DetectorId:
            columns = st.columns([3, 1])
            value = columns[0].slider(detector.label, 0.0, 1.0,
                                      float(base.reliability.get(detector.value, 0.75)), 0.05,
                                      key=f"rel_{detector.value}", label_visibility="visible")
            off = columns[1].checkbox("iskljuci", key=f"off_{detector.value}")
            reliability[detector.value] = value
            if off:
                disabled.add(detector.value)

    if st.button("Preracunaj presude", type="primary"):
        params = ReplayParams(mode=mode, window_hours=window, half_life_hours=half_life,
                              reliability=reliability, disabled=disabled,
                              min_confidence=threshold,
                              conflict_threshold=base.conflict_threshold,
                              use_action_group=use_group)
        with st.spinner("Ponovna analiza..."):
            changed = analyzer.run(run.run_id, params)
            original = analyzer.run(run.run_id, ReplayParams(
                **{**base.__dict__, "min_confidence": threshold}))

        columns = st.columns(4)
        columns[0].metric("Tacan uzrok", changed.summary["tacan_uzrok"],
                          changed.summary["tacan_uzrok"] - original.summary["tacan_uzrok"])
        columns[1].metric("Tacan postupak", changed.summary["tacan_postupak"],
                          changed.summary["tacan_postupak"] - original.summary["tacan_postupak"])
        columns[2].metric("Laznih mernih mesta", changed.summary["laznih_mernih_mesta"],
                          changed.summary["laznih_mernih_mesta"] - original.summary["laznih_mernih_mesta"],
                          delta_color="inverse")
        columns[3].metric("Prosecno kasnjenje",
                          f"{changed.summary['prosecno_kasnjenje_h'] or 0:.1f} h", None)

        st.caption(f"Razlika je u odnosu na podrazumevana podesavanja pri istom pragu "
                   f"({threshold:.2f}).")

        st.subheader("Ishod po kvaru")
        merged = changed.outcomes.merge(
            original.outcomes[["merno_mesto", "presuda", "tacan_postupak"]],
            on="merno_mesto", how="left", suffixes=("", "_osnovno"))
        st.dataframe(merged, hide_index=True, use_container_width=True)

        with st.expander("Sve presude iz ove analize"):
            st.dataframe(changed.hypotheses.sort_values("ts"), hide_index=True,
                         use_container_width=True, height=380)
