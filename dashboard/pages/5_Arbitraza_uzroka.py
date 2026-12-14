"""
Arbitraza uzroka — srce sistema.

Rastavlja jednu presudu: koji su dokazi ucestvovali, kolika im je bila
tezina, koliko je svaki doprineo i sta je iskljuceno.
"""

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
    cause_color,
    cause_label,
    empty_state,
    load_evidence,
    load_faults,
    load_hypotheses,
    page_setup,
    parse_json_column,
    require_run,
    subset_label,
)

page_setup("Arbitraza uzroka", "⚖️")
run = require_run()
st.title("Arbitraza uzroka")
st.caption("Osam detektora daje dokaze; ovde se oni kombinuju po teoriji Dempster–Shafera "
           "u jednu presudu — sa objasnjenjem koji je dokaz presudio i sta je iskljuceno.")

hypotheses = load_hypotheses(run.run_id)
if hypotheses.empty:
    empty_state("Nema presuda u ovom pokretanju.",
                "python run.py simulate 11_kombinovani --fresh")

evidence = load_evidence(run.run_id)
faults = load_faults(run.run_id)
targets = set(faults["target_id"]) if not faults.empty else set()

# -- izbor presude ----------------------------------------------------------
columns = st.columns([2, 2, 2])
only_events = columns[0].checkbox("Samo odstupanja (bez urednog stanja)", value=True)
pool = hypotheses[hypotheses["top_cause"] != "normal"] if only_events else hypotheses

only_faults = columns[1].checkbox("Samo merna mesta sa ubacenim kvarom", value=False)
if only_faults and targets:
    pool = pool[pool["subject_id"].isin(targets)]

if pool.empty:
    st.info("Nema presuda po zadatom filteru.")
    st.stop()

subjects = sorted(pool["subject_id"].unique().tolist())
subject = columns[2].selectbox("Subjekt", subjects)
subject_pool = pool[pool["subject_id"] == subject].sort_values("ts")

labels = [f"{r.ts:%d.%m. %H:%M} · {cause_label(r.top_cause)} ({r.confidence:.0%})"
          for r in subject_pool.itertuples()]
choice = st.select_slider("Presuda", options=list(range(len(labels))),
                          value=len(labels) - 1, format_func=lambda i: labels[i])
row = subject_pool.iloc[int(choice)]

ranking = parse_json_column(row["ranking"], [])
explanation = parse_json_column(row["explanation"], [])
evidence_ids = parse_json_column(row["evidence_ids"], [])

# -- presuda ----------------------------------------------------------------
st.divider()
top = ranking[0] if ranking else {"label": "—", "pignistic": 0, "belief": 0, "plausibility": 0}
color = cause_color(row["top_cause"])

head_left, head_right = st.columns([3, 2])
with head_left:
    st.markdown(
        f'<div style="background:{color}15;border-left:6px solid {color};'
        f'border-radius:8px;padding:16px 20px">'
        f'<div style="font-size:13px;color:#5a6672;text-transform:uppercase;'
        f'letter-spacing:.6px">Presuda · {subject} · {row["ts"]:%d.%m.%Y %H:%M}</div>'
        f'<div style="font-size:28px;font-weight:700;color:{color}">'
        f'{cause_label(row["top_cause"])}</div>'
        f'<div style="font-size:15px;color:#41505e">poverenje '
        f'<b>{row["confidence"]:.0%}</b> · raspon uverenja '
        f'{top.get("belief",0):.0%}–{top.get("plausibility",0):.0%} · '
        f'sukob detektora {row["conflict"]:.0%}</div></div>',
        unsafe_allow_html=True)

with head_right:
    if subject in targets and not faults.empty:
        true_faults = faults[faults["target_id"] == subject]
        st.markdown("**Stvarno ubaceno u ovom scenariju:**")
        for _, f in true_faults.iterrows():
            st.markdown(f"- `{f['fault']}` od {f['start_ts']:%d.%m. %H:%M}"
                        + (f" do {f['end_ts']:%d.%m. %H:%M}" if pd.notna(f["end_ts"]) else ""))
        st.caption("Prava istina iz tabele injected_faults — detektori joj nemaju pristup.")
    else:
        st.success("Na ovom mernom mestu nije ubacen nijedan kvar.")

# -- objasnjenje ------------------------------------------------------------
st.subheader("Obrazlozenje")
for line in explanation:
    if line.startswith("Iskljuceno"):
        st.markdown(f"🚫 {line}")
    elif line.startswith("Presuda je tesna") or line.startswith("Detektori se ne slazu"):
        st.warning(line)
    elif line.startswith("Ne moze se razluciti"):
        st.info(line)
    elif line.startswith("Presuda:"):
        st.markdown(f"**{line}**")
    else:
        st.markdown(f"✔️ {line}")

# -- rangiranje i dokazi ----------------------------------------------------
st.divider()
left, right = st.columns([2, 3])

with left:
    st.subheader("Rangirani uzroci")
    if ranking:
        rank_df = pd.DataFrame(ranking)
        figure = go.Figure()
        figure.add_bar(x=rank_df["pignistic"], y=rank_df["label"], orientation="h",
                       marker_color=[cause_color(c) for c in rank_df["cause"]],
                       name="verovatnoca odluke")
        figure.add_scatter(x=rank_df["plausibility"], y=rank_df["label"], mode="markers",
                           marker=dict(symbol="line-ns", size=14, line=dict(width=2, color="#455a64")),
                           name="gornja granica")
        figure.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10),
                             yaxis=dict(autorange="reversed"), xaxis_title="",
                             legend=dict(orientation="h", y=-0.2))
        st.plotly_chart(figure, use_container_width=True)
        st.caption("Stubic je **pignisticka verovatnoca** — vrednost kojom se odlucuje. "
                   "Crta je **gornja granica**: koliko bi uzrok mogao da bude tacan da "
                   "sve nepoznato ide njemu u prilog.")
        st.dataframe(rank_df[["label", "belief", "plausibility", "pignistic"]]
                     .rename(columns={"label": "uzrok", "belief": "uverenje",
                                      "plausibility": "moguce", "pignistic": "odluka"}).round(3),
                     hide_index=True, use_container_width=True)

with right:
    st.subheader("Dokazi koji su ucestvovali")
    used = evidence[evidence["evidence_id"].isin(evidence_ids)] if not evidence.empty else pd.DataFrame()
    if used.empty:
        st.info("Presuda je doneta bez dokaza (vracanje u uredno stanje).")
    else:
        for _, item in used.sort_values("strength", ascending=False).iterrows():
            masses = parse_json_column(item["masses"], {})
            claim = max(masses.items(), key=lambda kv: kv[1], default=("—", 0))
            age = (row["ts"] - item["ts"]).total_seconds() / 3600.0
            st.markdown(
                f'<div class="av-kutija">'
                f'<b>{item["detector"]}</b> '
                f'<span style="color:#7a8894">· jacina {item["strength"]:.2f} · '
                f'{"upravo" if age < 1 else f"pre {age:.0f} h"}</span>'
                f'<div class="av-nalaz">{item["note"]}</div>'
                f'<div class="av-nalaz" style="color:#1b6ca8">tvrdi: '
                f'{subset_label(claim[0])} — masa {claim[1]:.2f}</div></div>',
                unsafe_allow_html=True)
            with st.expander(f"Obelezja · {item['detector']}", expanded=False):
                st.json(parse_json_column(item["features"], {}))

# -- tok presuda ------------------------------------------------------------
st.divider()
st.subheader(f"Kako se presuda menjala kroz vreme — {subject}")
series = hypotheses[hypotheses["subject_id"] == subject].copy()
series["uzrok"] = series["top_cause"].map(cause_label)
figure = px.scatter(series, x="ts", y="confidence", color="top_cause",
                    color_discrete_map=CAUSE_COLOR, hover_data={"uzrok": True, "top_cause": False},
                    labels={"ts": "", "confidence": "poverenje"})
figure.add_scatter(x=series["ts"], y=series["confidence"], mode="lines",
                   line=dict(color="#cfd8dc", width=1), showlegend=False)
figure.add_vline(x=row["ts"], line_dash="dot", line_color="#263238")
if subject in targets and not faults.empty:
    for _, f in faults[faults["target_id"] == subject].iterrows():
        figure.add_vrect(x0=f["start_ts"], x1=f["end_ts"] if pd.notna(f["end_ts"]) else series["ts"].max(),
                         fillcolor="#c62828", opacity=0.08, line_width=0,
                         annotation_text=f["fault"], annotation_position="top left")
figure.update_layout(height=330, margin=dict(l=10, r=10, t=10, b=10), legend_title_text="uzrok")
st.plotly_chart(figure, use_container_width=True)
st.caption("Osencena oblast je period u kome je kvar zaista bio aktivan.")
