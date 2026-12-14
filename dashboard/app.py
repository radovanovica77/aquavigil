"""
AquaVigil — web aplikacija.

Pokretanje:
    python run.py dashboard
    ili:  streamlit run dashboard/app.py

Ova stranica je pocetna: opis sistema i stanje baze. Sve ostalo je u
bocnoj traci, u folderu pages/.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from dashboard.components.ui import (
    clear_caches,
    get_config,
    get_store,
    page_setup,
    run_selector,
)

page_setup("Pocetna")

st.title("💧 AquaVigil")
st.markdown("**IoT sistem za daljinsko ocitavanje vodomera sa arbitrazom uzroka odstupanja**")

store = get_store()
run = run_selector()

if st.sidebar.button("Osvezi podatke", use_container_width=True):
    clear_caches()
    st.rerun()

st.markdown("""
Osam analitickih modula posmatra mrezu i svaki emituje **dokaz** — raspodelu uverenja
po skupovima mogucih uzroka — a ne presudu. Dokazi se zatim kombinuju po teoriji
Dempster–Shafera u **jednu presudu** sa objasnjenjem koji je dokaz presudio i sta je
iskljuceno. Rezultat se vraca u sistem: brojilo pod sumnjom javlja se cesce, potvrdjeno
pucanje zatvara ventil, a pritisak u zoni se spusta kada to nocni minimum dozvoljava.
""")

left, right = st.columns([3, 2])

with left:
    st.subheader("Stranice")
    st.markdown("""
| Stranica | Sadrzaj |
|---|---|
| **Pregled** | stanje sistema, alarmi, gubici po zoni |
| **Mapa mreze** | merna mesta, rizik i alarmi na mapi |
| **Potrosaci** | potrosnja, nocni protok, pritisak, baterija po brojilu |
| **Detektori** | sta je koji od osam modula prijavio |
| **Arbitraza uzroka** | rastavljena presuda: dokazi, doprinosi, objasnjenje |
| **Scenariji** | pokretanje simulacije i pregled ubacenih kvarova |
| **Poredjenje** | tacnost kroz pokretanja i osetljivost na prag |
| **Sta ako** | arbitraza naspram nezavisnih detektora, doprinos svakog detektora |
| **Energija** | baterija, rezimi javljanja, usteda |
| **Obracun** | potrosnja, projekcija racuna, odstupanja |
| **Bezbednost** | lanac heseva, sifrovanje, odbijene poruke |
| **Izvestaji** | HTML, PDF i CSV izvoz |
| **Ogranicenja** | granice metode, izracunate iz podataka |
""")

with right:
    st.subheader("Stanje baze")
    counts = store.stats()
    interesting = ["runs", "meters", "readings", "evidence", "hypotheses",
                   "alarms", "commands", "injected_faults", "ledger"]
    for table in interesting:
        if table in counts:
            st.write(f"**{table}** — {counts[table]:,}".replace(",", "."))
    st.caption(f"Fajl: `{store.db.path.name}` · {store.db.size_mb():.1f} MB")

    try:
        config = get_config()
        st.caption(f"Mreza: {len(config.registry.zones)} zone, "
                   f"{len(config.registry)} mernih mesta")
    except Exception as exc:  # noqa: BLE001
        st.warning(f"Konfiguracija nije ucitana: {exc}")

if run is None:
    st.divider()
    st.subheader("Prvo pokretanje")
    st.code("python run.py simulate 11_kombinovani --fresh\n"
            "python run.py evaluate", language="powershell")
else:
    st.divider()
    st.caption(f"Izabrano pokretanje: **{run.scenario}** ({run.run_id}) · "
               f"status: {run.status}")
