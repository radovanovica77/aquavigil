"""Potrosaci: detaljan pogled na jedno merno mesto."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st

from dashboard.components.ui import (
    cause_label,
    get_store,
    empty_state,
    load_evidence,
    load_faults,
    load_hypotheses,
    load_meters,
    load_readings,
    metrics_row,
    page_setup,
    require_run,
)

@st.cache_data(show_spinner=False)
def load_twin_profile(run_id: str, meter_id: str) -> pd.DataFrame:
    """Ocekivana potrosnja po satu, onako kako ju je blizanac naucio."""
    return get_store().db.df(
        "SELECT hour, weekend, expected_liters_h, std_liters_h FROM twin_profile "
        "WHERE run_id = ? AND meter_id = ? ORDER BY weekend, hour", (run_id, meter_id))


@st.cache_data(show_spinner=False)
def load_twin_state(run_id: str, meter_id: str) -> dict:
    row = get_store().db.query_one(
        "SELECT * FROM twin_state WHERE run_id = ? AND meter_id = ?", (run_id, meter_id))
    return dict(row) if row else {}


page_setup("Potrosaci", "🚰")
run = require_run()
st.title("Potrosaci")

meters = load_meters()
if meters.empty:
    empty_state("Nema mernih mesta u bazi.")

zone = st.sidebar.selectbox("Zona", ["sve"] + sorted(meters["zone_id"].unique().tolist()))
pool = meters if zone == "sve" else meters[meters["zone_id"] == zone]
meter_id = st.sidebar.selectbox("Merno mesto", pool["meter_id"].tolist())

info = meters[meters["meter_id"] == meter_id].iloc[0]
readings = load_readings(run.run_id, meter_id)
if readings.empty:
    empty_state(f"Nema ocitavanja za {meter_id}.")

faults = load_faults(run.run_id)
own_faults = faults[faults["target_id"] == meter_id] if not faults.empty else pd.DataFrame()
profile = load_twin_profile(run.run_id, meter_id)
twin_state = load_twin_state(run.run_id, meter_id)

st.subheader(f"{meter_id} — {info.get('zone_name', '')}")
st.caption(f"{info.get('address', '')} · tip: {info.get('kind', '')} · "
           f"veza: {info.get('link', '')} · ventil: {'da' if info.get('has_valve') else 'ne'}")

days = max(1, (readings["ts"].max() - readings["ts"].min()).days)
total = readings["interval_liters"].sum()
night = readings[readings["ts"].dt.hour.between(2, 3)]

expected_daily = twin_state.get("expected_daily_l")
night_base = twin_state.get("night_baseline_lph")

metrics_row([
    ("Ukupno potroseno", f"{total/1000:.1f} m³", None),
    ("Prosecno dnevno", f"{total/days:.0f} l",
     f"blizanac ocekuje {expected_daily:.0f} l" if expected_daily else None),
    ("Nocni minimum", f"{night['flow_lph'].min():.1f} l/h" if not night.empty else "—",
     f"uobicajeno {night_base:.1f} l/h" if night_base is not None else "protok u 02–04h"),
    ("Baterija na kraju", f"{readings['battery_pct'].iloc[-1]:.0f}%", None),
    ("Ocitavanja", f"{len(readings):,}".replace(",", "."), None),
])

if twin_state:
    st.caption(f"**Digitalni blizanac** je ovo merno mesto ucio {twin_state.get('days_learned', 0)} "
               f"dana i posle toga se zamrzava — postaje merilo za sve kasnije procene. "
               f"Ocekivani pritisak {twin_state.get('pressure_bar', 0):.2f} bar, "
               f"odnos registrovano/ocekivano u periodu ucenja "
               f"{twin_state.get('reference_ratio', 1):.2f}.")

if not own_faults.empty:
    st.warning("**Ubaceni kvarovi na ovom mernom mestu** (prava istina, nedostupna detektorima):")
    st.dataframe(own_faults[["fault", "start_ts", "end_ts", "magnitude", "description"]],
                 hide_index=True, use_container_width=True)

tab_flow, tab_night, tab_sensors, tab_findings = st.tabs(
    ["Protok i potrosnja", "Nocni protok", "Senzori i uredjaj", "Nalazi sistema"])

with tab_flow:
    resolution = st.radio("Razlucivost", ["po koraku", "po satu", "po danu"],
                          horizontal=True, index=1)
    data = readings.set_index("ts")
    if resolution == "po satu":
        series = data["interval_liters"].resample("1h").sum().reset_index()
    elif resolution == "po danu":
        series = data["interval_liters"].resample("1D").sum().reset_index()
    else:
        series = readings[["ts", "interval_liters"]]

    figure = px.bar(series, x="ts", y="interval_liters",
                    labels={"ts": "", "interval_liters": "litara"})
    figure.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), bargap=0.05)

    # ocekivana potrosnja iz blizanca — mera prema kojoj detektori sude
    if not profile.empty and resolution in ("po satu", "po danu"):
        lookup = {(int(r["hour"]), int(r["weekend"])): float(r["expected_liters_h"])
                  for _, r in profile.iterrows()}
        if resolution == "po satu":
            expected = [lookup.get((t.hour, 1 if t.weekday() >= 5 else 0), 0.0)
                        for t in series["ts"]]
        else:
            daily_work = sum(v for (h, w), v in lookup.items() if w == 0)
            daily_free = sum(v for (h, w), v in lookup.items() if w == 1)
            expected = [daily_free if t.weekday() >= 5 else daily_work for t in series["ts"]]
        figure.add_scatter(x=series["ts"], y=expected, mode="lines", name="ocekivano (blizanac)",
                           line=dict(color="#ef6c00", width=2, dash="dot"))
        figure.update_layout(legend=dict(orientation="h", y=1.12))
    for _, fault in own_faults.iterrows():
        figure.add_vline(x=fault["start_ts"], line_dash="dot", line_color="#c62828",
                         annotation_text=fault["fault"], annotation_position="top left")
    st.plotly_chart(figure, use_container_width=True)
    if not profile.empty and resolution != "po koraku":
        st.caption("Narandzasta isprekidana linija je **ocekivana potrosnja iz digitalnog "
                   "blizanca** — profil koji je sistem naucio iz prvih deset dana i potom "
                   "zamrznuo. Detektori ne gledaju apsolutne brojeve, nego odstupanje od ove "
                   "linije; zato isti pragovi rade i za stan i za fabriku.")

    st.plotly_chart(px.line(readings, x="ts", y="volume_m3",
                            labels={"ts": "", "volume_m3": "stanje brojila (m³)"})
                    .update_layout(height=240, margin=dict(l=10, r=10, t=10, b=10)),
                    use_container_width=True)
    st.caption("Ravna linija na stanju brojila znaci da mehanizam ne registruje protok.")

with tab_night:
    st.markdown("Minimalni protok u prozoru **02–04h**. Legitimna potrosnja domacinstva "
                "tada pada na nulu, pa svaki stalan protok ukazuje na curenje.")
    night_daily = (readings[readings["ts"].dt.hour.between(2, 3)]
                   .assign(dan=lambda d: d["ts"].dt.date)
                   .groupby("dan")["flow_lph"].agg(["min", "mean"]).reset_index())
    if night_daily.empty:
        st.info("Nema nocnih ocitavanja.")
    else:
        figure = go.Figure()
        figure.add_bar(x=night_daily["dan"], y=night_daily["min"], name="minimum",
                       marker_color="#1b6ca8")
        figure.add_scatter(x=night_daily["dan"], y=night_daily["mean"], name="prosek",
                           mode="lines+markers", line=dict(color="#ef6c00"))
        if night_base is not None:
            figure.add_hline(y=night_base, line_dash="dash", line_color="#ef6c00",
                             annotation_text=f"osnova blizanca {night_base:.1f} l/h")
            limit = max(8.0, night_base + max(4.0, 2 * float(twin_state.get("night_std_lph", 0))))
            figure.add_hline(y=limit, line_dash="dot", line_color="#c62828",
                             annotation_text=f"prag curenja {limit:.1f} l/h")
        else:
            figure.add_hline(y=8, line_dash="dot", line_color="#c62828",
                             annotation_text="prag curenja 8 l/h")
        figure.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10),
                             yaxis_title="l/h", xaxis_title="")
        st.plotly_chart(figure, use_container_width=True)
        st.caption("Prag nije unapred zadat broj: racuna se iz **naucene osnove ovog brojila** "
                   "i njene rasprsenosti. Domacinstvo sa vrtnim crevom ima drugaciju osnovu "
                   "od stana, pa i drugaciji prag.")

    if not profile.empty:
        with st.expander("Naucen profil potrosnje po satu"):
            pivot = profile.pivot(index="hour", columns="weekend", values="expected_liters_h")
            pivot.columns = ["radni dan" if c == 0 else "vikend" for c in pivot.columns]
            st.plotly_chart(px.line(pivot, labels={"value": "litara na sat", "hour": "sat u danu"})
                            .update_layout(height=280, margin=dict(l=10, r=10, t=10, b=10)),
                            use_container_width=True)
            st.caption("Ovo je model na osnovu koga sistem sudi. Dva jutarnja i vecernja vrha "
                       "kod domacinstva, ravna linija kod industrije.")

with tab_sensors:
    figure = make_subplots(rows=3, cols=1, shared_xaxes=True,
                           subplot_titles=("Pritisak (bar)", "Temperatura (°C)", "Baterija (%)"))
    figure.add_scatter(x=readings["ts"], y=readings["pressure_bar"], name="pritisak",
                       line=dict(color="#1565c0"), row=1, col=1)
    if twin_state.get("pressure_bar"):
        figure.add_hline(y=twin_state["pressure_bar"], line_dash="dot", line_color="#ef6c00",
                         row=1, col=1)
    figure.add_scatter(x=readings["ts"], y=readings["temperature_c"], name="temperatura",
                       line=dict(color="#2e7d32"), row=2, col=1)
    figure.add_scatter(x=readings["ts"], y=readings["battery_pct"], name="baterija",
                       line=dict(color="#5d4037"), row=3, col=1)
    figure.update_layout(height=560, showlegend=False, margin=dict(l=10, r=10, t=40, b=10))
    st.plotly_chart(figure, use_container_width=True)

    flags = readings[(readings["reverse_flow"] == 1) | (readings["magnet_detected"] == 1)]
    if not flags.empty:
        st.error(f"Zabelezeno {len(flags)} ocitavanja sa signalom senzora "
                 f"(obrnut tok ili magnet).")
        st.dataframe(flags[["ts", "flow_lph", "reverse_flow", "magnet_detected",
                            "turbidity_ntu", "temperature_c"]].head(25),
                     hide_index=True, use_container_width=True)

with tab_findings:
    evidence = load_evidence(run.run_id)
    own_evidence = evidence[evidence["subject_id"] == meter_id] if not evidence.empty else pd.DataFrame()
    hypotheses = load_hypotheses(run.run_id)
    own_hypotheses = hypotheses[hypotheses["subject_id"] == meter_id] if not hypotheses.empty else pd.DataFrame()

    st.markdown(f"**Presude** ({len(own_hypotheses)})")
    if own_hypotheses.empty:
        st.info("Sistem nije doneo nijednu presudu o ovom mernom mestu.")
    else:
        view = own_hypotheses[["ts", "top_cause", "confidence", "conflict", "margin"]].copy()
        view["uzrok"] = view["top_cause"].map(cause_label)
        st.dataframe(view[["ts", "uzrok", "confidence", "conflict", "margin"]].round(3),
                     hide_index=True, use_container_width=True, height=240)

    st.markdown(f"**Dokazi** ({len(own_evidence)})")
    if own_evidence.empty:
        st.info("Nijedan detektor nije nista prijavio.")
    else:
        st.dataframe(own_evidence[["ts", "detector", "strength", "note"]].round(3),
                     hide_index=True, use_container_width=True, height=280)
    st.caption("Rastavljenu presudu sa doprinosom svakog dokaza vidi na stranici "
               "**Arbitraza uzroka**.")
