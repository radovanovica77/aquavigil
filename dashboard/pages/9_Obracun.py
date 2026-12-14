"""Obracun: potrosnja, projekcija racuna i odstupanja."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard.components.ui import (
    empty_state,
    get_settings,
    get_store,
    load_billing,
    load_meters,
    load_readings,
    metrics_row,
    page_setup,
    require_run,
)


@st.cache_data(show_spinner=False)
def load_tariff_map() -> pd.DataFrame:
    """
    Tarifa po mernom mestu.

    Pogled v_meter_directory ne nosi tarifu (namenjen je mapi i spisku), pa se
    ovde cita pravo iz tabele meters.
    """
    return get_store().db.df(
        "SELECT meter_id, tariff_id, nominal_flow_lph, household_size FROM meters")

page_setup("Obracun", "🧾")
run = require_run()
st.title("Obracun i projekcija")

billing = load_billing(run.run_id)
readings = load_readings(run.run_id)
meters = load_meters()
settings = get_settings()
tariffs = settings.get("billing.tariffs", {})
vat = float(settings.get("billing.vat_pct", 10.0))

if readings.empty:
    empty_state("Nema ocitavanja.", "python run.py simulate 11_kombinovani --fresh")

consumption = (readings.groupby("meter_id")["interval_liters"].sum() / 1000.0).reset_index()
consumption.columns = ["meter_id", "potroseno_m3"]
consumption = consumption.merge(meters[["meter_id", "zone_id", "kind", "address"]],
                                on="meter_id", how="left")
consumption = consumption.merge(load_tariff_map()[["meter_id", "tariff_id"]],
                                on="meter_id", how="left")
consumption["tariff_id"] = consumption["tariff_id"].fillna("T1")
consumption = consumption[consumption["kind"] != "zone_inlet"]

days = max(1.0, (readings["ts"].max() - readings["ts"].min()).total_seconds() / 86400)
consumption["dnevno_l"] = (consumption["potroseno_m3"] * 1000 / days).round(0)
consumption["mesecno_m3"] = (consumption["potroseno_m3"] / days * 30).round(2)


def amount(row: pd.Series) -> float:
    tariff = tariffs.get(row["tariff_id"]) or {"price_per_m3": 0, "fixed_monthly": 0}
    return round((row["mesecno_m3"] * float(tariff["price_per_m3"])
                  + float(tariff["fixed_monthly"])) * (1 + vat / 100), 2)


consumption["racun_rsd"] = consumption.apply(amount, axis=1)

metrics_row([
    ("Mernih mesta", len(consumption), None),
    ("Ukupno potroseno", f"{consumption['potroseno_m3'].sum():.1f} m³", f"{days:.0f} dana"),
    ("Projekcija mesecno", f"{consumption['mesecno_m3'].sum():.1f} m³", None),
    ("Ukupna naplata", f"{consumption['racun_rsd'].sum():,.0f} RSD".replace(",", "."), None),
    ("Prosecan racun", f"{consumption['racun_rsd'].mean():,.0f} RSD".replace(",", "."), None),
])

st.divider()
left, right = st.columns([3, 2])

with left:
    st.subheader("Potrosnja po mernom mestu")
    top = consumption.sort_values("potroseno_m3", ascending=False).head(20)
    figure = px.bar(top, x="potroseno_m3", y="meter_id", orientation="h", color="kind",
                    labels={"potroseno_m3": "m³", "meter_id": "", "kind": "tip"})
    figure.update_layout(height=520, margin=dict(l=10, r=10, t=10, b=10),
                         yaxis=dict(autorange="reversed"))
    st.plotly_chart(figure, use_container_width=True)

with right:
    st.subheader("Po tipu potrosaca")
    by_kind = consumption.groupby("kind").agg(
        mernih_mesta=("meter_id", "count"),
        ukupno_m3=("potroseno_m3", "sum"),
        prosek_dnevno_l=("dnevno_l", "mean"),
        naplata_rsd=("racun_rsd", "sum")).round(1).reset_index()
    st.dataframe(by_kind, hide_index=True, use_container_width=True)

    st.subheader("Po zoni")
    by_zone = consumption.groupby("zone_id").agg(
        mernih_mesta=("meter_id", "count"),
        ukupno_m3=("potroseno_m3", "sum"),
        naplata_rsd=("racun_rsd", "sum")).round(1).reset_index()
    st.dataframe(by_zone, hide_index=True, use_container_width=True)

    st.subheader("Tarife")
    st.dataframe(pd.DataFrame([
        {"tarifa": key, "naziv": value.get("name"), "cena_m3": value.get("price_per_m3"),
         "fiksno_mesecno": value.get("fixed_monthly")}
        for key, value in tariffs.items()]), hide_index=True, use_container_width=True)
    st.caption(f"PDV: {vat}%")

st.divider()
st.subheader("Projekcije detektora D4")
if billing.empty:
    st.info("Detektor D4 jos nije upisao nijednu projekciju. Projekcije se prave "
            "na svakih sedam dana simulacije, pa su vidljive tek na duzim scenarijima.")
else:
    view = billing.copy()
    view["odstupanje_%"] = ((view["forecast_m3"] /
                             (view["consumed_m3"] / 7 * 30).clip(lower=1e-6) - 1) * 100).round(1)
    anomalies = view[view["anomaly_flag"] == 1]
    if not anomalies.empty:
        st.warning(f"**{len(anomalies)}** projekcija bitno odstupa od ocekivanog profila "
                   f"— to su merna mesta na kojima ce racun iznenaditi korisnika.")
        st.dataframe(anomalies[["meter_id", "period_start", "period_end", "consumed_m3",
                                "forecast_m3", "amount_rsd", "note"]],
                     hide_index=True, use_container_width=True)
    st.markdown("**Sve projekcije**")
    st.dataframe(view[["meter_id", "period_start", "period_end", "consumed_m3",
                       "forecast_m3", "amount_rsd", "tariff_id", "anomaly_flag"]],
                 hide_index=True, use_container_width=True, height=320)

st.divider()
with st.expander("Racun po mernom mestu"):
    st.dataframe(consumption[["meter_id", "zone_id", "kind", "address", "tariff_id",
                              "potroseno_m3", "dnevno_l", "mesecno_m3", "racun_rsd"]]
                 .sort_values("racun_rsd", ascending=False),
                 hide_index=True, use_container_width=True, height=420)
st.caption("Cene su priblizne vrednosti iz `config/settings.yaml` i sluze za prikaz "
           "poslovne strane sistema, ne za stvarni obracun.")
