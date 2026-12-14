"""
AquaVigil — IoT sistem za daljinsko ocitavanje vodomera.

Paket `core` sadrzi temelje na koje se oslanjaju svi ostali moduli:
  * enums   — zajednicki recnik pojmova (uzroci, kvarovi, komande, teme)
  * models  — podatkovni modeli koji putuju kroz sistem
  * clock   — simulacioni sat, izvor virtuelnog vremena
  * bus     — magistrala dogadjaja koja povezuje module bez sprezanja

Nijedan modul iz `core` ne uvozi ostale delove projekta, cime se
sprecavaju kruzne zavisnosti.
"""

from .enums import (
    FAULT_TO_CAUSE,
    FRAME_OF_DISCERNMENT,
    AlarmStatus,
    CauseType,
    CommandStatus,
    CommandType,
    DetectorId,
    DetectorScope,
    DeviceMode,
    FaultType,
    LinkTechnology,
    MeterKind,
    ReadingQuality,
    RunStatus,
    Severity,
    Topic,
    ValveState,
)
from .models import (
    Alarm,
    CauseScore,
    Command,
    DeviceState,
    Evidence,
    Hypothesis,
    InjectedFault,
    Meter,
    Reading,
    Run,
    Zone,
    ZoneSnapshot,
    decode_causes,
    encode_causes,
    new_id,
    rows_of,
)
from .clock import (
    SimulationClock,
    Tick,
    night_window,
    parse_duration,
    steps_per_day,
    steps_per_hours,
)
from .bus import Event, EventBus, Recorder, default_bus

__version__ = "0.1.0"
__all__ = [
    # enums
    "AlarmStatus", "CauseType", "CommandStatus", "CommandType", "DetectorId",
    "DetectorScope", "DeviceMode", "FaultType", "LinkTechnology", "MeterKind",
    "ReadingQuality", "RunStatus", "Severity", "Topic", "ValveState",
    "FAULT_TO_CAUSE", "FRAME_OF_DISCERNMENT",
    # models
    "Alarm", "CauseScore", "Command", "DeviceState", "Evidence", "Hypothesis",
    "InjectedFault", "Meter", "Reading", "Run", "Zone", "ZoneSnapshot",
    "decode_causes", "encode_causes", "new_id", "rows_of",
    # clock
    "SimulationClock", "Tick", "night_window", "parse_duration",
    "steps_per_day", "steps_per_hours",
    # bus
    "Event", "EventBus", "Recorder", "default_bus",
]
