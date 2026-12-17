# AquaVigil — IoT sistem za daljinsko očitavanje vodomera

> **English.** AquaVigil is a simulated IoT system for remote water-meter reading
> that goes beyond raising alarms: it determines *why* a reading looks wrong.
> 44 virtual meters in three zones run on top of a real EPANET hydraulic model,
> send AES-128-GCM encrypted packets secured by a hash chain, and feed eight
> independent detectors. Their evidence is fused with Dempster–Shafer theory into
> a single, explained verdict, which is then sent back to the devices as a
> command (report more often, close a valve, lower zone pressure). University
> project, all data is synthetic.

Sistem koji iz očitavanja vodomera ne izvodi samo alarm, nego **utvrđuje uzrok
odstupanja**, daje obrazloženu presudu i tu presudu vraća u mrežu kao komandu
uređaju.

![Pregled](docs/pregled.png)

---

## Problem

Vodovodi u regionu gube **30–50 % ispumpane vode** pre nego što ona stigne do
računa: kroz curenje u mreži, curenje kod korisnika, krađu i manipulaciju
brojilom i grešku merenja. Daljinsko očitavanje samo prenosi podatke; vrednost
je u tome šta se iz njih zaključi.

Teškoća je u tome što **isti signal ima više mogućih uzroka**. Nulta potrošnja
tri dana može značiti da je korisnik na odmoru, da je brojilo zaglavljeno, da je
baterija prazna ili da je neko stavio magnet. Nezavisni detektori tu daju
međusobno protivrečne alarme.

## Rešenje

- **Simulacija mreže** — 44 merna mesta u 3 zone (domaćinstva, stanovi, poslovni
  i industrijski potrošači, ulazi u zone), sa stvarnim hidrauličkim proračunom
  kroz EPANET (biblioteka WNTR).
- **Bezbedan prenos** — svaki paket je šifrovan AES-128-GCM-om, ključ uređaja se
  izvodi iz glavnog ključa preko HKDF-SHA256, a zapisi su povezani lancem heševa
  koji otkriva naknadnu izmenu.
- **Osam detektora daje dokaze, ne presude** — svaki raspoređuje uverenje po
  skupovima mogućih uzroka i otvoreno prijavljuje šta ne zna.
- **Dempster–Shafer fuzija** — dokazi se kombinuju u **jednu** rangiranu presudu,
  uz objašnjenje koji je dokaz presudio i šta je isključeno.
- **Komande nazad ka uređajima** — brojilo pod sumnjom javlja se češće, potvrđeno
  pucanje zatvara ventil, pritisak u zoni se spušta kada noćni minimum to
  dozvoljava.
- **Ocena tačnosti** — 11 testnih scenarija sa ubačenim kvarovima i „mamcima”
  (situacije koje liče na kvar, a nisu), uz merenje tačnosti uzroka i postupka,
  kašnjenja i lažnih alarma.

![Arbitraža uzroka](docs/arbitraza.png)

---

## Rezultati

Pokretanje `python run.py simulate 11_kombinovani --fresh` pa
`python run.py evaluate` (kombinovani scenario: 28 dana, 11 ubačenih događaja,
od toga 9 stvarnih kvarova i 2 mamca; hidraulika: EPANET):

| Pokazatelj | Vrednost |
|---|---|
| Tačno utvrđen uzrok | 8 / 11 (72,7 %) |
| Tačan postupak | 8 / 11 (72,7 %) |
| Lažni alarmi | 1 (od ukupno 49 alarma) |
| Prosečno kašnjenje detekcije | 59,3 h |
| Pucanje cevi / gubitak u mreži / povratni tok | otkriveno za 4 h / 8 h / 0 h |
| Mamci (odsustvo korisnika, povećana potrošnja) | oba ispravno bez alarma |
| Presuda ukupno | 289 (prosečan sukob detektora 0,016) |
| Ušteda javljanja (adaptivno naspram fiksnog rasporeda) | 31,9 % (3356 / 4928) |
| Isporučeni paketi | 3362 / 3481 (gubitak 3,42 %) |
| Gubitak vode (NRW) ukupno | 13,07 % (zona Z1: 42,88 %) |

Promašeni slučajevi su magnet na brojilu, obilazni vod oko brojila i drift
kalibracije: za njih je najjača presuda ostala „uredno stanje”. Sistem te granice
metode sam prikazuje na stranici **Ograničenja**.

---

## Tehnologije

| Oblast | Alat |
|---|---|
| Jezik | Python 3.12 (podržano 3.10–3.13) |
| Hidraulika | WNTR (EPANET solver) |
| Podaci i numerika | NumPy, pandas |
| Prognoza potrošnje | statsmodels (Holtovo eksponencijalno izravnanje sa trendom) |
| Fuzija dokaza | sopstvena implementacija Dempster–Shafer teorije (`fusion/`) |
| Bezbednost | cryptography (AES-128-GCM, HKDF-SHA256), lanac heševa |
| Skladište | SQLite |
| Web aplikacija | Streamlit, Plotly, Folium |
| Izveštaji | HTML šabloni (Python `str.format`), ReportLab (PDF) |
| Konfiguracija | YAML |

---

## Pokretanje

```powershell
git clone https://github.com/radovanovica77/aquavigil.git
cd aquavigil

py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

python run.py simulate 11_kombinovani --fresh
python run.py dashboard
```

Aplikacija se otvara na `http://localhost:8501`. Detaljno uputstvo (preduslovi,
aktivacija okruženja, česti problemi) nalazi se u [`SETUP.md`](SETUP.md).

> Na Pythonu 3.14 instalacija ne prolazi jer WNTR još nema gotov paket — koristite 3.12.

---

## Komande

```powershell
python run.py list                      # spisak scenarija
python run.py simulate 03_pucanje_cevi  # jedno pokretanje
python run.py evaluate --confusion      # ocena tačnosti
python run.py ablation                  # koliko fuzija dokaza vredi
python run.py sweep                     # osetljivost na prag poverenja
python run.py batch --fresh             # svih 11 scenarija zaredom
python run.py report                    # HTML i PDF izveštaj
python run.py export                    # CSV izvoz
python run.py dashboard                 # web aplikacija
```

---

## Struktura projekta

```
aquavigil/
├── .streamlit/config.toml   podešavanje izgleda
├── config/                  podešavanja, model mreže, 11 scenarija
├── core/                    rečnik pojmova, modeli, sat, magistrala događaja
├── storage/                 SQLite baza, šema, pristup podacima
├── simulation/              hidraulika, potrošnja, virtuelna brojila, kvarovi
├── network/                 format poruke, šifrovanje, gateway, lanac heševa
├── twin/                    digitalni blizanac mreže i mernog mesta
├── detectors/               osam analitičkih modula
├── fusion/                  Dempster–Shafer, arbitraža, objašnjenje, ponovna analiza
├── control/                 odluke i komande nazad ka uređajima
├── evaluation/              merenje tačnosti i poređenje pokretanja
├── reporting/               HTML, PDF i CSV izveštaji
├── dashboard/               web aplikacija sa trinaest stranica
├── docs/                    snimci ekrana
├── data/                    baza i izvezeni fajlovi (nastaje pri pokretanju, nije u repozitorijumu)
├── pipeline.py              jedinstveni pokretač svih slojeva
├── run.py                   komandna linija
├── requirements.txt
└── SETUP.md                 postavljanje okruženja od nule
```

---

## Napomena

Fakultetski projekat, FTN Čačak, 2026. Sve se odvija u simulaciji: svi podaci,
merna mesta i adrese su izmišljeni, a nijedan stvarni uređaj, mreža ni korisnik
nisu uključeni. Ključ za šifrovanje u `config/settings.yaml` je demo ključ i
služi samo za simulaciju. Projekat nije proizvod spreman za ugradnju i ne
zamenjuje overu mernih uređaja niti zakonsku metrologiju.

## Autor

Aleksandar Radovanović
