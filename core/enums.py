"""
AquaVigil / core / enums.py

Centralni recnik pojmova celog sistema.

Svaki modul (simulacija, detektori, fuzija, kontrola, dashboard) koristi
iskljucivo ove nabrojive tipove umesto slobodnih stringova. Time se
sprecava da detektor emituje uzrok koji fuzioni sloj ne prepoznaje.

Sve vrednosti su tekstualne da bi mogle direktno da se upisu u SQLite
i procitaju nazad bez konverzije.
"""

from __future__ import annotations

from enum import Enum


class TextEnum(str, Enum):
    """Osnova za sve nabrojive tipove: ponasa se i kao string i kao enum."""

    def __str__(self) -> str:
        return self.value

    @classmethod
    def values(cls) -> list[str]:
        return [member.value for member in cls]

    @classmethod
    def parse(cls, raw: "str | TextEnum") -> "TextEnum":
        """Bezbedno pretvaranje vrednosti iz baze nazad u enum."""
        if isinstance(raw, cls):
            return raw
        try:
            return cls(raw)
        except ValueError as exc:
            raise ValueError(f"Nepoznata vrednost '{raw}' za {cls.__name__}") from exc


# ---------------------------------------------------------------------------
# 1. UZROCI  —  ono o cemu fuzioni sloj donosi odluku
# ---------------------------------------------------------------------------

class CauseType(TextEnum):
    """
    Iscrpan skup hipoteza o uzroku odstupanja.

    Ovo je "okvir raspoznavanja" (frame of discernment) za Dempster-Shafer
    fuziju: elementi moraju biti medjusobno iskljucivi i zajedno pokrivati
    sve moguce ishode.
    """

    NORMAL = "normal"                          # nema odstupanja
    VACATION = "vacation"                      # korisnik odsutan, nulta potrosnja je legitimna
    HOUSEHOLD_LEAK = "household_leak"          # curenje u internoj instalaciji korisnika
    PIPE_BURST = "pipe_burst"                  # pucanje cevi, nagli veliki protok
    NETWORK_LEAK = "network_leak"              # gubitak u distributivnoj mrezi (pre brojila)
    METER_TAMPERING = "meter_tampering"        # magnet, mehanicka manipulacija brojilom
    ILLEGAL_CONNECTION = "illegal_connection"  # neovlasceni prikljucak, obilazak brojila
    STUCK_METER = "stuck_meter"                # zaglavljen mehanizam, brojilo ne broji
    CALIBRATION_DRIFT = "calibration_drift"    # brojilo meri, ali sistematski pogresno
    BATTERY_FAILURE = "battery_failure"        # uredjaj utihnuo zbog baterije
    COMM_FAILURE = "comm_failure"              # gubitak veze, uredjaj ispravan
    BACKFLOW = "backflow"                      # povratni tok, rizik od kontaminacije
    WATER_QUALITY = "water_quality"            # odstupanje mutnoce / temperature
    PRESSURE_ANOMALY = "pressure_anomaly"      # neispravan pritisak u zoni
    UNKNOWN = "unknown"                        # sistem ne moze da se opredeli

    @property
    def label(self) -> str:
        """Naziv za prikaz na dashboardu."""
        return _CAUSE_LABELS[self]

    @property
    def is_loss(self) -> bool:
        """Da li uzrok proizvodi vodu koja se ne naplacuje (NRW)."""
        return self in {
            CauseType.HOUSEHOLD_LEAK,
            CauseType.PIPE_BURST,
            CauseType.NETWORK_LEAK,
            CauseType.METER_TAMPERING,
            CauseType.ILLEGAL_CONNECTION,
            CauseType.STUCK_METER,
            CauseType.CALIBRATION_DRIFT,
        }

    @property
    def requires_field_visit(self) -> bool:
        """Da li uzrok zahteva izlazak ekipe na teren."""
        return self in {
            CauseType.PIPE_BURST,
            CauseType.NETWORK_LEAK,
            CauseType.METER_TAMPERING,
            CauseType.ILLEGAL_CONNECTION,
            CauseType.STUCK_METER,
            CauseType.BACKFLOW,
        }


_CAUSE_LABELS: dict[CauseType, str] = {
    CauseType.NORMAL: "Uredno stanje",
    CauseType.VACATION: "Odsustvo korisnika",
    CauseType.HOUSEHOLD_LEAK: "Curenje kod korisnika",
    CauseType.PIPE_BURST: "Pucanje cevi",
    CauseType.NETWORK_LEAK: "Gubitak u mrezi",
    CauseType.METER_TAMPERING: "Manipulacija brojilom",
    CauseType.ILLEGAL_CONNECTION: "Neovlasceni prikljucak",
    CauseType.STUCK_METER: "Zaglavljeno brojilo",
    CauseType.CALIBRATION_DRIFT: "Drift kalibracije",
    CauseType.BATTERY_FAILURE: "Prazna baterija",
    CauseType.COMM_FAILURE: "Prekid komunikacije",
    CauseType.BACKFLOW: "Povratni tok",
    CauseType.WATER_QUALITY: "Odstupanje kvaliteta vode",
    CauseType.PRESSURE_ANOMALY: "Anomalija pritiska",
    CauseType.UNKNOWN: "Neutvrdjeno",
}

#: Skup hipoteza koje fuzioni sloj razmatra (bez UNKNOWN, koji je izlaz a ne hipoteza).
FRAME_OF_DISCERNMENT: frozenset[CauseType] = frozenset(
    c for c in CauseType if c is not CauseType.UNKNOWN
)


# ---------------------------------------------------------------------------
# 2. KVAROVI  —  ono sto scenario injektor ubacuje u simulaciju
# ---------------------------------------------------------------------------

class FaultType(TextEnum):
    """
    Dogadjaji koje scenario moze da ubaci u simulaciju.

    Vazno: ovo je "prava istina" i cuva se u tabeli injected_faults,
    kojoj detektori nemaju pristup. Sluzi iskljucivo za merenje tacnosti.
    """

    HOUSEHOLD_LEAK = "household_leak"            # trajno malo curenje kod korisnika
    PIPE_BURST = "pipe_burst"                    # nagli veliki protok
    NETWORK_LEAK = "network_leak"                # curenje na deonici mreze
    MAGNET_TAMPER = "magnet_tamper"              # magnet zaustavlja/usporava brojilo
    METER_BYPASS = "meter_bypass"                # obilazni vod oko brojila
    REVERSE_FLOW = "reverse_flow"                # namerno obrnut smer
    STUCK_METER = "stuck_meter"                  # mehanizam zaglavljen
    CALIBRATION_DRIFT = "calibration_drift"      # postepeno odstupanje merenja
    BATTERY_DEPLETION = "battery_depletion"      # ubrzano praznjenje baterije
    COMM_BLACKOUT = "comm_blackout"              # ispad komunikacije
    BACKFLOW_EVENT = "backflow_event"            # povratni tok sa porastom mutnoce
    PRESSURE_SURGE = "pressure_surge"            # hidraulicki udar
    PRESSURE_DROP = "pressure_drop"              # pad pritiska u zoni
    VACATION = "vacation"                        # legitimna nulta potrosnja (mamac)
    HIGH_CONSUMPTION = "high_consumption"        # legitiman skok potrosnje (mamac)

    @property
    def label(self) -> str:
        return _FAULT_LABELS[self]

    @property
    def is_benign(self) -> bool:
        """Mamci: dogadjaji koji lice na kvar, a nisu kvar. Testiraju lazne alarme."""
        return self in {FaultType.VACATION, FaultType.HIGH_CONSUMPTION}


_FAULT_LABELS: dict[FaultType, str] = {
    FaultType.HOUSEHOLD_LEAK: "Curenje u instalaciji korisnika",
    FaultType.PIPE_BURST: "Pucanje cevi",
    FaultType.NETWORK_LEAK: "Curenje u distributivnoj mrezi",
    FaultType.MAGNET_TAMPER: "Magnet na brojilu",
    FaultType.METER_BYPASS: "Obilazni vod oko brojila",
    FaultType.REVERSE_FLOW: "Obrnut smer protoka",
    FaultType.STUCK_METER: "Zaglavljen mehanizam brojila",
    FaultType.CALIBRATION_DRIFT: "Drift kalibracije",
    FaultType.BATTERY_DEPLETION: "Ubrzano praznjenje baterije",
    FaultType.COMM_BLACKOUT: "Ispad komunikacije",
    FaultType.BACKFLOW_EVENT: "Povratni tok",
    FaultType.PRESSURE_SURGE: "Hidraulicki udar",
    FaultType.PRESSURE_DROP: "Pad pritiska u zoni",
    FaultType.VACATION: "Odsustvo korisnika (mamac)",
    FaultType.HIGH_CONSUMPTION: "Povecana potrosnja (mamac)",
}

#: Preslikavanje ubacenog kvara u ocekivani uzrok — osnova za matricu konfuzije.
FAULT_TO_CAUSE: dict[FaultType, CauseType] = {
    FaultType.HOUSEHOLD_LEAK: CauseType.HOUSEHOLD_LEAK,
    FaultType.PIPE_BURST: CauseType.PIPE_BURST,
    FaultType.NETWORK_LEAK: CauseType.NETWORK_LEAK,
    FaultType.MAGNET_TAMPER: CauseType.METER_TAMPERING,
    FaultType.METER_BYPASS: CauseType.ILLEGAL_CONNECTION,
    FaultType.REVERSE_FLOW: CauseType.METER_TAMPERING,
    FaultType.STUCK_METER: CauseType.STUCK_METER,
    FaultType.CALIBRATION_DRIFT: CauseType.CALIBRATION_DRIFT,
    FaultType.BATTERY_DEPLETION: CauseType.BATTERY_FAILURE,
    FaultType.COMM_BLACKOUT: CauseType.COMM_FAILURE,
    FaultType.BACKFLOW_EVENT: CauseType.BACKFLOW,
    FaultType.PRESSURE_SURGE: CauseType.PRESSURE_ANOMALY,
    FaultType.PRESSURE_DROP: CauseType.PRESSURE_ANOMALY,
    FaultType.VACATION: CauseType.VACATION,
    FaultType.HIGH_CONSUMPTION: CauseType.NORMAL,
}


# ---------------------------------------------------------------------------
# 3. DETEKTORI
# ---------------------------------------------------------------------------

class DetectorId(TextEnum):
    """Osam analitickih modula. Svaki emituje dokaz, nijedan ne donosi presudu."""

    D1_LEAK_BURST = "d1_leak_burst"
    D2_THEFT_TAMPER = "d2_theft_tamper"
    D3_ZONE_BALANCE = "d3_zone_balance"
    D4_FORECAST_BILLING = "d4_forecast_billing"
    D5_ENERGY = "d5_energy"
    D6_WATER_QUALITY = "d6_water_quality"
    D7_METER_HEALTH = "d7_meter_health"
    D8_PRESSURE = "d8_pressure"

    @property
    def label(self) -> str:
        return _DETECTOR_LABELS[self]

    @property
    def scope(self) -> "DetectorScope":
        """Da li detektor posmatra pojedinacno brojilo ili celu zonu."""
        return _DETECTOR_SCOPE[self]


class DetectorScope(TextEnum):
    METER = "meter"
    ZONE = "zone"
    NETWORK = "network"


_DETECTOR_LABELS: dict[DetectorId, str] = {
    DetectorId.D1_LEAK_BURST: "D1 — Curenje i pucanje",
    DetectorId.D2_THEFT_TAMPER: "D2 — Kradja i manipulacija",
    DetectorId.D3_ZONE_BALANCE: "D3 — Zonski bilans",
    DetectorId.D4_FORECAST_BILLING: "D4 — Prognoza i obracun",
    DetectorId.D5_ENERGY: "D5 — Energija baterije",
    DetectorId.D6_WATER_QUALITY: "D6 — Kvalitet vode",
    DetectorId.D7_METER_HEALTH: "D7 — Ispravnost brojila",
    DetectorId.D8_PRESSURE: "D8 — Pritisak u mrezi",
}

_DETECTOR_SCOPE: dict[DetectorId, DetectorScope] = {
    DetectorId.D1_LEAK_BURST: DetectorScope.METER,
    DetectorId.D2_THEFT_TAMPER: DetectorScope.METER,
    DetectorId.D3_ZONE_BALANCE: DetectorScope.ZONE,
    DetectorId.D4_FORECAST_BILLING: DetectorScope.METER,
    DetectorId.D5_ENERGY: DetectorScope.METER,
    DetectorId.D6_WATER_QUALITY: DetectorScope.METER,
    DetectorId.D7_METER_HEALTH: DetectorScope.METER,
    DetectorId.D8_PRESSURE: DetectorScope.ZONE,
}


# ---------------------------------------------------------------------------
# 4. OZBILJNOST I STANJA
# ---------------------------------------------------------------------------

class Severity(TextEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]

    @property
    def label(self) -> str:
        return _SEVERITY_LABELS[self]

    def __lt__(self, other: "Severity") -> bool:  # type: ignore[override]
        if not isinstance(other, Severity):
            return NotImplemented
        return self.rank < other.rank


_SEVERITY_RANK: dict[Severity, int] = {
    Severity.INFO: 0,
    Severity.LOW: 1,
    Severity.MEDIUM: 2,
    Severity.HIGH: 3,
    Severity.CRITICAL: 4,
}

_SEVERITY_LABELS: dict[Severity, str] = {
    Severity.INFO: "Informacija",
    Severity.LOW: "Nizak",
    Severity.MEDIUM: "Srednji",
    Severity.HIGH: "Visok",
    Severity.CRITICAL: "Kriticno",
}


class AlarmStatus(TextEnum):
    OPEN = "open"                  # aktivan, neobradjen
    ACKNOWLEDGED = "acknowledged"  # operater primio k znanju
    RESOLVED = "resolved"          # otklonjen
    DISMISSED = "dismissed"        # odbacen kao lazan


class MeterKind(TextEnum):
    """Tip mernog mesta — odredjuje profil potrosnje i ocekivane opsege."""

    HOUSEHOLD = "household"            # porodicna kuca
    APARTMENT = "apartment"            # stan u zgradi
    BUILDING_MAIN = "building_main"    # glavno brojilo zgrade
    COMMERCIAL = "commercial"          # lokal, ugostiteljstvo
    INDUSTRIAL = "industrial"          # proizvodni pogon
    PUBLIC = "public"                  # skola, ustanova
    ZONE_INLET = "zone_inlet"          # ulazno brojilo DMA zone

    @property
    def label(self) -> str:
        return _METER_KIND_LABELS[self]


_METER_KIND_LABELS: dict[MeterKind, str] = {
    MeterKind.HOUSEHOLD: "Porodicna kuca",
    MeterKind.APARTMENT: "Stan",
    MeterKind.BUILDING_MAIN: "Glavno brojilo zgrade",
    MeterKind.COMMERCIAL: "Poslovni prostor",
    MeterKind.INDUSTRIAL: "Industrija",
    MeterKind.PUBLIC: "Javna ustanova",
    MeterKind.ZONE_INLET: "Ulaz u zonu",
}


class DeviceMode(TextEnum):
    """Rezim rada uredjaja — menja ga kontrolni sloj na osnovu procenjenog rizika."""

    ECO = "eco"              # najredje javljanje, maksimalna stednja baterije
    NORMAL = "normal"        # podrazumevani rezim
    VIGILANT = "vigilant"    # povecan rizik, gusce uzorkovanje
    ALERT = "alert"          # potvrdjen dogadjaj, javljanje u skoro realnom vremenu
    SLEEP = "sleep"          # kriticno niska baterija, samo osnovno javljanje

    @property
    def label(self) -> str:
        return _DEVICE_MODE_LABELS[self]


_DEVICE_MODE_LABELS: dict[DeviceMode, str] = {
    DeviceMode.ECO: "Stedljivi",
    DeviceMode.NORMAL: "Uobicajeni",
    DeviceMode.VIGILANT: "Pojacan nadzor",
    DeviceMode.ALERT: "Uzbuna",
    DeviceMode.SLEEP: "Minimalni",
}


class ValveState(TextEnum):
    OPEN = "open"
    CLOSED = "closed"
    THROTTLED = "throttled"   # delimicno zatvoren
    FAULT = "fault"           # ventil ne odgovara na komandu


# ---------------------------------------------------------------------------
# 5. KOMANDE  —  povratna sprega ka uredjajima
# ---------------------------------------------------------------------------

class CommandType(TextEnum):
    CLOSE_VALVE = "close_valve"
    OPEN_VALVE = "open_valve"
    THROTTLE_VALVE = "throttle_valve"
    SET_DEVICE_MODE = "set_device_mode"          # menja raspored javljanja i uzorkovanja
    SET_ZONE_PRESSURE = "set_zone_pressure"      # regulacija pritiska po zoni
    REQUEST_DIAGNOSTIC = "request_diagnostic"    # vanredno detaljno ocitavanje
    ROTATE_KEY = "rotate_key"                    # zamena kriptografskog kljuca
    RESET_COUNTER = "reset_counter"

    @property
    def label(self) -> str:
        return _COMMAND_LABELS[self]


_COMMAND_LABELS: dict[CommandType, str] = {
    CommandType.CLOSE_VALVE: "Zatvori ventil",
    CommandType.OPEN_VALVE: "Otvori ventil",
    CommandType.THROTTLE_VALVE: "Priguši ventil",
    CommandType.SET_DEVICE_MODE: "Promeni rezim uredjaja",
    CommandType.SET_ZONE_PRESSURE: "Podesi pritisak zone",
    CommandType.REQUEST_DIAGNOSTIC: "Zatrazi dijagnostiku",
    CommandType.ROTATE_KEY: "Zameni kljuc",
    CommandType.RESET_COUNTER: "Resetuj brojac",
}


class CommandStatus(TextEnum):
    PENDING = "pending"        # ceka sledeci kontakt sa uredjajem
    DELIVERED = "delivered"    # uredjaj primio
    EXECUTED = "executed"      # izvrseno, potvrdjeno
    FAILED = "failed"
    EXPIRED = "expired"        # uredjaj se nije javio na vreme


# ---------------------------------------------------------------------------
# 6. KVALITET PODATAKA I KOMUNIKACIJA
# ---------------------------------------------------------------------------

class ReadingQuality(TextEnum):
    """Ocena pouzdanosti pojedinacnog ocitavanja, dodeljuje je gateway."""

    GOOD = "good"
    ESTIMATED = "estimated"      # rekonstruisano jer paket nije stigao
    SUSPECT = "suspect"          # prosao CRC, ali vrednost je van ocekivanog opsega
    INVALID = "invalid"          # neispravan potpis ili CRC
    MISSING = "missing"          # ocekivano ocitavanje izostalo


class LinkTechnology(TextEnum):
    NB_IOT = "nb_iot"
    LORAWAN = "lorawan"
    WMBUS = "wmbus"
    LTE_M = "lte_m"

    @property
    def label(self) -> str:
        return _LINK_LABELS[self]


_LINK_LABELS: dict[LinkTechnology, str] = {
    LinkTechnology.NB_IOT: "NB-IoT",
    LinkTechnology.LORAWAN: "LoRaWAN",
    LinkTechnology.WMBUS: "wM-Bus",
    LinkTechnology.LTE_M: "LTE-M",
}


class RunStatus(TextEnum):
    """Stanje jednog pokretanja simulacije."""

    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    ABORTED = "aborted"


# ---------------------------------------------------------------------------
# 7. TEME DOGADJAJA NA INTERNOJ MAGISTRALI
# ---------------------------------------------------------------------------

class Topic(TextEnum):
    """
    Imena tema za core.bus.EventBus.

    Konvencija: 'oblast.dogadjaj'. Pretplatnik moze da koristi dzoker,
    na primer 'detector.*' za sve dokaze.
    """

    TICK = "clock.tick"
    HYDRAULICS_SOLVED = "sim.hydraulics"
    DEVICE_SAMPLED = "sim.device_sampled"
    FAULT_INJECTED = "sim.fault_injected"

    PACKET_SENT = "net.packet_sent"
    PACKET_LOST = "net.packet_lost"
    READING_STORED = "net.reading_stored"

    EVIDENCE_EMITTED = "detector.evidence"
    HYPOTHESIS_FORMED = "fusion.hypothesis"

    ALARM_RAISED = "control.alarm"
    COMMAND_ISSUED = "control.command"
    COMMAND_EXECUTED = "control.command_executed"

    RUN_STARTED = "run.started"
    RUN_FINISHED = "run.finished"
