"""
AquaVigil / detectors

Osam analitickih modula. Svaki poredi izmereno sa ocekivanim iz
digitalnog blizanca i emituje DOKAZ — raspodelu mase uverenja po
skupovima hipoteza — a ne presudu. Presudu donosi fuzioni sloj.

  D1 curenje i pucanje        D5 energija baterije
  D2 kradja i manipulacija    D6 kvalitet vode i povratni tok
  D3 zonski bilans            D7 ispravnost brojila
  D4 prognoza i obracun       D8 pritisak i optimizacija
"""

from .base import Detector, DetectorContext, DetectorSuite, normalize_masses, saturate, subset
from .d1_curenje_pucanje import LeakBurstDetector
from .d2_kradja_manipulacija import TheftTamperDetector
from .d3_zonski_bilans import ZoneBalanceDetector
from .d4_prognoza_obracun import ForecastBillingDetector
from .d5_energija import EnergyDetector
from .d6_kvalitet_vode import WaterQualityDetector
from .d7_kvar_brojila import MeterHealthDetector
from .d8_pritisak import PressureDetector

__all__ = [
    "Detector", "DetectorContext", "DetectorSuite", "normalize_masses", "saturate", "subset",
    "LeakBurstDetector", "TheftTamperDetector", "ZoneBalanceDetector", "ForecastBillingDetector",
    "EnergyDetector", "WaterQualityDetector", "MeterHealthDetector", "PressureDetector",
]
