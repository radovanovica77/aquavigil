# Postavljanje i pokretanje — AquaVigil

Uputstvo korak-po-korak za postavljanje projekta u izolovano virtuelno okruženje,
instalaciju zavisnosti i prvo pokretanje.

---

## 0. Preduslovi

**Python 3.10 – 3.13, preporučeno 3.12.**

```powershell
python --version
```

> **Pažnja:** na Pythonu 3.14 instalacija **neće** proći. Biblioteka WNTR, koja
> nosi hidraulički proračun, još nema gotov paket za 3.14, pa `pip` pokušava da
> kompajlira C++ izvorni kod i traži Visual C++ Build Tools (nekoliko gigabajta).
> Rešenje nije instalirati Build Tools nego koristiti Python 3.12; obe verzije
> mogu postojati uporedo.

---

## 1. Uđi u folder projekta

**Windows (PowerShell):**
```powershell
cd putanja\do\aquavigil
```

**macOS / Linux:**
```bash
cd putanja/do/aquavigil
```

---

## 2. Napravi virtuelno okruženje

**Windows:**
```powershell
py -3.12 -m venv .venv
```

Ako `py -3.12` ne radi, koristi punu putanju, obično:
```powershell
C:\Users\<ime>\AppData\Local\Programs\Python\Python312\python.exe -m venv .venv
```

**macOS / Linux:**
```bash
python3.12 -m venv .venv
```

---

## 3. Aktiviraj okruženje

**Windows (PowerShell):**
```powershell
.venv\Scripts\Activate.ps1
```
> Ako PowerShell javi grešku o dozvolama:
> `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`

**Windows (CMD):**
```cmd
.venv\Scripts\activate.bat
```

**macOS / Linux:**
```bash
source .venv/bin/activate
```

Kada je aktivirano, na početku linije vidiš `(.venv)`. Proveri da je verzija
ispravna:

```powershell
python --version
```

---

## 4. Instaliraj zavisnosti

```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Traje nekoliko minuta; WNTR povlači i EPANET, pa je preuzimanje veće.

**Provera:**
```powershell
python -c "import wntr, streamlit, sklearn, statsmodels; print('okruzenje spremno')"
```

---

## 5. Prvo pokretanje

```powershell
python run.py list
python run.py simulate 11_kombinovani --fresh
python run.py evaluate
python run.py dashboard
```

Prva komanda ispisuje spisak scenarija. Druga pušta simulaciju od 28 dana sa
jedanaest ubačenih kvarova (traje oko minut) i na kraju ispisuje broj dokaza,
presuda, alarma i uštedu javljanja. Treća računa tačnost. Četvrta otvara
aplikaciju na `http://localhost:8501`.

---

## 6. Struktura projekta

```
aquavigil/
├── .venv/                   virtuelno okruženje (korak 2)
├── .streamlit/config.toml   podešavanje izgleda aplikacije
├── config/
│   ├── settings.yaml        svi parametri sistema
│   ├── network.inp          EPANET model mreže
│   ├── meters.yaml          registar zona i mernih mesta
│   ├── households.yaml      profili potrošnje po uređajima u domaćinstvu
│   ├── build_network.py     generator modela mreže
│   └── scenarios/           11 testnih scenarija
├── core/  storage/  simulation/  network/  twin/
├── detectors/  fusion/  control/  evaluation/  reporting/
├── dashboard/               web aplikacija
├── data/                    baza i izvezeni fajlovi (nastaje pri prvom pokretanju)
├── pipeline.py              spaja sve slojeve u jedno pokretanje
├── run.py                   komandna linija
└── requirements.txt
```

---

## 7. Provera pojedinačnih delova iz konzole

```powershell
python -c "from config import AppConfig; print(AppConfig.load())"
python -c "from core import CauseType; print(len(list(CauseType)), 'uzroka')"
python config\build_network.py          # ponovo generiše model mreže i proverava ga kroz EPANET
python run.py ablation                  # koliko fuzija dokaza stvarno vredi
python run.py batch --fresh             # svih 11 scenarija, oko 5 minuta
```

`build_network.py` treba da ispiše broj čvorova i opseg pritiska kod potrošača
(3,2 – 4,2 bar). Ako to prođe, EPANET radi ispravno.

---

## 8. Gde se čuvaju podaci

Baza je jedan fajl **unutar foldera projekta**:

```
aquavigil/data/aquavigil.db
```

Time je projekat prenosiv — kopiranjem foldera prenose se i sva pokretanja.
Izveštaji i CSV izvozi idu u `data/exports/`.

Brisanje baze i početak iz čista: `python run.py simulate <scenario> --fresh`.

---

## 9. Izlazak iz okruženja

```powershell
deactivate
```

Brisanje okruženja: obriši folder `.venv`. Ništa ne ostaje na sistemu.

---

## Rešavanje čestih problema

| Problem | Rešenje |
|---|---|
| `pip install` puca na WNTR uz poruku o *Visual C++ 14.0* | koristiš Python 3.14; napravi okruženje sa 3.12 (korak 2) |
| PowerShell blokira aktivaciju | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| `ModuleNotFoundError` | okruženje nije aktivirano ili `pip install -r requirements.txt` nije izvršen |
| Windows Defender blokira `epanet2.dll` | dodaj folder `.venv` u izuzetke; sistem radi i bez toga, preko rezervnog solvera |
| `python run.py evaluate` javlja da nema presuda | pokreni prvo `python run.py simulate <scenario>` |
| Izmena fajla van `dashboard\pages\` ne deluje | ugasi dashboard sa `Ctrl+C` i pokreni ponovo — Streamlit ne učitava ponovo već uvezene module |
| Mapa se ne prikazuje | nema pristupa internetu za mapne pločice; stranica sama prelazi na prikaz rasporeda tačaka |
| Port 8501 je zauzet | `python run.py dashboard --port 8600` |
