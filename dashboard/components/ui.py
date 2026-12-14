"""
AquaVigil / dashboard / components / ui.py

Zajednicki delovi za sve stranice dashboarda.

Sve stranice koriste iste boje, isti izbor pokretanja i isto ucitavanje
podataka. Ucitavanje je kesirano po run_id, pa prelazak sa stranice na
stranicu ne cita bazu iznova.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
import streamlit as st

from config.loader import AppConfig, Settings
from core.enums import CauseType, Severity
from storage.repository import Store

# Boje po ozbiljnosti i po vrsti uzroka — iste na svim stranicama.
SEVERITY_COLOR = {
    "critical": "#c62828", "high": "#ef6c00", "medium": "#f9a825",
    "low": "#1b6ca8", "info": "#607d8b",
}
CAUSE_COLOR = {
    "pipe_burst": "#c62828", "backflow": "#ad1457", "network_leak": "#ef6c00",
    "household_leak": "#f9a825", "meter_tampering": "#6a1b9a", "illegal_connection": "#4527a0",
    "stuck_meter": "#00695c", "calibration_drift": "#00838f", "battery_failure": "#5d4037",
    "comm_failure": "#455a64", "water_quality": "#2e7d32", "pressure_anomaly": "#1565c0",
    "vacation": "#9e9e9e", "normal": "#43a047", "unknown": "#757575",
}
MODE_COLOR = {"sleep": "#9e9e9e", "eco": "#43a047", "normal": "#1b6ca8",
              "vigilant": "#f9a825", "alert": "#c62828"}

CSS = """
<style>
  .block-container { padding-top: 2.2rem; max-width: 1400px; }
  div[data-testid="stMetricValue"] { font-size: 1.5rem; }
  .av-znacka { display:inline-block; padding:2px 9px; border-radius:11px;
               color:#fff; font-size:11px; font-weight:600; letter-spacing:.3px; }
  .av-kutija { background:#fff; border:1px solid #e3e7ec; border-left:4px solid #1b6ca8;
               border-radius:6px; padding:12px 16px; margin:6px 0; }
  .av-kutija.kriticno { border-left-color:#c62828; }
  .av-nalaz { font-size:13px; color:#41505e; margin-top:4px; }
  .av-naslov { color:#10394f; }
</style>
"""


# ---------------------------------------------------------------------------
# Osnovno podesavanje stranice
# ---------------------------------------------------------------------------

def page_setup(title: str, icon: str = "💧", wide: bool = True) -> None:
    st.set_page_config(page_title=f"AquaVigil — {title}", page_icon=icon,
                       layout="wide" if wide else "centered")
    st.markdown(CSS, unsafe_allow_html=True)


@st.cache_resource(show_spinner=False)
def get_store() -> Store:
    return Store()


@st.cache_resource(show_spinner=False)
def get_config() -> AppConfig:
    return AppConfig.load()


@st.cache_resource(show_spinner=False)
def get_settings() -> Settings:
    return Settings.load()


# ---------------------------------------------------------------------------
# Izbor pokretanja
# ---------------------------------------------------------------------------

def run_selector(sidebar: bool = True) -> Any:
    """
    Padajuci izbor pokretanja u bocnoj traci. Izbor se pamti u sesiji, pa
    sve stranice prikazuju isto pokretanje.
    """
    store = get_store()
    runs = store.runs.list_all(limit=50)
    target = st.sidebar if sidebar else st

    if not runs:
        target.warning("Baza je prazna.")
        target.code("python run.py simulate 11_kombinovani --fresh")
        return None

    labels = {r.run_id: f"{r.scenario}  ·  {r.label or '—'}  ·  {r.run_id[-6:]}" for r in runs}
    saved = st.session_state.get("run_id")
    index = next((i for i, r in enumerate(runs) if r.run_id == saved), 0)

    chosen = target.selectbox("Pokretanje", options=[r.run_id for r in runs],
                              format_func=lambda rid: labels[rid], index=index)
    st.session_state["run_id"] = chosen
    run = next(r for r in runs if r.run_id == chosen)

    target.caption(f"Seme: {run.seed}  ·  korak: {run.step_minutes} min")
    if run.sim_start and run.sim_end:
        target.caption(f"{run.sim_start:%d.%m.%Y} — {run.sim_end:%d.%m.%Y}")
    return run


def require_run() -> Any:
    run = run_selector()
    if run is None:
        st.stop()
    return run


# ---------------------------------------------------------------------------
# Ucitavanje podataka (kesirano po run_id)
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def load_readings(run_id: str, meter_id: str | None = None) -> pd.DataFrame:
    df = get_store().readings.df(run_id, meter_id)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


@st.cache_data(show_spinner=False)
def load_balance(run_id: str) -> pd.DataFrame:
    df = get_store().zones.balance_df(run_id)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


@st.cache_data(show_spinner=False)
def load_states(run_id: str) -> pd.DataFrame:
    df = get_store().states.battery_df(run_id)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


@st.cache_data(show_spinner=False)
def load_alarms(run_id: str) -> pd.DataFrame:
    df = get_store().alarms.df(run_id)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


@st.cache_data(show_spinner=False)
def load_commands(run_id: str) -> pd.DataFrame:
    df = get_store().commands.df(run_id)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


@st.cache_data(show_spinner=False)
def load_hypotheses(run_id: str) -> pd.DataFrame:
    df = get_store().db.df(
        "SELECT hypothesis_id, ts, subject_id, subject_kind, top_cause, confidence, "
        "conflict, margin, ranking, evidence_ids, explanation "
        "FROM hypotheses WHERE run_id = ? ORDER BY ts", (run_id,))
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


@st.cache_data(show_spinner=False)
def load_evidence(run_id: str) -> pd.DataFrame:
    df = get_store().db.df(
        "SELECT evidence_id, detector, ts, subject_id, subject_kind, masses, strength, "
        "features, note FROM evidence WHERE run_id = ? ORDER BY ts", (run_id,))
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
    return df


@st.cache_data(show_spinner=False)
def load_faults(run_id: str) -> pd.DataFrame:
    df = get_store().faults.df(run_id)
    if not df.empty:
        df["start_ts"] = pd.to_datetime(df["start_ts"])
        df["end_ts"] = pd.to_datetime(df["end_ts"])
    return df


@st.cache_data(show_spinner=False)
def load_meters() -> pd.DataFrame:
    return get_store().network.directory_df()


@st.cache_data(show_spinner=False)
def load_billing(run_id: str) -> pd.DataFrame:
    return get_store().billing.df(run_id)


@st.cache_data(show_spinner=False)
def load_evaluation(run_id: str) -> dict[str, Any]:
    """Ocena tacnosti; vraca recnik da bi mogao da se kesira."""
    from evaluation import Evaluator
    result = Evaluator(get_store(), get_settings()).evaluate(run_id, persist=False)
    return {
        "summary": result.summary,
        "headline": result.headline(),
        "outcomes": result.outcomes_df(),
        "per_cause": result.per_cause,
        "false_alarms": result.false_alarms,
        "confusion": result.confusion,
    }


def clear_caches() -> None:
    st.cache_data.clear()


# ---------------------------------------------------------------------------
# Prikaz
# ---------------------------------------------------------------------------

def badge(text: str, color: str) -> str:
    return f'<span class="av-znacka" style="background:{color}">{text}</span>'


def severity_badge(severity: str) -> str:
    return badge(Severity.parse(severity).label.upper(), SEVERITY_COLOR.get(severity, "#607d8b"))


def cause_label(value: str) -> str:
    try:
        return CauseType.parse(value).label
    except Exception:  # noqa: BLE001
        return value


def cause_color(value: str) -> str:
    return CAUSE_COLOR.get(value, "#757575")


def metrics_row(items: list[tuple[str, Any, str | None]]) -> None:
    """Red pokazatelja: (naziv, vrednost, opciona napomena)."""
    columns = st.columns(len(items))
    for column, (label, value, delta) in zip(columns, items):
        column.metric(label, value if value is not None else "—", delta)


def alarm_card(row: pd.Series) -> None:
    color = SEVERITY_COLOR.get(row.get("severity", "medium"), "#1b6ca8")
    st.markdown(
        f'<div class="av-kutija" style="border-left-color:{color}">'
        f'{severity_badge(row.get("severity", "medium"))} '
        f'<b>{cause_label(row["cause"])}</b> — {row["subject_id"]} '
        f'<span style="color:#7a8894">· {row["ts"]:%d.%m. %H:%M} · poverenje '
        f'{row.get("confidence", 0):.0%}</span>'
        f'<div class="av-nalaz">{row.get("title", "")}</div></div>',
        unsafe_allow_html=True)


def parse_json_column(value: Any, fallback: Any = None):
    if value is None or value == "":
        return fallback if fallback is not None else {}
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return fallback if fallback is not None else {}


def empty_state(message: str, command: str | None = None) -> None:
    st.info(message)
    if command:
        st.code(command, language="powershell")
    st.stop()


def subset_label(key: str) -> str:
    """'stuck_meter|meter_tampering' -> 'Zaglavljeno brojilo ili Manipulacija brojilom'."""
    parts = [p for p in key.split("|") if p]
    if len(parts) > 6:
        return "neznanje (bilo koji uzrok)"
    return " ili ".join(cause_label(p) for p in parts)
