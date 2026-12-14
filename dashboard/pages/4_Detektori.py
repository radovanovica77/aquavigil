"""Detektori: sta je koji od osam modula prijavio."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard.components.ui import (
    empty_state,
    load_evidence,
    load_faults,
    metrics_row,
    page_setup,
    parse_json_column,
    require_run,
    subset_label,
)

page_setup("Detektori", "🔎")
run = require_run()
st.title("Osam detektora")
st.caption("Nijedan detektor ne donosi presudu. Svaki raspodeljuje masu uverenja po "
           "skupovima mogucih uzroka i iskreno prijavljuje sta ne zna.")

evidence = load_evidence(run.run_id)
if evidence.empty:
    empty_state("Nema dokaza u ovom pokretanju.",
                "python run.py simulate 11_kombinovani --fresh")

DESCRIPTIONS = {
    "d1_leak_burst": "D1 — Curenje i pucanje: nocni minimum protoka i nagli skokovi",
    "d2_theft_tamper": "D2 — Kradja i manipulacija: magnet, obrnut tok, nagli pad potrosnje",
    "d3_zone_balance": "D3 — Zonski bilans: razlika ulaza u zonu i zbira brojila",
    "d4_forecast_billing": "D4 — Prognoza i obracun: odstupanje dnevne potrosnje od ocekivane",
    "d5_energy": "D5 — Energija: stanje baterije i cutanje uredjaja",
    "d6_water_quality": "D6 — Kvalitet vode: mutnoca, temperatura, povratni tok",
    "d7_meter_health": "D7 — Ispravnost brojila: zamrznuto stanje i drift kalibracije",
    "d8_pressure": "D8 — Pritisak: granice usluge, udari, prostor za optimizaciju",
}

faults = load_faults(run.run_id)
targets = set(faults["target_id"]) if not faults.empty else set()

metrics_row([
    ("Dokaza ukupno", f"{len(evidence):,}".replace(",", "."), None),
    ("Aktivnih detektora", evidence["detector"].nunique(), "od 8"),
    ("Praceno subjekata", evidence["subject_id"].nunique(), None),
    ("Prosecna jacina", f"{evidence['strength'].mean():.2f}", None),
])

st.divider()
left, right = st.columns([2, 3])

with left:
    st.subheader("Aktivnost po detektoru")
    activity = (evidence.groupby("detector")
                .agg(dokaza=("evidence_id", "count"),
                     prosecna_jacina=("strength", "mean"),
                     najjaci=("strength", "max"),
                     subjekata=("subject_id", "nunique"))
                .round(3).reset_index())
    activity["opis"] = activity["detector"].map(DESCRIPTIONS)
    figure = px.bar(activity.sort_values("dokaza"), x="dokaza", y="detector",
                    orientation="h", text="dokaza",
                    labels={"dokaza": "broj dokaza", "detector": ""})
    figure.update_layout(height=330, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(figure, use_container_width=True)
    st.dataframe(activity[["detector", "dokaza", "prosecna_jacina", "subjekata"]],
                 hide_index=True, use_container_width=True)

with right:
    st.subheader("Dokazi kroz vreme")
    plot = evidence.copy()
    plot["na_meti_kvara"] = plot["subject_id"].isin(targets)
    figure = px.scatter(plot, x="ts", y="detector", color="na_meti_kvara",
                        size="strength", size_max=12, hover_name="subject_id",
                        hover_data={"note": True, "strength": ":.2f", "na_meti_kvara": False},
                        color_discrete_map={True: "#c62828", False: "#90a4ae"},
                        labels={"ts": "", "detector": "", "na_meti_kvara": "kvar ubacen"})
    figure.update_layout(height=430, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(figure, use_container_width=True)
    st.caption("Crveno: dokaz o mernom mestu na kome je scenario zaista ubacio kvar. "
               "Sivo: dokaz o mernom mestu bez kvara.")

st.divider()
st.subheader("Pojedinacni nalazi")

columns = st.columns([2, 2, 1])
selected = columns[0].selectbox("Detektor", ["svi"] + sorted(evidence["detector"].unique().tolist()))
subject = columns[1].selectbox("Subjekt", ["svi"] + sorted(evidence["subject_id"].unique().tolist()))
min_strength = columns[2].slider("Najmanja jacina", 0.0, 1.0, 0.0, 0.05)

view = evidence.copy()
if selected != "svi":
    view = view[view["detector"] == selected]
    st.info(DESCRIPTIONS.get(selected, ""))
if subject != "svi":
    view = view[view["subject_id"] == subject]
view = view[view["strength"] >= min_strength]

if view.empty:
    st.warning("Nijedan dokaz ne odgovara izabranom.")
else:
    display = view[["ts", "detector", "subject_id", "strength", "note"]].copy()
    display["tvrdnja"] = view["masses"].map(
        lambda m: max(((k, v) for k, v in parse_json_column(m, {}).items()),
                      key=lambda kv: kv[1], default=("—", 0))[0]).map(subset_label)
    st.dataframe(display[["ts", "detector", "subject_id", "tvrdnja", "strength", "note"]].round(3),
                 hide_index=True, use_container_width=True, height=420)
    st.caption(f"Prikazano {len(view)} dokaza. Kolona **tvrdnja** je skup uzroka kome je "
               f"detektor dodelio najvecu masu — cesto vise od jednog, jer detektor "
               f"cesto ne moze da ih razluci.")

    with st.expander("Obelezja izabranog dokaza"):
        index = st.number_input("Redni broj reda", 0, max(0, len(view) - 1), 0)
        row = view.iloc[int(index)]
        st.write(f"**{row['detector']}** · {row['subject_id']} · {row['ts']:%d.%m.%Y %H:%M}")
        st.write(row["note"])
        st.json({"masse": {subset_label(k): round(v, 3)
                           for k, v in parse_json_column(row["masses"], {}).items()},
                 "obelezja": parse_json_column(row["features"], {})})
