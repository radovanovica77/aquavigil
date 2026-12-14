"""
AquaVigil / reporting / builder.py

Generisanje izvestaja.

Tri oblika, svaki za svoju svrhu:

  * HTML  — potpun izvestaj o jednom pokretanju sa svim tabelama;
    otvara se u pregledacu, stampa se u PDF preko pregledaca
  * PDF   — sazetak na jednoj do dve strane, za predaju uz projekat
  * CSV   — sirovi podaci za dalju obradu

Izvestaj se ne pravi od zapamcenih brojeva, nego se svaki put racuna
iznova iz baze preko modula evaluation. Time je nemoguce da izvestaj
prikaze nesto sto podaci ne potvrdjuju.

Svi fajlovi idu u data/exports i upisuju se u tabelu reports, pa se
kasnije mogu naci sa stranice Izvestaji.
"""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from config.loader import Settings
from core.models import new_id
from evaluation.comparator import RunComparator
from evaluation.metrics import Evaluator
from storage.db import EXPORTS_DIR
from storage.repository import Store

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

# Fontovi za PDF: ugradjeni Helvetica ne poznaje nasa slova, pa se trazi
# TrueType font sa sistema. Ako se ne nadje, tekst se preslovljava.
FONT_CANDIDATES = [
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf"),
    ("C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/calibrib.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
]

TRANSLIT = str.maketrans({
    "č": "c", "ć": "c", "ž": "z", "š": "s", "đ": "dj",
    "Č": "C", "Ć": "C", "Ž": "Z", "Š": "S", "Đ": "Dj", "—": "-", "–": "-",
})

_FONT_CACHE: dict[str, tuple[str, str, bool]] = {}


def _pdf_fonts() -> tuple[str, str, bool]:
    """Vraca (obican, podebljan, podrzava_nasa_slova)."""
    if "fonts" in _FONT_CACHE:
        return _FONT_CACHE["fonts"]

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    result = ("Helvetica", "Helvetica-Bold", False)
    for regular, bold in FONT_CANDIDATES:
        if not Path(regular).exists():
            continue
        try:
            pdfmetrics.registerFont(TTFont("AV", regular))
            if Path(bold).exists():
                pdfmetrics.registerFont(TTFont("AV-Bold", bold))
                result = ("AV", "AV-Bold", True)
            else:
                result = ("AV", "AV", True)
            break
        except Exception:  # noqa: BLE001 — neispravan font se preskace
            continue

    _FONT_CACHE["fonts"] = result
    return result


def _text(value: Any, unicode_ok: bool) -> str:
    text = "—" if value is None else str(value)
    return text if unicode_ok else text.translate(TRANSLIT)


def _slug(text: str) -> str:
    keep = [c if c.isalnum() or c in "-_" else "_" for c in text]
    return "".join(keep)[:60]


def _table(df: pd.DataFrame | None, empty: str = "Nema podataka.") -> str:
    if df is None or df.empty:
        return f'<p class="prazno">{empty}</p>'
    return df.to_html(index=False, border=0, classes="tabela", na_rep="—", escape=False)


def _pairs(data: dict[str, Any], keys: list[str] | None = None) -> str:
    items = [(k, data[k]) for k in (keys or data) if k in data]
    cells = "".join(
        f'<div class="kartica"><span class="oznaka">{html.escape(str(k))}</span>'
        f'<span class="vrednost">{html.escape(str(v))}</span></div>'
        for k, v in items
    )
    return f'<div class="kartice">{cells}</div>'


class ReportBuilder:
    """
    Primer:
        builder = ReportBuilder(store)
        putanja = builder.html_report(run_id)
    """

    def __init__(self, store: Store | None = None, settings: Settings | None = None) -> None:
        self.store = store or Store()
        self.settings = settings or Settings.load()
        self.evaluator = Evaluator(self.store, self.settings)
        self.comparator = RunComparator(self.store, self.settings)
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

    # -- HTML ----------------------------------------------------------------

    def html_report(self, run_id: str, path: Path | None = None) -> Path:
        run = self.store.runs.get(run_id)
        if run is None:
            raise ValueError(f"Pokretanje {run_id} ne postoji u bazi.")

        result = self.evaluator.evaluate(run_id)
        summary = result.summary
        alarms = self.store.alarms.df(run_id)
        commands = self.store.commands.df(run_id)
        faults = self.store.faults.df(run_id)
        balance = self.store.zones.balance_df(run_id)
        detectors = self.comparator.detector_contribution(run_id)
        causes = self.store.hypotheses.cause_summary_df(run_id)

        zone_totals = pd.DataFrame()
        if not balance.empty:
            zone_totals = balance.groupby("zone_id")[["inlet_m3", "billed_m3", "loss_m3"]].sum().round(1)
            zone_totals["gubitak_%"] = (100 * zone_totals["loss_m3"] / zone_totals["inlet_m3"]).round(2)
            zone_totals = zone_totals.reset_index()

        template = (TEMPLATE_DIR / "report.html").read_text(encoding="utf-8")
        body = template.format(
            naslov=f"Izvestaj o pokretanju — {html.escape(run.scenario)}",
            run_id=run_id,
            scenario=html.escape(run.scenario),
            oznaka=html.escape(run.label or "—"),
            period=f"{run.sim_start:%d.%m.%Y %H:%M} — {run.sim_end:%d.%m.%Y %H:%M}"
                   if run.sim_start and run.sim_end else "—",
            seme=run.seed,
            generisano=datetime.now().strftime("%d.%m.%Y %H:%M"),
            zaglavlje=result.headline(),
            kartice_tacnost=_pairs(summary, ["kvarova_ukupno", "tacan_uzrok", "tacan_postupak",
                                             "tacnost_uzroka_%", "tacnost_postupka_%",
                                             "prosecno_kasnjenje_h", "laznih_alarma"]),
            kartice_energija=_pairs(summary, ["javljanja_fiksno", "javljanja_adaptivno",
                                              "usteda_javljanja_%", "baterija_min_%",
                                              "baterija_prosek_%", "uredjaja_ispod_25_%"]),
            kartice_voda=_pairs(summary, ["ulaz_m3", "obracunato_m3", "gubitak_m3", "nrw_%"]),
            tabela_ishoda=_table(result.outcomes_df()),
            tabela_po_uzroku=_table(result.per_cause),
            tabela_konfuzije=_table(result.confusion.reset_index()
                                    if result.confusion is not None and not result.confusion.empty else None),
            tabela_laznih=_table(result.false_alarms, "Nijedan lazan alarm."),
            tabela_kvarova=_table(faults),
            tabela_alarma=_table(alarms.head(40) if not alarms.empty else None, "Nema alarma."),
            tabela_komandi=_table(commands.head(40) if not commands.empty else None, "Nema komandi."),
            tabela_zona=_table(zone_totals),
            tabela_detektora=_table(detectors),
            tabela_uzroka=_table(causes),
        )

        path = path or EXPORTS_DIR / f"izvestaj_{_slug(run.scenario)}_{run_id[-8:]}.html"
        path.write_text(body, encoding="utf-8")
        self._register(run_id, "run", f"Izvestaj: {run.scenario}", path, summary)
        return path

    # -- PDF -----------------------------------------------------------------

    def _pdf_table(self, df: pd.DataFrame, unicode_ok: bool, font: str, bold: str,
                   widths: list[float] | None = None, size: int = 7.5):
        """Pandas tabela pretvorena u tabelu za PDF."""
        from reportlab.lib import colors
        from reportlab.platypus import Table, TableStyle

        header = [_text(c, unicode_ok) for c in df.columns]
        body = [[_text(v, unicode_ok) for v in row] for row in df.astype(object).values]
        table = Table([header] + body, colWidths=widths, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, 0), bold),
            ("FONTNAME", (0, 1), (-1, -1), font),
            ("FONTSIZE", (0, 0), (-1, -1), size),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#10394f")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f6f9")]),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cfd8dc")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return table

    def _pdf_styles(self, font: str, bold: str):
        from reportlab.lib import colors
        from reportlab.lib.styles import ParagraphStyle

        return {
            "naslov": ParagraphStyle("naslov", fontName=bold, fontSize=17, leading=21,
                                     textColor=colors.HexColor("#10394f"), spaceAfter=4),
            "podnaslov": ParagraphStyle("podnaslov", fontName=bold, fontSize=11.5, leading=15,
                                        textColor=colors.HexColor("#10394f"),
                                        spaceBefore=12, spaceAfter=5),
            "telo": ParagraphStyle("telo", fontName=font, fontSize=9, leading=12.5,
                                   textColor=colors.HexColor("#26333f")),
            "meta": ParagraphStyle("meta", fontName=font, fontSize=8, leading=11,
                                   textColor=colors.HexColor("#6b7885")),
        }

    def pdf_summary(self, run_id: str, path: Path | None = None) -> Path:
        """
        Sazetak na jednoj do dve strane.

        Koristi reportlab (vec u requirements.txt). Ako na sistemu postoji
        TrueType font, nasa slova se prikazuju ispravno; ako ne, tekst se
        preslovljava umesto da se pojave prazni pravougaonici.
        """
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate,
                                        Spacer, Table, TableStyle)

        run = self.store.runs.get(run_id)
        if run is None:
            raise ValueError(f"Pokretanje {run_id} ne postoji u bazi.")

        result = self.evaluator.evaluate(run_id)
        summary = result.summary
        font, bold, unicode_ok = _pdf_fonts()
        styles = self._pdf_styles(font, bold)

        def paragraph(text: str, style: str = "telo"):
            return Paragraph(_text(text, unicode_ok), styles[style])

        def metric_block(title: str, keys: list[str]):
            rows = [[_text(k, unicode_ok), _text(summary.get(k), unicode_ok)]
                    for k in keys if k in summary]
            if not rows:
                return None
            table = Table(rows, colWidths=[70 * mm, 40 * mm], hAlign="LEFT")
            table.setStyle(TableStyle([
                ("FONTNAME", (0, 0), (0, -1), font),
                ("FONTNAME", (1, 0), (1, -1), bold),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("TEXTCOLOR", (1, 0), (1, -1), colors.HexColor("#10394f")),
                ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, colors.HexColor("#f3f6f9")]),
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e0e6ea")),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ]))
            return KeepTogether([paragraph(title, "podnaslov"), table])

        story = [
            paragraph("AquaVigil — izvestaj o pokretanju", "naslov"),
            paragraph(f"Scenario: {run.scenario}   ·   oznaka: {run.label or '—'}   ·   "
                      f"seme: {run.seed}   ·   pokretanje: {run_id}", "meta"),
        ]
        if run.sim_start and run.sim_end:
            story.append(paragraph(
                f"Simulirani period: {run.sim_start:%d.%m.%Y} — {run.sim_end:%d.%m.%Y}   ·   "
                f"izvestaj generisan {datetime.now():%d.%m.%Y %H:%M}", "meta"))
        story += [Spacer(1, 8), paragraph(result.headline()), Spacer(1, 2)]

        for block in (
            metric_block("Tacnost prepoznavanja",
                         ["kvarova_ukupno", "stvarnih_kvarova", "mamaca", "tacan_uzrok",
                          "tacan_postupak", "tacnost_uzroka_%", "tacnost_postupka_%",
                          "prosecno_kasnjenje_h", "najduze_kasnjenje_h",
                          "alarma_ukupno", "laznih_alarma"]),
            metric_block("Upravljanje energijom",
                         ["javljanja_fiksno", "javljanja_adaptivno", "usteda_javljanja_%",
                          "baterija_min_%", "baterija_prosek_%", "uredjaja_ispod_25_%"]),
            metric_block("Bilans vode",
                         ["ulaz_m3", "obracunato_m3", "gubitak_m3", "nrw_%"]
                         + sorted(k for k in summary if k.startswith("nrw_") and k != "nrw_%")),
        ):
            if block is not None:
                story.append(block)

        outcomes = result.outcomes_df()
        if not outcomes.empty:
            view = outcomes[["merno_mesto", "kvar", "ocekivano", "presuda",
                             "kasnjenje_h", "tacan_uzrok", "tacan_postupak"]].copy()
            view["tacan_uzrok"] = view["tacan_uzrok"].map({True: "da", False: "ne"})
            view["tacan_postupak"] = view["tacan_postupak"].map({True: "da", False: "ne"})
            story += [paragraph("Ishod po pojedinacnom kvaru", "podnaslov"),
                      self._pdf_table(view, unicode_ok, font, bold,
                                      widths=[24 * mm, 32 * mm, 30 * mm, 30 * mm,
                                              18 * mm, 16 * mm, 18 * mm])]

        if result.per_cause is not None and not result.per_cause.empty:
            story += [paragraph("Zbirno po uzroku", "podnaslov"),
                      self._pdf_table(result.per_cause, unicode_ok, font, bold)]

        if result.false_alarms is not None and not result.false_alarms.empty:
            story += [paragraph("Lazni alarmi", "podnaslov"),
                      self._pdf_table(result.false_alarms, unicode_ok, font, bold)]

        story += [
            Spacer(1, 10),
            paragraph("Tacan uzrok znaci da je sistem imenovao tacno onaj kvar koji je ubacen. "
                      "Tacan postupak znaci da je presuda iz iste akcione grupe: kada se "
                      "zaglavljeno brojilo ne moze razluciti od manipulacije, operater u oba "
                      "slucaja salje ekipu na teren, pa je odluka ispravna.", "meta"),
            paragraph("Pokazatelji su izracunati poredjenjem tabele injected_faults (kvarovi koje "
                      "je scenario ubacio, nedostupni detektorima) sa tabelama hypotheses i alarms. "
                      "Pokretanje je ponovljivo: isto seme daje isti niz dogadjaja.", "meta"),
        ]

        path = path or EXPORTS_DIR / f"sazetak_{_slug(run.scenario)}_{run_id[-8:]}.pdf"
        document = SimpleDocTemplate(
            str(path), pagesize=A4,
            leftMargin=16 * mm, rightMargin=14 * mm, topMargin=16 * mm, bottomMargin=14 * mm,
            title=f"AquaVigil — {run.scenario}", author="AquaVigil")
        document.build(story)
        self._register(run_id, "run", f"Sazetak: {run.scenario}", path, summary)
        return path

    def comparison_pdf(self, run_ids: list[str] | None = None, path: Path | None = None) -> Path:
        """Uporedni izvestaj u PDF obliku: pregled pokretanja i kriva praga."""
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

        font, bold, unicode_ok = _pdf_fonts()
        styles = self._pdf_styles(font, bold)

        def paragraph(text: str, style: str = "telo"):
            return Paragraph(_text(text, unicode_ok), styles[style])

        overview = (self.comparator.compare(run_ids) if run_ids
                    else self.comparator.overview(limit=25))
        sweep_run = run_ids[0] if run_ids else (
            self.store.runs.latest().run_id if self.store.runs.latest() else None)
        sweep = self.comparator.threshold_sweep(sweep_run) if sweep_run else pd.DataFrame()

        story = [
            paragraph("AquaVigil — poredjenje pokretanja", "naslov"),
            paragraph(f"Pokretanja: {len(overview)}   ·   generisano "
                      f"{datetime.now():%d.%m.%Y %H:%M}", "meta"),
            Spacer(1, 8),
        ]

        if overview.empty:
            story.append(paragraph("Nema pokretanja u bazi."))
        else:
            story += [paragraph("Pregled", "podnaslov"),
                      self._pdf_table(overview.round(2), unicode_ok, font, bold, size=7),
                      Spacer(1, 4),
                      paragraph("Kod kasnjenja, laznih alarma i udela vode koja se ne naplacuje "
                                "manja vrednost je bolja; kod tacnosti i ustede veca. Isto seme "
                                "daje isti niz dogadjaja, pa se razlika u rezultatu moze pripisati "
                                "samo promeni podesavanja, a ne slucajnosti.", "meta")]

        if not sweep.empty:
            story += [paragraph("Osetljivost na prag poverenja", "podnaslov"),
                      self._pdf_table(sweep.round(3), unicode_ok, font, bold),
                      Spacer(1, 4),
                      paragraph("Prag se pomera nad vec donetim presudama, bez ponovnog "
                                "pokretanja simulacije. Nizi prag hvata vise kvarova, ali "
                                "podize broj laznih presuda.", "meta")]

        path = path or EXPORTS_DIR / f"poredjenje_{datetime.now():%Y%m%d_%H%M}.pdf"
        document = SimpleDocTemplate(
            str(path), pagesize=landscape(A4),
            leftMargin=14 * mm, rightMargin=12 * mm, topMargin=14 * mm, bottomMargin=12 * mm,
            title="AquaVigil — poredjenje pokretanja", author="AquaVigil")
        document.build(story)
        self._register(None, "comparison", "Poredjenje pokretanja (PDF)", path,
                       {"pokretanja": len(overview)})
        return path

    # -- CSV -----------------------------------------------------------------

    def csv_export(self, run_id: str, folder: Path | None = None) -> list[Path]:
        """Sirovi podaci pokretanja u zasebnim CSV fajlovima."""
        folder = folder or EXPORTS_DIR / f"podaci_{run_id[-8:]}"
        folder.mkdir(parents=True, exist_ok=True)
        result = self.evaluator.evaluate(run_id, persist=False)

        tables: dict[str, pd.DataFrame] = {
            "ocitavanja": self.store.readings.df(run_id),
            "bilans_zona": self.store.zones.balance_df(run_id),
            "stanje_uredjaja": self.store.states.battery_df(run_id),
            "dokazi": self.store.db.df("SELECT * FROM evidence WHERE run_id = ?", (run_id,)),
            "presude": self.store.hypotheses.timeline_df(run_id),
            "alarmi": self.store.alarms.df(run_id),
            "komande": self.store.commands.df(run_id),
            "ubaceni_kvarovi": self.store.faults.df(run_id),
            "obracun": self.store.billing.df(run_id),
            "ishodi": result.outcomes_df(),
        }
        written = []
        for name, df in tables.items():
            if df is None or df.empty:
                continue
            path = folder / f"{name}.csv"
            df.to_csv(path, index=False, encoding="utf-8-sig")
            written.append(path)
        self._register(run_id, "csv", "Izvoz podataka", folder, {"fajlova": len(written)})
        return written

    # -- poredjenje ----------------------------------------------------------

    def comparison_report(self, run_ids: list[str] | None = None, path: Path | None = None) -> Path:
        """HTML izvestaj sa uporednom tabelom vise pokretanja."""
        overview = (self.comparator.compare(run_ids) if run_ids
                    else self.comparator.overview(limit=25))
        sweep = pd.DataFrame()
        if run_ids:
            sweep = self.comparator.threshold_sweep(run_ids[0])
        elif not overview.empty:
            latest = self.store.runs.latest()
            if latest:
                sweep = self.comparator.threshold_sweep(latest.run_id)

        template = (TEMPLATE_DIR / "comparison.html").read_text(encoding="utf-8")
        body = template.format(
            generisano=datetime.now().strftime("%d.%m.%Y %H:%M"),
            broj=len(overview),
            tabela_pregleda=_table(overview),
            tabela_praga=_table(sweep, "Nema podataka o pragu."),
        )
        path = path or EXPORTS_DIR / f"poredjenje_{datetime.now():%Y%m%d_%H%M}.html"
        path.write_text(body, encoding="utf-8")
        self._register(None, "comparison", "Poredjenje pokretanja", path, {"pokretanja": len(overview)})
        return path

    # -- evidencija ----------------------------------------------------------

    def _register(self, run_id: str | None, kind: str, title: str,
                  path: Path, meta: dict[str, Any]) -> None:
        self.store.reports.register(new_id("rep"), kind, title, str(path), run_id,
                                    {k: v for k, v in meta.items() if isinstance(v, (int, float, str))})


def build_all(run_id: str, store: Store | None = None) -> dict[str, Any]:
    """HTML, PDF i CSV u jednom pozivu."""
    builder = ReportBuilder(store)
    return {
        "html": builder.html_report(run_id),
        "pdf": builder.pdf_summary(run_id),
        "csv": builder.csv_export(run_id),
    }
