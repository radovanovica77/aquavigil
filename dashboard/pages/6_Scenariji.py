"""Scenariji: pokretanje simulacije iz aplikacije."""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import streamlit as st

from config.loader import list_scenarios, load_scenario, scenario_catalog
from dashboard.components.ui import (
    clear_caches,
    get_config,
    get_store,
    load_faults,
    page_setup,
    run_selector,
)

page_setup("Scenariji", "🎬")
st.title("Scenariji")
st.caption("Svaki scenario ubacuje poznate kvarove u simulaciju. Posto je istina poznata, "
           "tacnost sistema se moze izmeriti, a ne samo prikazati.")

catalog = pd.DataFrame(scenario_catalog())
store = get_store()

st.subheader("Dostupni scenariji")
st.dataframe(catalog, hide_index=True, use_container_width=True,
             column_config={"opis": st.column_config.TextColumn(width="large")})
st.caption("**Mamci** su dogadjaji koji lice na kvar a nisu kvar (odmor korisnika, opravdano "
           "povecana potrosnja). Oni ne smeju da proizvedu alarm — njima se meri stopa "
           "laznih uzbuna.")

st.divider()
st.subheader("Pokretanje")

left, right = st.columns([2, 1])
with left:
    chosen = st.selectbox("Scenario", list_scenarios(),
                          index=list_scenarios().index("11_kombinovani")
                          if "11_kombinovani" in list_scenarios() else 0)
    label = st.text_input("Oznaka pokretanja", value="",
                          placeholder="npr. 'sa optimizacijom pritiska'")
with right:
    st.write("")
    st.write("")
    fresh = st.checkbox("Obrisi bazu pre pokretanja", value=False)
    start = st.button("▶ Pokreni simulaciju", type="primary", use_container_width=True)

scenario = load_scenario(chosen)
st.markdown(f"**{scenario.name}** — {scenario.description}")
info = st.columns(4)
info[0].metric("Trajanje", scenario.duration_text)
info[1].metric("Koraka", f"{scenario.total_steps:,}".replace(",", "."))
info[2].metric("Kvarova", len(scenario.faults))
info[3].metric("Seme", scenario.seed)

if scenario.faults:
    with st.expander("Sta ovaj scenario ubacuje", expanded=False):
        rows = [{"kvar": f.fault.label, "meta": f.target_id,
                 "pocetak": f.start_ts, "kraj": f.end_ts, "jacina": f.magnitude,
                 "mamac": f.fault.is_benign, "opis": f.description}
                for f in scenario.faults]
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
for note in scenario.notes:
    st.caption(f"· {note}")

if start:
    from pipeline import run_full

    progress = st.progress(0.0, text="Priprema...")
    started = time.time()

    def on_progress(fraction: float, tick) -> None:
        progress.progress(min(1.0, fraction),
                          text=f"{fraction*100:.0f}% · {tick.ts:%d.%m. %H:%M}")

    with st.status("Simulacija u toku", expanded=True) as status:
        st.write("Uredjaji mere, gateway upisuje, detektori posmatraju, arbitar presudjuje...")
        try:
            target_store = get_store() if not fresh else None
            if fresh:
                clear_caches()
                st.cache_resource.clear()
                from storage import Store
                target_store = Store(fresh=True)
            result = run_full(chosen, store=target_store, label=label, progress=on_progress)
            progress.progress(1.0, text="Zavrseno")
            elapsed = time.time() - started
            status.update(label=f"Zavrseno za {elapsed:.0f} s", state="complete")
        except Exception as exc:  # noqa: BLE001
            status.update(label=f"Greska: {exc}", state="error")
            st.exception(exc)
            st.stop()

    clear_caches()
    st.session_state["run_id"] = result.run_id

    stats = result.stats()
    st.success(f"Pokretanje **{result.run_id}** zavrseno.")
    columns = st.columns(4)
    columns[0].metric("Dokaza", sum(stats["dokaza"].values()))
    columns[1].metric("Presuda", stats["fuzija"]["presuda"])
    columns[2].metric("Alarma", stats["kontrola"]["alarma"])
    columns[3].metric("Usteda javljanja", f"{stats['kontrola']['usteda_javljanja_%']}%")

    st.write("**Dokazi po detektoru**")
    detector_counts = (pd.Series(stats["dokaza"], name="dokaza")
                       .rename_axis("detektor").reset_index()
                       .sort_values("dokaza", ascending=False))
    st.dataframe(detector_counts, hide_index=True, use_container_width=True)
    st.info("Idi na **Pregled** ili **Arbitraza uzroka** da vidis rezultat.")

st.divider()
run = run_selector(sidebar=False)
if run is not None:
    st.subheader(f"Ubaceni kvarovi u izabranom pokretanju — {run.scenario}")
    faults = load_faults(run.run_id)
    if faults.empty:
        st.info("Ovo pokretanje nema ubacenih kvarova (uredan rad).")
    else:
        st.dataframe(faults, hide_index=True, use_container_width=True)
