"""Energija: baterija, rezimi javljanja i usteda."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from dashboard.components.ui import (
    MODE_COLOR,
    empty_state,
    get_settings,
    load_evaluation,
    load_states,
    metrics_row,
    page_setup,
    require_run,
)

page_setup("Energija", "🔋")
run = require_run()
st.title("Upravljanje energijom")
st.caption("Javljanje je oko trideset puta skuplje od merenja. Zato uredjaj moze da meri "
           "cesto, a da salje retko — i zato sistem pomera raspored javljanja prema "
           "procenjenom riziku, a ne raspored merenja.")

states = load_states(run.run_id)
if states.empty:
    empty_state("Nema zapisa o stanju uredjaja.",
                "python run.py simulate 11_kombinovani --fresh")

summary = load_evaluation(run.run_id)["summary"]
settings = get_settings()
modes_cfg = settings.section("device_modes")

metrics_row([
    ("Javljanja — fiksni raspored", f"{summary.get('javljanja_fiksno', 0):,}".replace(",", "."), None),
    ("Javljanja — adaptivno", f"{summary.get('javljanja_adaptivno', 0):,}".replace(",", "."), None),
    ("Usteda", f"{summary.get('usteda_javljanja_%', 0)}%", "manje slanja"),
    ("Najniza baterija", f"{summary.get('baterija_min_%', 0)}%", None),
    ("Prosek baterije", f"{summary.get('baterija_prosek_%', 0)}%", None),
    ("Ispod 25%", summary.get("uredjaja_ispod_25_%", 0), "uredjaja"),
])

st.divider()
left, right = st.columns([3, 2])

with left:
    st.subheader("Praznjenje baterije")
    lowest = (states.sort_values("ts").groupby("meter_id")["battery_pct"]
              .last().sort_values().head(8).index.tolist())
    show_all = st.checkbox("Prikazi sve uredjaje", value=False)
    plot = states if show_all else states[states["meter_id"].isin(lowest)]
    figure = px.line(plot, x="ts", y="battery_pct", color="meter_id",
                     labels={"ts": "", "battery_pct": "baterija (%)", "meter_id": ""})
    figure.add_hline(y=25, line_dash="dot", line_color="#ef6c00", annotation_text="upozorenje 25%")
    figure.add_hline(y=10, line_dash="dot", line_color="#c62828", annotation_text="kriticno 10%")
    figure.update_layout(height=380, margin=dict(l=10, r=10, t=10, b=10),
                         showlegend=not show_all)
    st.plotly_chart(figure, use_container_width=True)
    if not show_all:
        st.caption("Prikazano osam uredjaja sa najnizom baterijom na kraju pokretanja.")

with right:
    st.subheader("Vreme provedeno po rezimu")
    hours = states.copy().sort_values(["meter_id", "ts"])
    hours["trajanje_h"] = (hours.groupby("meter_id")["ts"].shift(-1) - hours["ts"]).dt.total_seconds() / 3600
    hours["trajanje_h"] = hours["trajanje_h"].fillna(1.0).clip(0, 24)
    by_mode = hours.groupby("mode")["trajanje_h"].sum().reset_index()
    by_mode["udeo_%"] = (100 * by_mode["trajanje_h"] / by_mode["trajanje_h"].sum()).round(1)

    figure = px.pie(by_mode, values="trajanje_h", names="mode", hole=0.45,
                    color="mode", color_discrete_map=MODE_COLOR)
    figure.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(figure, use_container_width=True)

    table = by_mode.copy()
    table["javljanja_na_dan"] = table["mode"].map(
        lambda m: round(1440 / float(modes_cfg.get(m, {}).get("report_min", 360)), 1))
    st.dataframe(table[["mode", "udeo_%", "javljanja_na_dan"]], hide_index=True,
                 use_container_width=True)

st.divider()
st.subheader("Rezim javljanja kroz vreme")
st.caption("Uredjaj se prebacuje u visi rezim kada poraste procenjeni rizik, i vraca kada "
           "se stanje smiri. Baterija se trosi tamo gde sumnja postoji — i nigde drugde.")

order = ["sleep", "eco", "normal", "vigilant", "alert"]
timeline = states.copy()
timeline["nivo"] = timeline["mode"].map({m: i for i, m in enumerate(order)})
sample = timeline[timeline["meter_id"].isin(
    timeline.groupby("meter_id")["nivo"].nunique().sort_values(ascending=False).head(10).index)]

figure = px.scatter(sample, x="ts", y="meter_id", color="mode",
                    color_discrete_map=MODE_COLOR,
                    labels={"ts": "", "meter_id": "", "mode": "rezim"})
figure.update_traces(marker=dict(size=6, symbol="square"))
figure.update_layout(height=380, margin=dict(l=10, r=10, t=10, b=10))
st.plotly_chart(figure, use_container_width=True)
st.caption("Prikazano deset uredjaja koji su najcesce menjali rezim.")

st.divider()
st.subheader("Procena veka baterije")
last = states.sort_values("ts").groupby("meter_id").last().reset_index()
duration_days = max(1.0, (states["ts"].max() - states["ts"].min()).total_seconds() / 86400)
last["potroseno_%"] = 100 - last["battery_pct"]
last["dnevno_%"] = (last["potroseno_%"] / duration_days).round(3)
last["procena_godina"] = (last["battery_pct"] / last["dnevno_%"].clip(lower=1e-6) / 365).round(1)
view = last[["meter_id", "battery_pct", "mode", "dnevno_%", "procena_godina", "packets_sent"]]
st.dataframe(view.sort_values("battery_pct").round(2), hide_index=True,
             use_container_width=True, height=320)
st.caption("Procena je linearna ekstrapolacija tekuceg rezima. Uredjaj koji dugo stoji u "
           "pojacanom nadzoru ima znatno kraci vek — to je cena brze detekcije.")
