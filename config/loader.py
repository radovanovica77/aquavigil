"""
AquaVigil / config / loader.py

Ucitavanje i provera konfiguracije.

Umesto da svaki modul otvara YAML fajlove kako mu se svidi, sve prolazi
kroz ovaj sloj. On radi tri stvari:

  1. ucitava podesavanja, registar mreze, profile potrosnje i scenarije
  2. proverava ispravnost — na primer, da li meta kvara postoji u mrezi
  3. pretvara zapise u objekte iz core.models

Zasto je provera vazna: greska u imenu brojila u scenariju bi inace
prosla nezapazeno, kvar se ne bi ubacio, sistem ne bi nista prijavio, a
mi bismo mislili da detektor ne radi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from core.clock import parse_duration
from core.enums import FaultType, LinkTechnology, MeterKind
from core.models import InjectedFault, Meter, Zone

CONFIG_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CONFIG_DIR.parent

SETTINGS_PATH = CONFIG_DIR / "settings.yaml"
METERS_PATH = CONFIG_DIR / "meters.yaml"
HOUSEHOLDS_PATH = CONFIG_DIR / "households.yaml"
NETWORK_INP = CONFIG_DIR / "network.inp"
SCENARIOS_DIR = CONFIG_DIR / "scenarios"

ISO_FORMATS = ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")


class ConfigError(Exception):
    """Neispravna ili nedosledna konfiguracija."""


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Nedostaje fajl: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ConfigError(f"Fajl {path.name} ne sadrzi ispravan YAML recnik.")
    return data


def parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    for fmt in ISO_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ConfigError(f"Neprepoznat zapis vremena: '{value}'")


class Settings:
    """
    Omotac oko settings.yaml sa pristupom kroz tackastu putanju.

    Primer:
        settings = Settings.load()
        prag = settings.get("detectors.d1_leak_burst.leak_min_lph", 8.0)
        baterija = settings.section("battery")
    """

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        return cls(_read_yaml(path or SETTINGS_PATH))

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def section(self, name: str) -> dict[str, Any]:
        value = self.data.get(name, {})
        return value if isinstance(value, dict) else {}

    def detector(self, detector_id: str) -> dict[str, Any]:
        return self.section("detectors").get(detector_id, {})

    def mode_intervals(self, mode: str) -> tuple[int, int]:
        """Vraca (interval merenja, interval javljanja) u minutima za dati rezim."""
        entry = self.section("device_modes").get(mode, {})
        return int(entry.get("sample_min", 15)), int(entry.get("report_min", 360))

    @property
    def sim_start(self) -> datetime:
        return parse_datetime(self.get("simulation.start", "2025-06-01T00:00"))

    @property
    def sim_duration(self):
        return parse_duration(self.get("simulation.duration", "14d"))

    @property
    def sim_step(self):
        return parse_duration(self.get("simulation.step", "15m"))

    @property
    def seed(self) -> int:
        return int(self.get("simulation.seed", 42))

    def __repr__(self) -> str:
        return f"Settings({', '.join(self.data)})"


@dataclass
class MeterSpec:
    """
    Prosireni opis mernog mesta.

    Model Meter iz core nosi ono sto ide u bazu; ovde su dodati podaci
    potrebni samo simulaciji: koji obrazac potrosnje koristi i kolika
    mu je osnovna dnevna potrosnja.
    """

    meter: Meter
    profile: str = "residential"
    base_lpd: float = 0.0

    @property
    def meter_id(self) -> str:
        return self.meter.meter_id

    @property
    def is_inlet(self) -> bool:
        return self.meter.kind == MeterKind.ZONE_INLET


@dataclass
class NetworkRegistry:
    """Zone i merna mesta ucitani iz meters.yaml."""

    zones: list[Zone] = field(default_factory=list)
    specs: list[MeterSpec] = field(default_factory=list)

    @property
    def meters(self) -> list[Meter]:
        return [spec.meter for spec in self.specs]

    @property
    def consumer_specs(self) -> list[MeterSpec]:
        """Sva merna mesta osim ulaznih brojila zone."""
        return [spec for spec in self.specs if not spec.is_inlet]

    @property
    def inlet_specs(self) -> list[MeterSpec]:
        return [spec for spec in self.specs if spec.is_inlet]

    def by_id(self, meter_id: str) -> MeterSpec | None:
        for spec in self.specs:
            if spec.meter_id == meter_id:
                return spec
        return None

    def by_zone(self, zone_id: str) -> list[MeterSpec]:
        return [spec for spec in self.specs if spec.meter.zone_id == zone_id]

    def zone(self, zone_id: str) -> Zone | None:
        for zone in self.zones:
            if zone.zone_id == zone_id:
                return zone
        return None

    def node_to_meter(self) -> dict[str, str]:
        """Preslikavanje cvora hidraulickog modela u identifikator brojila."""
        return {spec.meter.node: spec.meter_id for spec in self.specs}

    @property
    def zone_ids(self) -> list[str]:
        return [z.zone_id for z in self.zones]

    def __len__(self) -> int:
        return len(self.specs)


def load_registry(path: Path | None = None) -> NetworkRegistry:
    """Ucitava zone i merna mesta iz meters.yaml."""
    data = _read_yaml(path or METERS_PATH)

    zones = [
        Zone(
            zone_id=item["zone_id"],
            name=item["name"],
            inlet_node=item["inlet_node"],
            nominal_pressure_bar=float(item.get("nominal_pressure_bar", 3.5)),
            target_pressure_bar=float(item.get("target_pressure_bar", 3.5)),
            population=int(item.get("population", 0)),
            note=item.get("note", ""),
        )
        for item in data.get("zones", [])
    ]

    specs: list[MeterSpec] = []
    for item in data.get("meters", []):
        meter = Meter(
            meter_id=item["meter_id"],
            zone_id=item["zone_id"],
            kind=MeterKind.parse(item["kind"]),
            node=item["node"],
            latitude=float(item.get("latitude", 0.0)),
            longitude=float(item.get("longitude", 0.0)),
            address=item.get("address", ""),
            link=LinkTechnology.parse(item.get("link", "nb_iot")),
            has_valve=bool(item.get("has_valve", True)),
            has_quality_sensors=bool(item.get("has_quality_sensors", False)),
            nominal_flow_lph=float(item.get("nominal_flow_lph", 1600.0)),
            household_size=int(item.get("household_size", 3)),
            tariff_id=item.get("tariff_id", "T1"),
        )
        specs.append(
            MeterSpec(
                meter=meter,
                profile=item.get("profile", "residential"),
                base_lpd=float(item.get("base_lpd", 0.0)),
            )
        )

    if not zones or not specs:
        raise ConfigError("meters.yaml je prazan — pokreni: python config/build_network.py")

    return NetworkRegistry(zones=zones, specs=specs)


def load_households(path: Path | None = None) -> dict[str, Any]:
    """Profili potrosnje po uredjajima u domacinstvu."""
    return _read_yaml(path or HOUSEHOLDS_PATH)


@dataclass
class Scenario:
    """Jedan scenario: parametri simulacije i spisak kvarova koji se ubacuju."""

    scenario_id: str
    name: str
    description: str = ""
    seed: int = 42
    start: datetime = field(default_factory=lambda: datetime(2025, 6, 1))
    duration_text: str = "14d"
    step_text: str = "15m"
    faults: list[InjectedFault] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    path: Path | None = None

    @property
    def duration(self):
        return parse_duration(self.duration_text)

    @property
    def step(self):
        return parse_duration(self.step_text)

    @property
    def end(self) -> datetime:
        return self.start + self.duration

    @property
    def total_steps(self) -> int:
        return int(self.duration.total_seconds() // self.step.total_seconds())

    @property
    def benign_count(self) -> int:
        """Broj mamaca — dogadjaja koji ne smeju da proizvedu alarm."""
        return sum(1 for f in self.faults if f.fault.is_benign)

    def targets(self) -> set[str]:
        return {f.target_id for f in self.faults}

    def summary(self) -> str:
        return (f"{self.name}: {len(self.faults)} dogadjaja "
                f"({self.benign_count} mamaca), {self.duration_text}")


def load_scenario(name: str, run_id: str = "", directory: Path | None = None) -> Scenario:
    """
    Ucitava scenario po imenu fajla, sa ili bez nastavka .yaml.

    Parametar run_id se upisuje u svaki kvar da bi zapisi u bazi bili
    vezani za tacno pokretanje.
    """
    directory = directory or SCENARIOS_DIR
    stem = name[:-5] if name.endswith(".yaml") else name
    path = directory / f"{stem}.yaml"
    if not path.exists():
        available = ", ".join(list_scenarios(directory))
        raise ConfigError(f"Scenario '{stem}' ne postoji. Dostupni: {available}")

    data = _read_yaml(path)
    start = parse_datetime(data.get("start", "2025-06-01T00:00"))

    faults: list[InjectedFault] = []
    for index, item in enumerate(data.get("faults") or [], start=1):
        try:
            fault_type = FaultType.parse(item["fault"])
        except (KeyError, ValueError) as exc:
            raise ConfigError(f"{path.name}, kvar #{index}: {exc}") from exc

        faults.append(
            InjectedFault(
                run_id=run_id,
                fault=fault_type,
                target_id=item["target"],
                start_ts=parse_datetime(item["start"]),
                end_ts=parse_datetime(item["end"]) if item.get("end") else None,
                magnitude=float(item.get("magnitude", 1.0)),
                params=item.get("params") or {},
                description=item.get("description", ""),
            )
        )

    return Scenario(
        scenario_id=data.get("id", stem),
        name=data.get("name", stem),
        description=(data.get("description") or "").strip(),
        seed=int(data.get("seed", 42)),
        start=start,
        duration_text=str(data.get("duration", "14d")),
        step_text=str(data.get("step", "15m")),
        faults=faults,
        notes=list(data.get("notes") or []),
        path=path,
    )


def list_scenarios(directory: Path | None = None) -> list[str]:
    directory = directory or SCENARIOS_DIR
    return sorted(p.stem for p in directory.glob("*.yaml"))


def scenario_catalog(directory: Path | None = None) -> list[dict[str, Any]]:
    """Spisak svih scenarija za padajuci meni na dashboardu."""
    catalog = []
    for stem in list_scenarios(directory):
        scenario = load_scenario(stem, directory=directory)
        catalog.append({
            "id": scenario.scenario_id,
            "naziv": scenario.name,
            "opis": scenario.description,
            "kvarova": len(scenario.faults),
            "mamaca": scenario.benign_count,
            "trajanje": scenario.duration_text,
            "koraka": scenario.total_steps,
        })
    return catalog


def validate_scenario(scenario: Scenario, registry: NetworkRegistry) -> list[str]:
    """
    Provera da meta svakog kvara postoji u mrezi.

    Vraca listu gresaka; prazna lista znaci da je sve u redu.
    """
    known = {spec.meter_id for spec in registry.specs} | set(registry.zone_ids)
    problems: list[str] = []

    for fault in scenario.faults:
        if fault.target_id not in known:
            problems.append(
                f"Kvar '{fault.fault.label}' cilja nepostojecu metu '{fault.target_id}'."
            )
        if fault.end_ts and fault.end_ts <= fault.start_ts:
            problems.append(f"Kvar '{fault.fault.label}' na '{fault.target_id}': kraj nije posle pocetka.")
        if fault.start_ts < scenario.start:
            problems.append(f"Kvar na '{fault.target_id}' pocinje pre pocetka simulacije.")
        if fault.start_ts > scenario.end:
            problems.append(f"Kvar na '{fault.target_id}' pocinje posle kraja simulacije.")

    return problems


@dataclass
class AppConfig:
    """Sve ucitano na jednom mestu — ovo koriste ostali moduli."""

    settings: Settings
    registry: NetworkRegistry
    households: dict[str, Any]
    inp_path: Path

    @classmethod
    def load(cls) -> "AppConfig":
        if not NETWORK_INP.exists():
            raise ConfigError(
                "Nedostaje config/network.inp — pokreni: python config/build_network.py"
            )
        return cls(
            settings=Settings.load(),
            registry=load_registry(),
            households=load_households(),
            inp_path=NETWORK_INP,
        )

    def scenario(self, name: str, run_id: str = "") -> Scenario:
        """Ucitava scenario i odmah ga proverava u odnosu na mrezu."""
        scenario = load_scenario(name, run_id=run_id)
        problems = validate_scenario(scenario, self.registry)
        if problems:
            raise ConfigError(
                f"Scenario '{name}' nije ispravan:\n  - " + "\n  - ".join(problems)
            )
        return scenario

    def __repr__(self) -> str:
        return (f"AppConfig(zona={len(self.registry.zones)}, "
                f"mernih mesta={len(self.registry)}, "
                f"scenarija={len(list_scenarios())})")
