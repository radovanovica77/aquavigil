"""
Ogranicenja — sta sistem ne moze i zasto.

Sistem koji prikazuje samo ono sto radi dobro nije upotrebljiv, jer se ne
zna kada mu se ne sme verovati. Ova stranica izlaze granice metode i,
gde god je moguce, racuna ih iz stvarnih podataka umesto da ih tvrdi.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard.components.ui import (
    get_config,
    get_settings,
    get_store,
    load_balance,
    load_meters,
    page_setup,
    require_run,
)

page_setup("Ogranicenja", "⚠️")
run = require_run()
st.title("Ogranicenja sistema")
st.caption("Sistem zna sta ne zna. Ovde su granice metode, izracunate iz stvarnih podataka "
           "ovog pokretanja, a ne tvrdjene iz iskustva.")

store = get_store()
settings = get_settings()
meters = load_meters()
balance = load_balance(run.run_id)

tab_measure, tab_distinguish, tab_method, tab_scope = st.tabs(
    ["Granica merljivosti", "Sta se ne moze razluciti", "Slabosti metode", "Domet projekta"])

# ---------------------------------------------------------------------------
with tab_measure:
    st.subheader("1. Zonski bilans ne vidi male potrosace")
    st.markdown("""
Bilans mase poredi ulaz u zonu sa zbirom svih brojila. Ako jedno malo domacinstvo
prestane da registruje, njegov manjak tone u sum bilansa i **ne moze se razlikovati
od greske merenja ostalih brojila**. Ovo nije nedostatak izrade nego fizicko
ogranicenje metode.
""")
    floor = float(settings.get("detectors.d3_zone_balance.excess_ratio_floor", 0.025))
    if not balance.empty:
        totals = balance.groupby("zone_id")["inlet_m3"].sum()
        days = max(1.0, (pd.to_datetime(balance["ts"]).max()
                         - pd.to_datetime(balance["ts"]).min()).total_seconds() / 86400)
        rows = []
        for zone_id, inlet in totals.items():
            daily_inlet = inlet * 1000 / days
            rows.append({
                "zona": zone_id,
                "ulaz_l_dan": round(daily_inlet),
                "prag_viska_%": round(floor * 100, 1),
                "najmanji_vidljiv_manjak_l_dan": round(daily_inlet * floor),
                "brojila_ispod_granice": int((meters[(meters["zone_id"] == zone_id)
                                                     & (meters["kind"] != "zone_inlet")]
                                              .shape[0])),
            })
        limits = pd.DataFrame(rows)
        st.dataframe(limits, hide_index=True, use_container_width=True)
        st.caption("Merno mesto cija je cela dnevna potrosnja manja od kolone "
                   "**najmanji vidljiv manjak** ne moze biti otkriveno preko bilansa, "
                   "ni kada potpuno prestane da registruje.")

    st.subheader("2. Drift kalibracije se ne moze pratiti na malim potrosacima")
    minimum = float(settings.get("detectors.d7_meter_health.drift_min_daily_l", 1500))
    consumers = meters[meters["kind"] != "zone_inlet"]
    profile = store.db.df(
        "SELECT meter_id, expected_daily_l FROM twin_state WHERE run_id = ?", (run.run_id,))
    if not profile.empty:
        merged = consumers.merge(profile, on="meter_id", how="left")
        merged["pracen_na_drift"] = merged["expected_daily_l"] >= minimum
        counts = merged["pracen_na_drift"].value_counts()
        columns = st.columns(3)
        columns[0].metric("Prati se na drift", int(counts.get(True, 0)))
        columns[1].metric("Ne prati se", int(counts.get(False, 0)))
        columns[2].metric("Granica", f"{minimum:.0f} l/dan")
        figure = px.scatter(merged, x="expected_daily_l", y="kind", color="pracen_na_drift",
                            hover_name="meter_id", log_x=True,
                            color_discrete_map={True: "#43a047", False: "#c62828"},
                            labels={"expected_daily_l": "ocekivana dnevna potrosnja (l, log)",
                                    "kind": "", "pracen_na_drift": "prati se"})
        figure.add_vline(x=minimum, line_dash="dot", line_color="#263238")
        figure.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10))
        st.plotly_chart(figure, use_container_width=True)
    st.markdown("""
Dnevna potrosnja domacinstva odstupa **40–50 %** od dana do dana: dovoljan je jedan
dan sa kupanjem i zalivanjem baste. Drift od 15 % u tom sumu nema statisticku snagu
ni posle mesec dana. Sistem zato **sam procenjuje sum svakog brojila** iz njegovog
perioda ucenja i test primenjuje samo tamo gde ima smisla — na zgradama, privredi
i industriji, gde je sum 10–20 % i gde drift najvise kosta.

To je svesna odluka: bolje priznati da se nesto ne moze izmeriti nego prijaviti
nalaz u koji se ne moze verovati.
""")

# ---------------------------------------------------------------------------
with tab_distinguish:
    st.subheader("Parovi uzroka koje podaci ne razlikuju")
    st.markdown("""
Neki uzroci ostavljaju **isti trag** u dostupnim merenjima. Nijedna metoda ih ne
moze razluciti bez dodatnog senzora. Sistem ih zato ne pogadja, nego prijavljuje
kao **akcionu grupu** — tvrdnju u koju stvarno veruje.
""")
    pairs = pd.DataFrame([
        {"par": "Manipulacija brojilom ↔ Neovlasceni prikljucak",
         "zajednicki trag": "brojilo registruje samo deo stvarne potrosnje",
         "sta bi ih razlikovalo": "senzor magnetnog polja, ili pregled prikljucka na terenu",
         "posledica za operatera": "ista — izlazak ekipe i kontrola mernog mesta"},
        {"par": "Zaglavljeno brojilo ↔ Manipulacija magnetom (100 %)",
         "zajednicki trag": "stanje brojila potpuno zamrznuto uz visak u zoni",
         "sta bi ih razlikovalo": "senzor magneta ili rastavljanje brojila",
         "posledica za operatera": "ista — zamena ili kontrola brojila"},
        {"par": "Povratni tok ↔ Brojilo okrenuto naopako",
         "zajednicki trag": "obrnut smer protoka",
         "sta bi ih razlikovalo": "porast mutnoce i temperature (voda iz instalacije je toplija)",
         "posledica za operatera": "razlicita — sistem ih razdvaja kada postoji senzor kvaliteta"},
        {"par": "Odsustvo korisnika ↔ Zaglavljeno brojilo",
         "zajednicki trag": "nulta registrovana potrosnja",
         "sta bi ih razlikovalo": "visak u zonskom bilansu — voda se trosi, a ne registruje",
         "posledica za operatera": "razlicita — sistem ih razdvaja preko bilansa zone"},
    ])
    st.dataframe(pairs, hide_index=True, use_container_width=True,
                 column_config={c: st.column_config.TextColumn(width="medium") for c in pairs.columns})
    st.info("Poslednja dva para sistem **uspeva** da razdvoji, i to je jedan od glavnih "
            "rezultata projekta. Prva dva ne moze — i to iskreno prijavljuje, umesto da "
            "nasumice izabere pobednika.")

    st.subheader("Zasto je to prihvatljivo")
    st.markdown("""
Vodovodu je potrebna **odluka**, ne ime uzroka. Ako je i manipulacija i neovlasceni
prikljucak razlog da se posalje ekipa, tvrdnja „jedno od to dvoje, sa 71 % uverenja”
je upotrebljiva kao i tacan uzrok. Zato se tacnost meri dvostruko: po uzroku i po
postupku. Razlika izmedju te dve mere je upravo ono sto podaci ne mogu da kazu.
""")

# ---------------------------------------------------------------------------
with tab_method:
    st.subheader("Poznate slabosti")
    st.markdown("""
**1. Blizanac uci iz podataka koji mogu vec biti zahvaceni kvarom.**
Ako curenje pocne pre nego sto period ucenja istekne, blizanac ga nauci kao normalno
stanje i kasnije ga ne prijavljuje. Delimicno je resen zamrzavanjem ucenja cim se
pojavi jak nalaz, ali zastita nije potpuna — kvar koji postoji od prvog dana ostaje
nevidljiv. Ovo je isto ogranicenje koje ima svaki sistem koji uci sa terena.

**2. Dempsterovo pravilo pretpostavlja nezavisne dokaze.**
Detektori dele iste ulazne podatke, pa dokazi nisu potpuno nezavisni. Ublazeno je
grupisanjem: iz svake grupe istorodnih nalaza u kombinovanje ulazi samo najjaci
dokaz, a ponavljanje daje samo blago pojacanje. Potpuno resenje bi trazilo drugu
teoriju kombinovanja.

**3. Visok sukob dokaza se resava umanjenjem poverenja, ne odbacivanjem.**
Kada se detektori ostro ne slazu, presuda ostaje ali sa smanjenim poverenjem.
Postoji skola misljenja da bi u tom slucaju trebalo odbiti da se donese zakljucak.

**4. Pragovi su podeseni na ovim scenarijima.**
Iako se ne podesavaju po pojedinacnom scenariju, izbor radne tacke jeste napravljen
nad ovim skupom. Na drugoj mrezi bi ga trebalo ponovo utvrditi. Stranica
**Sta ako** i kriva osetljivosti postoje upravo da bi taj izbor bio vidljiv.

**5. Kasnjenje detekcije nije ujednaceno.**
Pucanje se otkriva za nekoliko sati, curenje za dve noci, drift tek posle dve
nedelje. To nije nedostatak: ti dogadjaji se fizicki ispoljavaju razlicitom brzinom.
Ali znaci da jedna brojka „prosecno kasnjenje” malo govori.
""")

    st.subheader("Sta bi popravilo tacnost")
    st.markdown("""
| Dopuna | Sta bi resila |
|---|---|
| Senzor magnetnog polja na svim brojilima | razdvajanje manipulacije od zaglavljenog brojila |
| Senzor kvaliteta na svim mernim mestima | pouzdano razdvajanje povratnog toka |
| Gusca podela na manje DMA zone | spustanje granice merljivosti bilansa |
| Duzi period pracenja (mesecima) | pouzdan drift i na malim potrosacima |
| Podaci sa stvarne mreze | provera da pragovi vaze i van simulacije |
""")

# ---------------------------------------------------------------------------
with tab_scope:
    st.subheader("Sta ovaj projekat jeste, a sta nije")
    left, right = st.columns(2)
    with left:
        st.success("""
**Jeste**

- prikaz metodologije: od merenja, preko dokaza, do odluke sa obrazlozenjem
- radna simulacija sa stvarnim hidraulickim proracunom (EPANET)
- merljiv sistem: tacnost se racuna iz poznate istine, ne tvrdi se
- ponovljiv: isto seme daje isti niz dogadjaja
""")
    with right:
        st.warning("""
**Nije**

- nije testiran na stvarnoj vodovodnoj mrezi
- nije proizvod spreman za ugradnju kod vodovoda
- ne zamenjuje overu mernih uredjaja niti zakonsku metrologiju
- cene i tarife sluze za prikaz poslovne strane, ne za obracun
""")

    st.subheader("Sta bi trebalo za stvarnu primenu")
    st.markdown("""
Prelazak sa simulacije na teren trazio bi: prikupljanje sa stvarnih brojila
(wM-Bus, NB-IoT, proizvodjacki protokoli), cuvanje kljuceva u hardverskom modulu
umesto u konfiguraciji, uskladjivanje sa propisima o merilima i o zastiti podataka
o licnosti, i period paralelnog rada u kome bi se pragovi utvrdili nad stvarnim
podacima te mreze.

Metod bi ostao isti. Menja se izvor podataka i nacin podesavanja, ne nacin
zakljucivanja.
""")

st.divider()
st.caption("Ova stranica postoji jer sistem koji prikazuje samo svoje uspehe ne moze se "
           "koristiti: bez poznatih granica ne zna se kada mu se ne sme verovati.")
