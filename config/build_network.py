"""
AquaVigil / config / build_network.py

Generator modela vodovodne mreze.

Pokretanjem ove skripte nastaju dva fajla:
  * config/network.inp  — EPANET model, cita ga WNTR
  * config/meters.yaml  — registar zona i mernih mesta

Mreza je izmisljena, ali gradjena po pravilima struke:
  * jedan izvor (rezervoar) i vodovodni toranj
  * magistralni cevovod ka tri DMA zone
  * svaka zona ima jedan merni ulaz, sto omogucava bilans mase
  * potrosaci su cvorovi sa osnovnom potrosnjom i dnevnim obrascem
  * precnici cevi opadaju od magistrale ka prikljuccima

Zasto tri zone: bilans po zoni je jedini nacin da se razlikuje gubitak
u mrezi od potrosnje kod korisnika. Sa jednom zonom detektor D3 nema
sta da uporedjuje.

Pokretanje:
    python config/build_network.py
"""

from __future__ import annotations

import math
from pathlib import Path

import wntr
import yaml

HERE = Path(__file__).resolve().parent
INP_PATH = HERE / "network.inp"
METERS_PATH = HERE / "meters.yaml"

# Geografsko sidro — mreza se prostire oko ovih koordinata (okolina Krusevca).
# Sluzi samo za prikaz na mapi; hidraulika koristi lokalne koordinate u metrima.
ORIGIN_LAT = 43.5800
ORIGIN_LON = 21.3300

# Dnevni obrasci potrosnje: 24 mnozitelja, po jedan za svaki sat.
# Dva jutarnja i vecernja vrha, duboki pad nocu — tako izgleda stvarna
# potrosnja domacinstva.
PATTERN_RESIDENTIAL = [
    0.22, 0.15, 0.10, 0.10, 0.18, 0.45, 0.95, 1.55,
    1.70, 1.40, 1.15, 1.05, 1.10, 1.00, 0.90, 0.95,
    1.20, 1.55, 1.80, 1.70, 1.40, 1.05, 0.70, 0.38,
]

# Poslovni prostor: potrosnja prati radno vreme, nocu prakticno nema.
PATTERN_COMMERCIAL = [
    0.08, 0.05, 0.05, 0.05, 0.08, 0.25, 0.70, 1.30,
    1.75, 1.85, 1.80, 1.70, 1.60, 1.65, 1.70, 1.60,
    1.35, 1.00, 0.75, 0.50, 0.35, 0.25, 0.15, 0.10,
]

# Industrija: ravnomerna potrosnja u dve smene.
PATTERN_INDUSTRIAL = [
    0.35, 0.35, 0.35, 0.35, 0.40, 0.80, 1.35, 1.60,
    1.60, 1.55, 1.55, 1.50, 1.30, 1.55, 1.60, 1.55,
    1.45, 1.20, 0.85, 0.60, 0.45, 0.40, 0.35, 0.35,
]

# Javna ustanova: skola, radi do popodneva.
PATTERN_PUBLIC = [
    0.05, 0.05, 0.05, 0.05, 0.10, 0.30, 0.90, 1.80,
    2.10, 1.95, 1.85, 1.90, 1.70, 1.30, 0.90, 0.60,
    0.40, 0.30, 0.20, 0.15, 0.10, 0.08, 0.05, 0.05,
]

PATTERNS = {
    "residential": PATTERN_RESIDENTIAL,
    "commercial": PATTERN_COMMERCIAL,
    "industrial": PATTERN_INDUSTRIAL,
    "public": PATTERN_PUBLIC,
}

# ---------------------------------------------------------------------------
# Opis zona
#
#   count     — broj mernih mesta
#   lpd       — prosecna dnevna potrosnja po mernom mestu, u litrima
#   elevation — nadmorska visina cvorova zone (utice na pritisak)
# ---------------------------------------------------------------------------

ZONE_SPECS = [
    {
        "zone_id": "Z1",
        "name": "Naselje Breza",
        "note": "Stambena zona sa porodicnim kucama, najstarija mreza u sistemu.",
        "elevation": 92.0,
        "origin": (600.0, 900.0),
        "population": 320,
        "meters": [
            {"kind": "household", "count": 14, "lpd": 480, "profile": "residential", "household_size": 3},
            {"kind": "household", "count": 4, "lpd": 760, "profile": "residential", "household_size": 5},
            {"kind": "public", "count": 1, "lpd": 3200, "profile": "public", "household_size": 0},
        ],
    },
    {
        "zone_id": "Z2",
        "name": "Centar",
        "note": "Mesovita zona: stambene zgrade i poslovni prostori.",
        "elevation": 86.0,
        "origin": (1500.0, 700.0),
        "population": 540,
        "meters": [
            {"kind": "apartment", "count": 8, "lpd": 420, "profile": "residential", "household_size": 3},
            {"kind": "building_main", "count": 2, "lpd": 5400, "profile": "residential", "household_size": 24},
            {"kind": "commercial", "count": 4, "lpd": 1500, "profile": "commercial", "household_size": 0},
        ],
    },
    {
        "zone_id": "Z3",
        "name": "Radna zona Jug",
        "note": "Industrija i vece potrosnje, novija mreza sa vecim precnicima.",
        "elevation": 84.0,
        "origin": (1200.0, 180.0),
        "population": 90,
        "meters": [
            {"kind": "industrial", "count": 3, "lpd": 12000, "profile": "industrial", "household_size": 0},
            {"kind": "commercial", "count": 3, "lpd": 2400, "profile": "commercial", "household_size": 0},
            {"kind": "household", "count": 2, "lpd": 500, "profile": "residential", "household_size": 4},
        ],
    },
]

STREETS = [
    "Cara Lazara", "Kosancicev venac", "Vidovdanska", "Jasicka",
    "Balsiceva", "Dositejeva", "Njegoseva", "Vojvode Misica",
]


def local_to_latlon(x: float, y: float) -> tuple[float, float]:
    """Pretvara lokalne koordinate u metrima u priblizne geografske."""
    lat = ORIGIN_LAT + (y / 111_320.0)
    lon = ORIGIN_LON + (x / (111_320.0 * math.cos(math.radians(ORIGIN_LAT))))
    return round(lat, 6), round(lon, 6)


def lpd_to_m3s(liters_per_day: float) -> float:
    """EPANET ocekuje protok u m3/s kada je jedinica LPS."""
    return liters_per_day / 1000.0 / 86400.0


def build() -> tuple[wntr.network.WaterNetworkModel, dict]:
    wn = wntr.network.WaterNetworkModel()

    # -- jedinice i vreme ---------------------------------------------------
    wn.options.hydraulic.headloss = "H-W"          # Hazen-Williams
    wn.options.hydraulic.demand_model = "PDD"      # potrosnja zavisi od pritiska
    wn.options.hydraulic.required_pressure = 20.0  # m, ispod ovoga potrosnja opada
    wn.options.hydraulic.minimum_pressure = 0.0
    wn.options.time.duration = 24 * 3600
    wn.options.time.hydraulic_timestep = 900       # 15 minuta
    wn.options.time.report_timestep = 900
    wn.options.time.pattern_timestep = 3600        # obrasci su po satu

    # -- obrasci potrosnje --------------------------------------------------
    for name, multipliers in PATTERNS.items():
        wn.add_pattern(name, multipliers)

    # -- izvor i vodovodni toranj ------------------------------------------
    wn.add_reservoir("IZVOR", base_head=126.0, coordinates=(0.0, 600.0))

    wn.add_junction("CRP", base_demand=0.0, elevation=95.0, coordinates=(220.0, 600.0))
    wn.add_pipe("P_IZVOR", "IZVOR", "CRP", length=220.0, diameter=0.400,
                roughness=130, minor_loss=0.0)

    # Toranj odrzava pritisak i pravi realnu dnevnu dinamiku punjenja i praznjenja.
    wn.add_tank("TORANJ", elevation=110.0, init_level=6.0, min_level=1.5,
                max_level=9.0, diameter=14.0, coordinates=(220.0, 1150.0))
    wn.add_pipe("P_TORANJ", "CRP", "TORANJ", length=560.0, diameter=0.300,
                roughness=130, minor_loss=0.0)

    # -- magistrala do ulaza u zone ----------------------------------------
    zone_inlets = {
        "Z1": ("ULAZ_Z1", (520.0, 900.0), 0.250, 94.0),
        "Z2": ("ULAZ_Z2", (1150.0, 700.0), 0.250, 87.0),
        "Z3": ("ULAZ_Z3", (1000.0, 260.0), 0.200, 85.0),
    }

    wn.add_junction("CVOR_A", base_demand=0.0, elevation=90.0, coordinates=(700.0, 600.0))
    wn.add_pipe("P_MAG_1", "CRP", "CVOR_A", length=490.0, diameter=0.350, roughness=130)

    for zone_id, (inlet, coords, diameter, elevation) in zone_inlets.items():
        wn.add_junction(inlet, base_demand=0.0, elevation=elevation, coordinates=coords)

    wn.add_pipe("P_MAG_Z1", "CVOR_A", "ULAZ_Z1", length=340.0, diameter=0.250, roughness=125)
    wn.add_pipe("P_MAG_Z2", "CVOR_A", "ULAZ_Z2", length=470.0, diameter=0.250, roughness=130)
    wn.add_pipe("P_MAG_Z3", "CVOR_A", "ULAZ_Z3", length=430.0, diameter=0.200, roughness=130)

    # -- zone: razvodni cvorovi i prikljucci -------------------------------
    registry: dict = {"zones": [], "meters": []}
    street_index = 0

    for spec in ZONE_SPECS:
        zone_id = spec["zone_id"]
        inlet_name = zone_inlets[zone_id][0]
        origin_x, origin_y = spec["origin"]
        elevation = spec["elevation"]

        # Razvodni cvor zone — od njega se granaju prikljucci.
        hub = f"RAZVOD_{zone_id}"
        wn.add_junction(hub, base_demand=0.0, elevation=elevation,
                        coordinates=(origin_x + 120.0, origin_y))
        wn.add_pipe(f"P_{zone_id}_HUB", inlet_name, hub,
                    length=160.0, diameter=0.200, roughness=125)

        lat, lon = local_to_latlon(*zone_inlets[zone_id][1])
        registry["zones"].append({
            "zone_id": zone_id,
            "name": spec["name"],
            "inlet_node": inlet_name,
            "nominal_pressure_bar": 3.5,
            "target_pressure_bar": 3.5,
            "population": spec["population"],
            "note": spec["note"],
            "latitude": lat,
            "longitude": lon,
        })

        index = 0
        for group in spec["meters"]:
            for _ in range(group["count"]):
                index += 1
                node = f"{zone_id}_J{index:02d}"
                meter_id = f"VM-{zone_id}-{index:02d}"

                # Prikljucci se rasporedjuju u dva reda oko razvodnog cvora.
                row = (index - 1) % 2
                column = (index - 1) // 2
                x = origin_x + 200.0 + column * 62.0
                y = origin_y + (70.0 if row == 0 else -70.0)

                wn.add_junction(
                    node,
                    base_demand=lpd_to_m3s(group["lpd"]),
                    demand_pattern=group["profile"],
                    elevation=elevation + (0.6 if row == 0 else -0.4),
                    coordinates=(x, y),
                )
                # Kucni prikljucak: mali precnik, kratka duzina.
                wn.add_pipe(f"P_{node}", hub, node, length=45.0 + column * 12.0,
                            diameter=0.032 if group["kind"] in ("household", "apartment") else 0.080,
                            roughness=120)

                lat, lon = local_to_latlon(x, y)
                registry["meters"].append({
                    "meter_id": meter_id,
                    "zone_id": zone_id,
                    "kind": group["kind"],
                    "node": node,
                    "profile": group["profile"],
                    "base_lpd": group["lpd"],
                    "household_size": group["household_size"],
                    "latitude": lat,
                    "longitude": lon,
                    "address": f"{STREETS[street_index % len(STREETS)]} {index * 2}",
                    "has_valve": True,
                    # Senzore kvaliteta nose ulazna brojila i svako peto merno mesto —
                    # tako je i u praksi, jer su skupi.
                    "has_quality_sensors": index % 5 == 0,
                    "nominal_flow_lph": 1600.0 if group["kind"] in ("household", "apartment") else 6300.0,
                    "tariff_id": "T1" if group["kind"] in ("household", "apartment", "building_main") else "T2",
                })
                street_index += 1

        # Ulazno brojilo zone — meri sve sto ulazi, osnova bilansa mase.
        lat, lon = local_to_latlon(*zone_inlets[zone_id][1])
        registry["meters"].append({
            "meter_id": f"VM-{zone_id}-IN",
            "zone_id": zone_id,
            "kind": "zone_inlet",
            "node": inlet_name,
            "profile": "residential",
            "base_lpd": 0,
            "household_size": 0,
            "latitude": lat,
            "longitude": lon,
            "address": f"Ulaz u zonu {spec['name']}",
            "has_valve": True,
            "has_quality_sensors": True,
            "nominal_flow_lph": 60000.0,
            "tariff_id": "-",
        })

    return wn, registry


def main() -> None:
    wn, registry = build()

    # Provera: model mora da se resi bez greske, inace nema smisla ici dalje.
    sim = wntr.sim.EpanetSimulator(wn)
    results = sim.run_sim()

    pressures = results.node["pressure"]
    consumer_nodes = [n for n in wn.junction_name_list if not n.startswith(("ULAZ", "RAZVOD", "CVOR", "CRP"))]
    min_p = pressures[consumer_nodes].min().min()
    max_p = pressures[consumer_nodes].max().max()

    wntr.network.write_inpfile(wn, str(INP_PATH))
    METERS_PATH.write_text(
        yaml.safe_dump(registry, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )

    print(f"Cvorova: {len(wn.junction_name_list)}  cevi: {len(wn.pipe_name_list)}")
    print(f"Zona: {len(registry['zones'])}  mernih mesta: {len(registry['meters'])}")
    print(f"Pritisak kod potrosaca: {min_p:.1f} - {max_p:.1f} m  "
          f"({min_p / 10.2:.2f} - {max_p / 10.2:.2f} bar)")
    print(f"Zapisano: {INP_PATH.name}, {METERS_PATH.name}")


if __name__ == "__main__":
    main()
