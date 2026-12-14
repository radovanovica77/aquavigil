"""Poredjenje: tacnost kroz pokretanja i osetljivost na prag."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from dashboard.components.ui import (
    empty_state,
    get_settings,
    get_store,
    load_evaluation,
    page_setup,
    require_run,
)

page_setup("Poredjenje", "📐")
run = require_run()
st.title("Poredjenje i tacnost")

store = get_store()
from evaluation import RunComparator  # noqa: E402

comparator = RunComparator(store, get_settings())

tab_overview, tab_current, tab_sweep, tab_delta = st.tabs(
    ["Sva pokretanja", "Tekuce pokretanje", "Osetljivost na prag", "Razlika dva pokretanja"])

with tab_overview:
    st.caption("Isto seme daje isti niz dogadjaja, pa se razlika u rezultatu moze pripisati "
               "samo promeni podesavanja, a ne slucajnosti.")
    with st.spinner("Racunanje pokazatelja..."):
        overview = comparator.overview(limit=25)
    if overview.empty:
        empty_state("Nema pokretanja u bazi.")
    st.dataframe(overview, hide_index=True, use_container_width=True)

    if len(overview) > 1 and "tacnost_postupka_%" in overview:
        plot = overview.dropna(subset=["tacnost_postupka_%"])
        if not plot.empty:
            figure = px.bar(plot, x="scenario", y=["tacnost_uzroka_%", "tacnost_postupka_%"],
                            barmode="group", labels={"value": "%", "variable": ""})
            figure.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10))
            st.plotly_chart(figure, use_container_width=True)

with tab_current:
    evaluation = load_evaluation(run.run_id)
    st.markdown(f"### {evaluation['headline']}")

    st.subheader("Ishod po kvaru")
    st.dataframe(evaluation["outcomes"], hide_index=True, use_container_width=True)

    columns = st.columns(2)
    with columns[0]:
        st.subheader("Po uzroku")
        st.dataframe(evaluation["per_cause"], hide_index=True, use_container_width=True)
    with columns[1]:
        st.subheader("Lazni alarmi")
        false_alarms = evaluation["false_alarms"]
        if false_alarms is None or false_alarms.empty:
            st.success("Nijedan lazan alarm.")
        else:
            st.dataframe(false_alarms, hide_index=True, use_container_width=True)

    confusion = evaluation["confusion"]
    if confusion is not None and not confusion.empty:
        st.subheader("Matrica konfuzije")
        figure = px.imshow(confusion, text_auto=True, aspect="auto",
                           color_continuous_scale="Blues",
                           labels=dict(x="presuda", y="stvarno", color="slucajeva"))
        figure.update_layout(height=360, margin=dict(l=10, r=10, t=10, b=10))
        st.plotly_chart(figure, use_container_width=True)

    with st.expander("Svi pokazatelji"):
        st.json(evaluation["summary"])

with tab_sweep:
    st.caption("Prag se pomera nad vec donetim presudama, bez ponovnog pokretanja simulacije. "
               "Nizi prag hvata vise kvarova, ali podize broj laznih presuda.")
    with st.spinner("Racunanje..."):
        sweep = comparator.threshold_sweep(run.run_id)
    if sweep.empty:
        st.info("Nema presuda za analizu praga.")
    else:
        figure = go.Figure()
        figure.add_scatter(x=sweep["prag"], y=sweep["tacan_uzrok"], name="tacan uzrok",
                           mode="lines+markers", line=dict(color="#1b6ca8"))
        figure.add_scatter(x=sweep["prag"], y=sweep["tacan_postupak"], name="tacan postupak",
                           mode="lines+markers", line=dict(color="#43a047"))
        figure.add_scatter(x=sweep["prag"], y=sweep["laznih_mernih_mesta"],
                           name="mernih mesta sa laznom presudom", mode="lines+markers",
                           line=dict(color="#c62828", dash="dash"), yaxis="y2")
        figure.update_layout(
            height=400, margin=dict(l=10, r=10, t=10, b=10),
            xaxis_title="prag poverenja",
            yaxis=dict(title="prepoznatih kvarova"),
            yaxis2=dict(title="laznih", overlaying="y", side="right"),
            legend=dict(orientation="h", y=-0.2))
        st.plotly_chart(figure, use_container_width=True)
        st.dataframe(sweep, hide_index=True, use_container_width=True)

        current = get_settings().get("fusion.min_confidence_for_alarm", 0.40)
        st.info(f"Trenutni prag u `config/settings.yaml`: **{current}**. "
                f"Kriva pokazuje sta bi se dobilo drugim izborom.")

with tab_delta:
    runs = store.runs.list_all(limit=30)
    if len(runs) < 2:
        st.info("Potrebna su bar dva pokretanja za poredjenje.")
    else:
        labels = {r.run_id: f"{r.scenario} · {r.label or '—'} · {r.run_id[-6:]}" for r in runs}
        columns = st.columns(2)
        base = columns[0].selectbox("Osnovno", list(labels), format_func=labels.get, index=1)
        other = columns[1].selectbox("Novo", list(labels), format_func=labels.get, index=0)
        if base != other:
            with st.spinner("Racunanje razlike..."):
                delta = comparator.delta(base, other)
            if delta.empty:
                st.info("Nema zajednickih pokazatelja.")
            else:
                st.dataframe(delta, hide_index=True, use_container_width=True,
                             column_config={"smer": st.column_config.TextColumn("smer")})
                st.caption("Kod kasnjenja, laznih alarma i gubitka vode manja vrednost je bolja.")
