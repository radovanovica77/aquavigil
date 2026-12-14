"""Pregled: stanje sistema na jednom ekranu."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from dashboard.components.ui import (
    CAUSE_COLOR,
    alarm_card,
    cause_label,
    load_alarms,
    load_balance,
    load_commands,
    load_evaluation,
    load_faults,
    load_hypotheses,
    metrics_row,
    page_setup,
    require_run,
)

page_setup("Pregled", "📊")
run = require_run()
st.title("Pregled")
st.caption(f"{run.scenario} · {run.label or '—'}")

evaluation = load_evaluation(run.run_id)
summary = evaluation["summary"]
alarms = load_alarms(run.run_id)
balance = load_balance(run.run_id)
hypotheses = load_hypotheses(run.run_id)
commands = load_commands(run.run_id)

metrics_row([
    ("Tacnost uzroka", f"{summary.get('tacnost_uzroka_%', 0)}%",
     f"{summary.get('tacan_uzrok', 0)}/{summary.get('kvarova_ukupno', 0)}"),
    ("Tacnost postupka", f"{summary.get('tacnost_postupka_%', 0)}%", None),
    ("Prosecno kasnjenje", f"{summary.get('prosecno_kasnjenje_h', '—')} h", None),
    ("Lazni alarmi", summary.get("laznih_alarma", 0), None),
    ("Gubitak vode", f"{summary.get('nrw_%', 0)}%", None),
    ("Usteda javljanja", f"{summary.get('usteda_javljanja_%', 0)}%", None),
])

st.divider()
left, right = st.columns([3, 2])

with left:
    st.subheader("Gubitak po zoni kroz vreme")
    if balance.empty:
        st.info("Nema podataka o bilansu zona.")
    else:
        daily = balance.copy()
        daily["dan"] = daily["ts"].dt.date
        grouped = daily.groupby(["dan", "zone_id"])[["inlet_m3", "loss_m3"]].sum().reset_index()
        grouped["gubitak_%"] = (100 * grouped["loss_m3"] / grouped["inlet_m3"].clip(lower=1e-6)).round(2)
        figure = px.line(grouped, x="dan", y="gubitak_%", color="zone_id",
                         markers=True, labels={"dan": "", "gubitak_%": "gubitak (%)",
                                               "zone_id": "zona"})
        figure.add_hline(y=15, line_dash="dot", line_color="#ef6c00",
                         annotation_text="upozorenje 15%")
        figure.update_layout(height=330, margin=dict(l=10, r=10, t=10, b=10))
        st.plotly_chart(figure, use_container_width=True)

    st.subheader("Presude kroz vreme")
    if hypotheses.empty:
        st.info("Nema presuda. Pokreni simulaciju sa punim sistemom: `python run.py simulate ...`")
    else:
        data = hypotheses[hypotheses["top_cause"] != "normal"].copy()
        if data.empty:
            st.success("Sistem nijednom nije odstupio od urednog stanja.")
        else:
            data["uzrok"] = data["top_cause"].map(cause_label)
            figure = px.scatter(data, x="ts", y="subject_id", color="top_cause",
                                size="confidence", size_max=13,
                                color_discrete_map=CAUSE_COLOR,
                                hover_data={"uzrok": True, "confidence": ":.2f", "top_cause": False},
                                labels={"ts": "", "subject_id": ""})
            figure.update_layout(height=420, margin=dict(l=10, r=10, t=10, b=10),
                                 legend_title_text="uzrok")
            st.plotly_chart(figure, use_container_width=True)

with right:
    st.subheader("Aktivni i noviji alarmi")
    if alarms.empty:
        st.success("Nema alarma u ovom pokretanju.")
    else:
        for _, row in alarms.sort_values("ts", ascending=False).head(10).iterrows():
            alarm_card(row)
        if len(alarms) > 10:
            st.caption(f"Prikazano 10 od {len(alarms)} alarma.")

    st.subheader("Izdate komande")
    if commands.empty:
        st.info("Nema komandi.")
    else:
        counts = commands.groupby("command").size().reset_index(name="broj")
        st.dataframe(counts, hide_index=True, use_container_width=True)

st.divider()
st.subheader("Ubaceni kvarovi naspram prepoznatih")
outcomes = evaluation["outcomes"]
if outcomes.empty:
    st.info("Scenario nije ubacio nijedan kvar (uredan rad).")
else:
    st.dataframe(outcomes, hide_index=True, use_container_width=True)
    st.caption("**Tacan postupak** znaci da je presuda iz iste akcione grupe: kada se "
               "zaglavljeno brojilo ne moze razluciti od manipulacije, operater u oba "
               "slucaja salje ekipu na teren, pa je odluka ispravna.")
