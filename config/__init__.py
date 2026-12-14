"""
AquaVigil / config

Konfiguracija sistema: podesavanja, model mreze, profili potrosnje i scenariji.

  * settings.yaml      — svi parametri sistema
  * network.inp        — EPANET model mreze (generise build_network.py)
  * meters.yaml        — registar zona i mernih mesta
  * households.yaml    — profili potrosnje po uredjajima
  * scenarios/         — testni scenariji sa poznatom istinom
  * loader.py          — ucitavanje i provera svega navedenog
"""

from .loader import (
    CONFIG_DIR,
    NETWORK_INP,
    SCENARIOS_DIR,
    AppConfig,
    ConfigError,
    MeterSpec,
    NetworkRegistry,
    Scenario,
    Settings,
    list_scenarios,
    load_households,
    load_registry,
    load_scenario,
    parse_datetime,
    scenario_catalog,
    validate_scenario,
)

__all__ = [
    "AppConfig", "ConfigError", "Settings", "NetworkRegistry", "MeterSpec", "Scenario",
    "load_registry", "load_households", "load_scenario", "list_scenarios",
    "scenario_catalog", "validate_scenario", "parse_datetime",
    "CONFIG_DIR", "NETWORK_INP", "SCENARIOS_DIR",
]
