"""Izvestaji: generisanje HTML, PDF i CSV izvoza."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import streamlit as st

from dashboard.components.ui import (
    get_store,
    load_evaluation,
    page_setup,
    require_run,
)
from storage.db import EXPORTS_DIR

page_setup("Izvestaji", "📄")
run = require_run()
st.title("Izvestaji i izvoz")

store = get_store()
st.caption("Izvestaj se ne pravi od zapamcenih brojeva, nego se svaki put racuna iznova iz "
           "baze. Time je nemoguce da prikaze nesto sto podaci ne potvrdjuju.")

evaluation = load_evaluation(run.run_id)
st.info(f"**{run.scenario}** · {evaluation['headline']}")

st.divider()
st.subheader("Generisanje")

columns = st.columns(3)
with columns[0]:
    st.markdown("**HTML izvestaj**")
    st.caption("Potpun izvestaj sa svim tabelama. Otvara se u pregledacu; "
               "stampanjem se dobija PDF za predaju.")
    make_html = st.button("Napravi HTML", use_container_width=True, type="primary")
with columns[1]:
    st.markdown("**PDF sazetak**")
    st.caption("Jedna strana sa kljucnim pokazateljima i ishodom po kvaru.")
    make_pdf = st.button("Napravi PDF", use_container_width=True)
with columns[2]:
    st.markdown("**CSV izvoz**")
    st.caption("Sirovi podaci: ocitavanja, dokazi, presude, alarmi, komande.")
    make_csv = st.button("Izvezi CSV", use_container_width=True)

if make_html or make_pdf or make_csv:
    from reporting import ReportBuilder

    builder = ReportBuilder(store)
    with st.spinner("Generisanje..."):
        try:
            if make_html:
                path = builder.html_report(run.run_id)
                st.success(f"Napravljeno: `{path}`")
                st.download_button("⬇ Preuzmi HTML", data=path.read_bytes(),
                                   file_name=path.name, mime="text/html")
            if make_pdf:
                path = builder.pdf_summary(run.run_id)
                st.success(f"Napravljeno: `{path}`")
                st.download_button("⬇ Preuzmi PDF", data=path.read_bytes(),
                                   file_name=path.name, mime="application/pdf")
            if make_csv:
                files = builder.csv_export(run.run_id)
                st.success(f"Izvezeno {len(files)} fajlova u `{files[0].parent}`")
                for path in files:
                    st.caption(f"· {path.name}")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Greska pri generisanju: {exc}")
            st.exception(exc)

st.divider()
st.subheader("Uporedni izvestaj")
st.caption("Tabela svih pokretanja sa pokazateljima i krivom osetljivosti na prag poverenja. "
           "Isto seme daje isti niz dogadjaja, pa se razlika u rezultatu moze pripisati samo "
           "promeni podesavanja.")

compare_columns = st.columns(2)
make_compare_html = compare_columns[0].button("Uporedni izvestaj — HTML", use_container_width=True)
make_compare_pdf = compare_columns[1].button("Uporedni izvestaj — PDF", use_container_width=True)

if make_compare_html or make_compare_pdf:
    from reporting import ReportBuilder

    builder = ReportBuilder(store)
    with st.spinner("Generisanje..."):
        try:
            if make_compare_html:
                path = builder.comparison_report()
                st.success(f"Napravljeno: `{path}`")
                st.download_button("⬇ Preuzmi HTML", data=path.read_bytes(),
                                   file_name=path.name, mime="text/html")
            if make_compare_pdf:
                path = builder.comparison_pdf()
                st.success(f"Napravljeno: `{path}`")
                st.download_button("⬇ Preuzmi PDF", data=path.read_bytes(),
                                   file_name=path.name, mime="application/pdf")
        except Exception as exc:  # noqa: BLE001
            st.error(f"Greska pri generisanju: {exc}")
            st.exception(exc)

st.divider()
st.subheader("Ranije napravljeni izvestaji")
reports = store.reports.list_all(limit=40)
if not reports:
    st.info("Jos nema generisanih izvestaja.")
else:
    view = pd.DataFrame(reports)[["created_at", "kind", "title", "path"]]
    st.dataframe(view, hide_index=True, use_container_width=True, height=280)
    st.caption(f"Svi fajlovi su u `{EXPORTS_DIR}`.")

st.divider()
st.subheader("Stanje baze")
counts = store.stats()
non_empty = {k: v for k, v in counts.items() if v}
st.dataframe(pd.DataFrame(sorted(non_empty.items()), columns=["tabela", "redova"]),
             hide_index=True, use_container_width=True, height=320)
st.caption(f"`{store.db.path}` · {store.db.size_mb():.1f} MB")

with st.expander("Brisanje pokretanja"):
    st.warning("Brisanje je trajno i uklanja sve podatke izabranog pokretanja.")
    runs = store.runs.list_all(limit=50)
    labels = {r.run_id: f"{r.scenario} · {r.label or '—'} · {r.run_id[-6:]}" for r in runs}
    target = st.selectbox("Pokretanje za brisanje", list(labels), format_func=labels.get)
    if st.button("Obrisi", type="secondary"):
        store.runs.delete(target)
        st.cache_data.clear()
        st.success("Obrisano. Osvezi stranicu.")
