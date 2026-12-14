"""Mapa mreze: merna mesta, zone, rizik i alarmi."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import streamlit as st

from dashboard.components.ui import (
    MODE_COLOR,
    SEVERITY_COLOR,
    cause_label,
    get_store,
    empty_state,
    load_alarms,
    load_balance,
    load_meters,
    load_states,
    page_setup,
    require_run,
)

@st.cache_data(show_spinner=False)
def load_device_timeline(run_id: str) -> pd.DataFrame:
    """Puno stanje uredjaja kroz vreme, ukljucujuci procenjeni rizik."""
    df = get_store().db.df(
        "SELECT ts, meter_id, mode, risk_score, battery_pct, valve_state, "
        "report_interval_min FROM device_state WHERE run_id = ? ORDER BY ts", (run_id,))
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


page_setup("Mapa mreze", "🗺️")
run = require_run()
st.title("Mapa mreze")

meters = load_meters()
if meters.empty:
    empty_state("Nema mernih mesta u bazi.", "python run.py simulate 11_kombinovani --fresh")

alarms = load_alarms(run.run_id)
timeline = load_device_timeline(run.run_id)
balance = load_balance(run.run_id)

# -- vremenski klizac: stanje mreze u izabranom trenutku
moment = None
if not timeline.empty:
    stamps = sorted(timeline["ts"].unique())
    st.markdown("### Stanje mreze kroz vreme")
    st.caption("Pomeranjem klizaca vidi se **povratna sprega u radu**: uredjaji oko mesta kvara "
               "prelaze u pojacan nadzor i javljaju se cesce, a kada se stanje smiri vracaju se "
               "u stedljivi rezim. To je jedini deo sistema koji se ne vidi iz brojeva.")
    live = st.checkbox("Prikazi zavrsno stanje (bez klizaca)", value=True)
    if not live:
        index = st.slider("Trenutak", 0, len(stamps) - 1, len(stamps) - 1,
                          format="", label_visibility="collapsed")
        moment = pd.Timestamp(stamps[int(index)])
        st.info(f"Prikazano stanje na dan **{moment:%d.%m.%Y u %H:%M}**")

if timeline.empty:
    last_state = pd.DataFrame()
elif moment is None:
    last_state = timeline.sort_values("ts").groupby("meter_id").last().reset_index()
else:
    upto = timeline[timeline["ts"] <= moment]
    last_state = (upto.sort_values("ts").groupby("meter_id").last().reset_index()
                  if not upto.empty else pd.DataFrame())

data = meters.merge(last_state, on="meter_id", how="left") if not last_state.empty else meters.copy()
for column, default in (("battery_pct", 100.0), ("mode", "normal"), ("risk_score", 0.0),
                        ("valve_state", "open")):
    if column not in data:
        data[column] = default
    else:
        data[column] = data[column].fillna(default)

# alarm koji je vazio u izabranom trenutku
alarm_by_meter = {}
if not alarms.empty:
    active = alarms if moment is None else alarms[alarms["ts"] <= moment]
    for _, row in active.sort_values("ts").iterrows():
        alarm_by_meter[row["subject_id"]] = row
data["alarm"] = data["meter_id"].map(lambda m: alarm_by_meter.get(m, {}).get("cause") if m in alarm_by_meter else None)
data["severity"] = data["meter_id"].map(lambda m: alarm_by_meter.get(m, {}).get("severity") if m in alarm_by_meter else None)

left, right = st.columns([3, 1])

with right:
    st.subheader("Prikaz")
    coloring = st.radio("Boja tacke",
                        ["Alarm", "Rezim javljanja", "Procenjeni rizik", "Baterija", "Tip potrosaca"])
    zones = ["sve"] + sorted(data["zone_id"].dropna().unique().tolist())
    zone_filter = st.selectbox("Zona", zones)
    show_lines = st.checkbox("Prikazi vezu sa ulazom u zonu", value=True)

if zone_filter != "sve":
    data = data[data["zone_id"] == zone_filter]

KIND_COLOR = {"household": "#1b6ca8", "apartment": "#3f8fc4", "building_main": "#0d47a1",
              "commercial": "#00897b", "industrial": "#5d4037", "public": "#6a1b9a",
              "zone_inlet": "#c62828"}


def point_color(row: pd.Series) -> str:
    if coloring == "Alarm":
        return SEVERITY_COLOR.get(row["severity"], "#43a047") if row["alarm"] else "#43a047"
    if coloring == "Baterija":
        value = row.get("battery_pct", 100) or 100
        return "#c62828" if value < 10 else ("#ef6c00" if value < 25 else
                                             ("#f9a825" if value < 50 else "#43a047"))
    if coloring == "Rezim javljanja":
        return MODE_COLOR.get(row.get("mode", "normal"), "#1b6ca8")
    if coloring == "Procenjeni rizik":
        risk = float(row.get("risk_score", 0) or 0)
        return ("#43a047" if risk < 0.15 else "#1b6ca8" if risk < 0.40
                else "#f9a825" if risk < 0.70 else "#c62828")
    return KIND_COLOR.get(row.get("kind", ""), "#607d8b")


with left:
    try:
        import folium
        from streamlit_folium import st_folium

        center = [data["latitude"].mean(), data["longitude"].mean()]
        fmap = folium.Map(location=center, zoom_start=15, tiles="OpenStreetMap")

        inlets = {r["zone_id"]: (r["latitude"], r["longitude"])
                  for _, r in data[data["kind"] == "zone_inlet"].iterrows()}

        for _, row in data.iterrows():
            is_inlet = row["kind"] == "zone_inlet"
            popup = (f"<b>{row['meter_id']}</b><br>{row.get('address','')}<br>"
                     f"tip: {row.get('kind','')}<br>zona: {row.get('zone_id','')}<br>"
                     f"baterija: {row.get('battery_pct', 100):.0f}%<br>"
                     f"rezim: {row.get('mode','—')}<br>"
                     f"rizik: {float(row.get('risk_score', 0) or 0):.2f}<br>"
                     f"ventil: {row.get('valve_state','—')}")
            if row["alarm"]:
                popup += f"<br><b style='color:#c62828'>{cause_label(row['alarm'])}</b>"

            if show_lines and not is_inlet and row["zone_id"] in inlets:
                folium.PolyLine([inlets[row["zone_id"]], (row["latitude"], row["longitude"])],
                                color="#b0bec5", weight=1, opacity=0.5).add_to(fmap)

            folium.CircleMarker(
                location=(row["latitude"], row["longitude"]),
                radius=10 if is_inlet else (7 if row["alarm"] else 5),
                color="#263238" if is_inlet else point_color(row),
                weight=2 if is_inlet else 1,
                fill=True, fill_color=point_color(row), fill_opacity=0.85,
                popup=folium.Popup(popup, max_width=260),
                tooltip=row["meter_id"],
            ).add_to(fmap)

        st_folium(fmap, height=560, use_container_width=True, returned_objects=[])
    except Exception as exc:  # noqa: BLE001
        st.warning(f"Mapa nije prikazana ({exc}). Prikaz kao raspored tacaka:")
        import plotly.express as px
        figure = px.scatter(data, x="longitude", y="latitude", color="zone_id",
                            hover_name="meter_id", size_max=12)
        figure.update_layout(height=520)
        st.plotly_chart(figure, use_container_width=True)

st.divider()
columns = st.columns(5)
columns[0].metric("Mernih mesta", len(data))
columns[1].metric("Sa alarmom", int(data["alarm"].notna().sum()))
columns[2].metric("Pod pojacanim nadzorom",
                  int(data["mode"].isin(["vigilant", "alert"]).sum()))
columns[3].metric("U stedljivom rezimu", int((data["mode"] == "eco").sum()))
columns[4].metric("Zatvorenih ventila", int((data["valve_state"] == "closed").sum()))

if not timeline.empty:
    st.subheader("Koliko je uredjaja bilo pod pojacanim nadzorom")
    counts = (timeline.assign(pojacan=timeline["mode"].isin(["vigilant", "alert"]))
              .groupby("ts")["pojacan"].sum().reset_index())
    import plotly.express as px
    figure = px.area(counts, x="ts", y="pojacan",
                     labels={"ts": "", "pojacan": "uredjaja"})
    figure.update_traces(line_color="#ef6c00", fillcolor="rgba(239,108,0,0.18)")
    if moment is not None:
        figure.add_vline(x=moment, line_dash="dot", line_color="#263238")
    figure.update_layout(height=220, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(figure, use_container_width=True)
    st.caption("Vrhovi se poklapaju sa dogadjajima u mrezi. Izmedju njih sistem se povlaci u "
               "stedljivi rad — tu nastaje usteda baterije.")

if not balance.empty:
    st.subheader("Stanje zona")
    totals = balance.groupby("zone_id")[["inlet_m3", "billed_m3", "loss_m3"]].sum().round(1)
    totals["gubitak_%"] = (100 * totals["loss_m3"] / totals["inlet_m3"].clip(lower=1e-6)).round(2)
    totals["prosecan_pritisak_bar"] = balance.groupby("zone_id")["avg_pressure_bar"].mean().round(2)
    totals["najnizi_pritisak_bar"] = balance.groupby("zone_id")["min_pressure_bar"].min().round(2)
    st.dataframe(totals.reset_index(), hide_index=True, use_container_width=True)

with st.expander("Spisak mernih mesta"):
    st.dataframe(data[["meter_id", "zone_id", "kind", "address", "battery_pct",
                       "mode", "risk_score", "valve_state", "alarm"]],
                 hide_index=True, use_container_width=True)
