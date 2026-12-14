"""Bezbednost: celovitost zapisa, sifrovanje i komunikacija."""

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
    load_commands,
    load_readings,
    load_states,
    metrics_row,
    page_setup,
    require_run,
)

@st.cache_data(show_spinner=False)
def load_packet_stats(run_id: str) -> pd.DataFrame:
    """
    Poslednje stanje prenosa po uredjaju.

    Pomocna funkcija load_states() ne vraca broj izgubljenih paketa (namenjena
    je grafiku baterije), pa se ovde cita pravo iz tabele device_state.
    """
    return get_store().db.df(
        """
        SELECT meter_id, packets_sent, packets_lost, mode, battery_pct, ts
        FROM device_state
        WHERE run_id = ? AND ts = (
            SELECT MAX(ts) FROM device_state s2
            WHERE s2.run_id = device_state.run_id AND s2.meter_id = device_state.meter_id
        )
        ORDER BY packets_lost DESC
        """, (run_id,))


page_setup("Bezbednost", "🔐")
run = require_run()
st.title("Bezbednost i celovitost podataka")

store = get_store()
settings = get_settings()
comm = settings.section("communication")

st.caption("Ocitavanje vodomera je osnova za naplatu i za sumnju na kradju. Zato podaci "
           "moraju biti zasticeni i u prenosu i posle upisa u bazu.")

st.divider()
st.subheader("Lanac heseva")
st.markdown("""
Svaka primljena poruka, izdata komanda i podignut alarm upisuju se u **lanac**: svaka
stavka nosi hes prethodne. Naknadna izmena bilo kog reda prekida lanac i sistem to
otkriva. Time se dokazuje da ocitavanja nisu menjana posle upisa.
""")

with st.spinner("Provera lanca..."):
    verification = store.ledger.verify(run.run_id)
    entries = store.ledger.count(run.run_id)

columns = st.columns([1, 2])
with columns[0]:
    if verification["ispravan"]:
        st.success(f"**Lanac je ispravan**\n\nProvereno {verification['provereno']} stavki.")
    else:
        st.error(f"**Lanac je prekinut**\n\nPrva neispravna stavka: "
                 f"{verification['prekid_na']}\nRazlog: {verification['razlog']}")
with columns[1]:
    st.metric("Stavki u lancu", f"{entries:,}".replace(",", "."))
    st.caption("Stavke nastaju pri prijemu paketa, izdavanju komande i podizanju alarma.")

with st.expander("Poslednjih 15 stavki lanca"):
    ledger = store.db.df(
        "SELECT seq, ts, entry_kind, ref_id, substr(payload_sha,1,16) AS hes_sadrzaja, "
        "substr(chain_sha,1,16) AS hes_lanca FROM ledger WHERE run_id = ? "
        "ORDER BY seq DESC LIMIT 15", (run.run_id,))
    st.dataframe(ledger, hide_index=True, use_container_width=True)

with st.expander("Provera otpornosti — sta se desi ako neko izmeni bazu"):
    st.markdown("Ovo namerno menja jedan red u lancu da bi se videlo da provera to otkriva. "
                "Izmena se odnosi samo na tabelu `ledger` izabranog pokretanja.")
    if st.button("Podmetni izmenu i proveri", type="secondary"):
        row = store.db.query_one(
            "SELECT seq FROM ledger WHERE run_id = ? ORDER BY seq LIMIT 1 OFFSET 2", (run.run_id,))
        if row is None:
            st.warning("Lanac je prekratak za ovu proveru.")
        else:
            original = store.db.query_one("SELECT payload_sha FROM ledger WHERE seq = ?", (row["seq"],))
            store.db.execute("UPDATE ledger SET payload_sha = 'PODMETNUTO' WHERE seq = ?", (row["seq"],))
            after = store.ledger.verify(run.run_id)
            store.db.execute("UPDATE ledger SET payload_sha = ? WHERE seq = ?",
                             (original["payload_sha"], row["seq"]))
            restored = store.ledger.verify(run.run_id)
            st.error(f"Posle izmene stavke {row['seq']}: lanac ispravan = "
                     f"**{after['ispravan']}**, prekid na {after['prekid_na']}, "
                     f"razlog: {after['razlog']}")
            st.success(f"Izmena je ponistena; lanac ponovo ispravan = {restored['ispravan']}.")

st.divider()
st.subheader("Zastita poruke")
left, right = st.columns(2)
with left:
    st.markdown(f"""
| Sloj | Postupak |
|---|---|
| Pakovanje | binarno, 25 bajtova po uzorku |
| Celovitost | CRC-16/CCITT nad telom poruke |
| Poverljivost | **{comm.get('encryption', 'AES-128-GCM')}** |
| Kljucevi | izvedeni iz glavnog kljuca preko HKDF-SHA256, po uredjaju |
| Zamena kljuceva | na {comm.get('key_rotation_days', 30)} dana |
| Zastita zaglavlja | meter_id i redni broj ulaze u autentifikaciju (AAD) |
| Ponavljanje poruka | odbijaju se poruke sa rednim brojem koji ne raste |
""")
with right:
    st.info("""
**Zasto kljuc po uredjaju.** Glavni kljuc nikada ne napusta platformu; kljuc svakog
brojila se iz njega izvodi preko HKDF-a sa identifikatorom uredjaja. Ako neko fizicki
otvori jedno brojilo i izvuce kljuc, ostala brojila ostaju zasticena.

**Zasto zaglavlje ulazi u potpis.** Bez toga bi napadac mogao da izmeni identifikator
posiljaoca ili redni broj, a da poruka ostane naizgled ispravna.
""")
    st.caption(f"Glavni kljuc je u `config/settings.yaml` radi demonstracije; u stvarnom "
               f"sistemu stajao bi u hardverskom modulu (HSM).")

st.divider()
st.subheader("Komunikacija")
readings = load_readings(run.run_id)
states = load_states(run.run_id)
packets = load_packet_stats(run.run_id)

if readings.empty:
    empty_state("Nema ocitavanja.")

quality = readings["quality"].value_counts().reset_index()
quality.columns = ["ocena", "ocitavanja"]

metrics_row([
    ("Ocitavanja", f"{len(readings):,}".replace(",", "."), None),
    ("Prosecan signal", f"{readings['rssi_dbm'].mean():.0f} dBm", None),
    ("Najslabiji signal", f"{readings['rssi_dbm'].min():.0f} dBm", None),
    ("Sumnjivih ocitavanja", int((readings["quality"] == "suspect").sum()), None),
    ("Izgubljenih paketa", int(packets["packets_lost"].max()) if not packets.empty else 0,
     "najgori uredjaj"),
])

columns = st.columns([2, 3])
with columns[0]:
    st.dataframe(quality, hide_index=True, use_container_width=True)
    st.caption("`good` — ispravno; `suspect` — proslo proveru, ali je vrednost van "
               "ocekivanog opsega; `estimated` — rekonstruisano.")
with columns[1]:
    figure = px.histogram(readings, x="rssi_dbm", nbins=40,
                          labels={"rssi_dbm": "jacina signala (dBm)", "count": "ocitavanja"})
    weak = float(comm.get("weak_signal_dbm", -108))
    figure.add_vline(x=weak, line_dash="dot", line_color="#c62828",
                     annotation_text="prag slabog signala")
    figure.update_layout(height=280, margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(figure, use_container_width=True)

if not packets.empty:
    st.subheader("Uredjaji sa najvise izgubljenih paketa")
    lost = packets.copy()
    lost["gubitak_%"] = (100 * lost["packets_lost"] /
                         (lost["packets_sent"] + lost["packets_lost"]).clip(lower=1)).round(1)
    st.dataframe(lost[["meter_id", "packets_sent", "packets_lost", "gubitak_%",
                       "mode", "battery_pct"]].head(12),
                 hide_index=True, use_container_width=True)
    st.caption("Izgubljen paket se ponavlja do dva puta; svaki pokusaj trosi bateriju. "
               "Uredjaji sa slabim signalom zato brze prazne bateriju.")

st.divider()
st.subheader("Trag odlucivanja")
commands = load_commands(run.run_id)
if commands.empty:
    st.info("Nema izdatih komandi.")
else:
    st.markdown("Svaka komanda nosi zapisan **razlog** — operater vidi ne samo da je ventil "
                "zatvoren, nego i zasto.")
    st.dataframe(commands[["ts", "target_id", "command", "status", "reason"]],
                 hide_index=True, use_container_width=True, height=340)
