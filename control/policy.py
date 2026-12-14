"""
AquaVigil / control / policy.py

Politika odlucivanja — sta sistem RADI kada nesto zakljuci.

Ulaz je hipoteza fuzionog sloja (rangirani uzroci sa poverenjem),
izlaz su odluke: alarm operateru, promena rezima uredjaja, komanda
ventilu, promena pritiska u zoni, zahtev za dodatnim merenjem.

Cetiri nacela:

  1. Rizik upravlja rasporedom javljanja. Uredjaj sa niskim rizikom
     javlja se retko i stedi bateriju; uredjaj pod sumnjom javlja se
     cesto. Baterija se trosi tamo gde sumnja postoji — i nigde drugde.

  2. Neizvesnost trazi podatke, ne alarm. Kada je presuda tesna
     (mala razlika prva dva uzroka), sistem ne uznemirava operatera,
     nego pojacava merenje da bi sledeca presuda bila bolja.

  3. Fizicka bezbednost ima prednost. Pucanje i povratni tok zatvaraju
     ventil automatski cim je poverenje dovoljno; sve ostalo ceka coveka.

  4. Nista se ne ponavlja bez razloga. Isti alarm se ne otvara dvaput,
     ista komanda se ne salje dok prethodna ceka, rezim se ne menja
     napred-nazad zbog sitnih oscilacija (histereza).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from core.enums import CauseType, CommandType, DeviceMode, Severity
from core.models import Hypothesis

# Koliko je koji uzrok ozbiljan (0..1) — mnozi se sa poverenjem u rizik.
CAUSE_WEIGHT: dict[CauseType, float] = {
    CauseType.NORMAL: 0.0,
    CauseType.VACATION: 0.0,
    CauseType.HOUSEHOLD_LEAK: 0.45,
    CauseType.PIPE_BURST: 1.0,
    CauseType.NETWORK_LEAK: 0.8,
    CauseType.METER_TAMPERING: 0.7,
    CauseType.ILLEGAL_CONNECTION: 0.7,
    CauseType.STUCK_METER: 0.5,
    CauseType.CALIBRATION_DRIFT: 0.4,
    CauseType.BATTERY_FAILURE: 0.35,
    CauseType.COMM_FAILURE: 0.3,
    CauseType.BACKFLOW: 1.0,
    CauseType.WATER_QUALITY: 0.6,
    CauseType.PRESSURE_ANOMALY: 0.5,
    CauseType.UNKNOWN: 0.2,
}

CAUSE_SEVERITY: dict[CauseType, Severity] = {
    CauseType.PIPE_BURST: Severity.CRITICAL,
    CauseType.BACKFLOW: Severity.CRITICAL,
    CauseType.NETWORK_LEAK: Severity.HIGH,
    CauseType.METER_TAMPERING: Severity.HIGH,
    CauseType.ILLEGAL_CONNECTION: Severity.HIGH,
    CauseType.WATER_QUALITY: Severity.HIGH,
    CauseType.HOUSEHOLD_LEAK: Severity.MEDIUM,
    CauseType.STUCK_METER: Severity.MEDIUM,
    CauseType.CALIBRATION_DRIFT: Severity.MEDIUM,
    CauseType.PRESSURE_ANOMALY: Severity.MEDIUM,
    CauseType.BATTERY_FAILURE: Severity.LOW,
    CauseType.COMM_FAILURE: Severity.LOW,
    CauseType.VACATION: Severity.INFO,
    CauseType.NORMAL: Severity.INFO,
    CauseType.UNKNOWN: Severity.LOW,
}

MODE_ORDER = [DeviceMode.SLEEP, DeviceMode.ECO, DeviceMode.NORMAL, DeviceMode.VIGILANT, DeviceMode.ALERT]


@dataclass
class Decision:
    """Jedna odluka politike, sa razlogom — trag odlucivanja je deo proizvoda."""

    kind: str                         # 'alarm' | 'mode' | 'valve' | 'pressure' | 'diagnostic' | 'resolve'
    target_id: str
    reason: str
    ts: datetime
    cause: CauseType | None = None
    severity: Severity | None = None
    confidence: float = 0.0
    command: CommandType | None = None
    params: dict[str, Any] = field(default_factory=dict)
    hypothesis_id: str | None = None


@dataclass
class SubjectState:
    """Sta kontrolni sloj pamti o svakom subjektu (brojilu ili zoni)."""

    risk: float = 0.0
    risk_ts: datetime | None = None
    mode: DeviceMode = DeviceMode.NORMAL
    mode_since: datetime | None = None
    valve_closed_by_us: bool = False
    valve_closed_ts: datetime | None = None
    last_diagnostic: datetime | None = None
    last_cause: CauseType | None = None
    last_confidence: float = 0.0
    battery_pct: float = 100.0


class ControlPolicy:

    RISK_HALF_LIFE_H = 12.0          # rizik bez novih dokaza opada na pola za 12 h
    MODE_HOLD_H = 3.0                # rezim se ne spusta pre isteka ovog vremena (histereza)
    ECO_AFTER_H = 48.0               # u stedljivi rezim tek posle ovoliko sati bez ikakvog rizika
    DIAGNOSTIC_EVERY_H = 24.0
    VALVE_REOPEN_AFTER_H = 2.0

    def __init__(self, settings: Any) -> None:
        cfg = settings.section("control")
        fusion = settings.section("fusion")
        self.enabled = bool(cfg.get("enabled", True))
        self.auto_close = bool(cfg.get("auto_close_valve", True))
        self.auto_close_causes = {CauseType.parse(c) for c in cfg.get("auto_close_causes", ["pipe_burst", "backflow"])}
        self.auto_close_conf = float(cfg.get("auto_close_min_confidence", 0.75))
        self.risk_to_mode = [(float(r["max_risk"]), DeviceMode.parse(r["mode"])) for r in cfg.get("risk_to_mode", [])]
        self.battery_override = float(cfg.get("battery_override_pct", 8.0))
        self.pressure_opt = bool(cfg.get("pressure_optimization", True))
        self.pressure_min = float(cfg.get("pressure_min_bar", 2.2))
        self.min_conf_alarm = float(fusion.get("min_confidence_for_alarm", 0.55))
        self.min_margin = float(fusion.get("min_margin", 0.10))
        self.states: dict[str, SubjectState] = {}

    def state(self, subject_id: str) -> SubjectState:
        return self.states.setdefault(subject_id, SubjectState())

    # -- rizik ------------------------------------------------------------------

    def decayed_risk(self, st: SubjectState, now: datetime) -> float:
        if st.risk_ts is None:
            return 0.0
        hours = (now - st.risk_ts).total_seconds() / 3600.0
        return st.risk * math.pow(0.5, hours / self.RISK_HALF_LIFE_H)

    def risk_from(self, hypothesis: Hypothesis) -> float:
        """Rizik = zbir (verovatnoca uzroka x tezina uzroka) po rangiranoj listi."""
        total = 0.0
        for score in hypothesis.ranking:
            total += score.pignistic * CAUSE_WEIGHT.get(score.cause, 0.2)
        return max(0.0, min(1.0, total))

    def mode_for_risk(self, risk: float, battery_pct: float) -> DeviceMode:
        if battery_pct <= self.battery_override:
            return DeviceMode.SLEEP
        for max_risk, mode in self.risk_to_mode:
            if risk < max_risk:
                return mode
        return DeviceMode.ALERT

    # -- glavna odluka ----------------------------------------------------------

    def evaluate(self, hypothesis: Hypothesis, now: datetime, has_open_alarm: bool,
                 has_valve: bool = True) -> list[Decision]:
        if not self.enabled:
            return []
        decisions: list[Decision] = []
        subject = hypothesis.subject_id
        st = self.state(subject)
        cause = hypothesis.top_cause
        conf = hypothesis.confidence
        margin = hypothesis.margin

        # 1) rizik: novi dokaz podize, vreme spusta
        new_risk = self.risk_from(hypothesis)
        st.risk = max(new_risk, self.decayed_risk(st, now))
        st.risk_ts = now
        st.last_cause, st.last_confidence = cause, conf

        # 2) uredno stanje: zatvaranje alarma, otvaranje ventila, spustanje rezima
        if cause in (CauseType.NORMAL, CauseType.VACATION) and conf >= 0.6:
            if has_open_alarm:
                decisions.append(Decision("resolve", subject, f"Presuda: {cause.label} ({conf:.0%})", now,
                                          cause=cause, confidence=conf, hypothesis_id=hypothesis.hypothesis_id))
            if st.valve_closed_by_us and st.valve_closed_ts and (now - st.valve_closed_ts) >= timedelta(hours=self.VALVE_REOPEN_AFTER_H):
                decisions.append(Decision("valve", subject, "Uzrok zatvaranja vise nije prisutan", now,
                                          command=CommandType.OPEN_VALVE, confidence=conf,
                                          hypothesis_id=hypothesis.hypothesis_id))
                st.valve_closed_by_us = False
            st.risk = min(st.risk, 0.1)
            decisions.extend(self._mode_decision(st, subject, now, hypothesis))
            return decisions

        # Mala razlika izmedju prva dva uzroka nije prepreka ako oba traze isti
        # postupak: operateru je svejedno da li je brojilo zaglavljeno ili je
        # neko stavio magnet — u oba slucaja ekipa izlazi na teren.
        runner = hypothesis.runner_up
        same_action = (runner is not None
                       and runner.requires_field_visit == cause.requires_field_visit
                       and CAUSE_SEVERITY.get(runner, Severity.MEDIUM).rank >= CAUSE_SEVERITY.get(cause, Severity.MEDIUM).rank - 1)
        confident = conf >= self.min_conf_alarm and (margin >= self.min_margin or same_action)

        # 3) fizicka bezbednost: ventil pre svega
        if (self.auto_close and has_valve and cause in self.auto_close_causes
                and conf >= self.auto_close_conf and not st.valve_closed_by_us):
            decisions.append(Decision("valve", subject, f"{cause.label} sa poverenjem {conf:.0%} — automatsko zatvaranje",
                                      now, cause=cause, severity=Severity.CRITICAL, confidence=conf,
                                      command=CommandType.CLOSE_VALVE, hypothesis_id=hypothesis.hypothesis_id))
            st.valve_closed_by_us = True
            st.valve_closed_ts = now
            st.risk = 1.0

        # 4) alarm operateru
        if confident and not has_open_alarm and cause not in (CauseType.NORMAL, CauseType.VACATION):
            decisions.append(Decision("alarm", subject, self._alarm_reason(hypothesis), now,
                                      cause=cause, severity=CAUSE_SEVERITY.get(cause, Severity.MEDIUM),
                                      confidence=conf, hypothesis_id=hypothesis.hypothesis_id))

        # 5) neizvesnost: trazi podatke umesto alarma
        if not confident and 0.30 <= conf and margin < self.min_margin + 0.05 and not same_action:
            st.risk = max(st.risk, 0.5)                       # bar VIGILANT
            due = st.last_diagnostic is None or (now - st.last_diagnostic) >= timedelta(hours=self.DIAGNOSTIC_EVERY_H)
            if due and hypothesis.subject_kind == "meter":
                st.last_diagnostic = now
                runner = hypothesis.runner_up.label if hypothesis.runner_up else "?"
                decisions.append(Decision("diagnostic", subject,
                                          f"Tesna presuda: {cause.label} {conf:.0%} naspram {runner} — trazi se dodatno merenje",
                                          now, cause=cause, confidence=conf, command=CommandType.REQUEST_DIAGNOSTIC,
                                          hypothesis_id=hypothesis.hypothesis_id))

        # 6) rezim uredjaja prema riziku
        decisions.extend(self._mode_decision(st, subject, now, hypothesis))
        return decisions

    def _mode_decision(self, st: SubjectState, subject: str, now: datetime,
                       hypothesis: Hypothesis | None) -> list[Decision]:
        if hypothesis is not None and hypothesis.subject_kind != "meter":
            return []
        target = self.mode_for_risk(st.risk, st.battery_pct)
        if target == st.mode:
            return []
        # histereza: spustanje rezima ceka MODE_HOLD_H, podizanje je trenutno
        lowering = MODE_ORDER.index(target) < MODE_ORDER.index(st.mode)
        if lowering and st.mode_since and (now - st.mode_since) < timedelta(hours=self.MODE_HOLD_H):
            return []
        if target == DeviceMode.ECO and st.mode != DeviceMode.SLEEP:
            quiet_since = st.risk_ts or st.mode_since
            if quiet_since is None or (now - quiet_since) < timedelta(hours=self.ECO_AFTER_H):
                return []
        previous = st.mode
        st.mode, st.mode_since = target, now
        reason = (f"Rizik {st.risk:.2f} -> rezim {target.label.lower()} (bio {previous.label.lower()})"
                  if st.battery_pct > self.battery_override
                  else f"Baterija {st.battery_pct:.0f}% ispod {self.battery_override:.0f}% — stedljivi rezim bez obzira na rizik")
        return [Decision("mode", subject, reason, now, command=CommandType.SET_DEVICE_MODE,
                         params={"mode": target.value}, confidence=st.risk,
                         hypothesis_id=hypothesis.hypothesis_id if hypothesis else None)]

    def register(self, subject_id: str, now: datetime) -> None:
        """Uredjaj bez ijedne hipoteze: rizik nula, u stedljivi rezim posle ECO_AFTER_H."""
        st = self.state(subject_id)
        if st.mode_since is None:
            st.mode_since = now

    def tick(self, now: datetime, battery: dict[str, float],
             risk_floor: dict[str, float] | None = None) -> list[Decision]:
        """
        Periodicno: opadanje rizika i spustanje rezima kada se stanje smiri.

        `risk_floor` daje najnizi dozvoljeni rizik po uredjaju — npr. svi uredjaji
        u zoni sa otvorenim alarmom gubitka ostaju pod pojacanim nadzorom dok
        alarm traje, bez ponovnog dizanja i spustanja.
        """
        decisions: list[Decision] = []
        risk_floor = risk_floor or {}
        for subject, st in self.states.items():
            if subject in battery:
                st.battery_pct = battery[subject]
            if st.risk_ts is not None:
                st.risk = self.decayed_risk(st, now)
                if st.risk < 0.02:
                    st.risk = 0.0          # zaboravlja se: risk_ts ostaje kao "poslednji put pod sumnjom"
                else:
                    st.risk_ts = now
            floor = risk_floor.get(subject, 0.0)
            if floor > st.risk:
                st.risk = floor
                st.risk_ts = now
            if subject.startswith("VM-"):
                decisions.extend(self._mode_decision(st, subject, now, None))
        return decisions

    # -- pritisak ---------------------------------------------------------------

    def pressure_decision(self, zone_id: str, recommendation: dict[str, Any], now: datetime,
                          zone_alarm_active: bool, current_target: float, nominal: float) -> Decision | None:
        if not self.pressure_opt:
            return None
        if zone_alarm_active:
            if abs(current_target - nominal) > 0.05:
                return Decision("pressure", zone_id, "Aktivan dogadjaj u zoni — pritisak vracen na neregulisani", now,
                                command=CommandType.SET_ZONE_PRESSURE, params={"target_bar": round(nominal, 2)})
            return None
        reduction = float(recommendation.get("moguce_spustanje_bar", 0.0))
        target = float(recommendation.get("ciljni_bar", current_target))
        if reduction >= 0.2 and target >= self.pressure_min and abs(target - current_target) >= 0.15:
            saving = recommendation.get("ocekivano_smanjenje_curenja_%", 0.0)
            return Decision("pressure", zone_id,
                            f"Nocni minimum {recommendation.get('min_bar_24h')} bar dozvoljava spustanje za "
                            f"{reduction:.1f} bar; ocekivano smanjenje curenja {saving}%",
                            now, command=CommandType.SET_ZONE_PRESSURE,
                            params={"target_bar": round(target, 2), "reduction_bar": reduction, "leak_saving_pct": saving})
        return None

    # -- pomocno ----------------------------------------------------------------

    @staticmethod
    def _alarm_reason(h: Hypothesis) -> str:
        runner = f"; sledeci kandidat {h.runner_up.label} ({h.ranking[1].pignistic:.0%})" if h.runner_up else ""
        why = "; ".join(h.explanation[:2]) if h.explanation else ""
        return f"{h.top_cause.label} ({h.confidence:.0%}){runner}. {why}".strip()

    def overview(self) -> list[dict[str, Any]]:
        return [
            {"subjekt": s, "rizik": round(st.risk, 3), "rezim": st.mode.value,
             "uzrok": st.last_cause.value if st.last_cause else None,
             "poverenje": round(st.last_confidence, 3), "ventil_zatvoren": st.valve_closed_by_us}
            for s, st in sorted(self.states.items())
        ]
