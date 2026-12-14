"""
AquaVigil — jedinstvena ulazna tacka.

    python run.py list                      spisak scenarija
    python run.py simulate 03_pucanje_cevi  pokretanje simulacije
    python run.py simulate 11_kombinovani --fresh --label "odbrana"
    python run.py runs                      pregled pokretanja u bazi
    python run.py evaluate                  ocena poslednjeg pokretanja
    python run.py evaluate --run <run_id>   ocena odredjenog pokretanja
    python run.py compare                   uporedna tabela svih pokretanja
    python run.py sweep                     osetljivost na prag poverenja
    python run.py ablation                  arbitraza naspram nezavisnih detektora
    python run.py batch                     pokretanje svih scenarija zaredom
    python run.py report                    HTML + PDF izvestaj o pokretanju
    python run.py export                    izvoz podataka u CSV
    python run.py dashboard                 pokretanje web aplikacije

Sve se izvrsava u virtuelnom okruzenju projekta; baza je data/aquavigil.db.
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def cmd_list(_: argparse.Namespace) -> None:
    from config import scenario_catalog
    print(f"{'ID':<28} {'kvarova':>7} {'mamaca':>6} {'trajanje':>9}  naziv")
    for row in scenario_catalog():
        print(f"{row['id']:<28} {row['kvarova']:>7} {row['mamaca']:>6} {row['trajanje']:>9}  {row['naziv']}")


def cmd_simulate(args: argparse.Namespace) -> None:
    from storage import Store
    from pipeline import run_full

    store = Store(fresh=args.fresh)
    started = time.time()

    def progress(fraction: float, tick) -> None:
        bar = "#" * int(fraction * 30)
        print(f"\r  [{bar:<30}] {fraction*100:5.1f}%  {tick.ts:%d.%m. %H:%M}", end="", flush=True)

    result = run_full(args.scenario, store=store, label=args.label, progress=progress)
    run = result.run
    print()
    s = run.summary
    print(f"\nZavrseno: {run.run_id}  ({s['koraka']} koraka, {time.time()-started:.1f} s, solver: {s['solver']})")
    print(f"  ocitavanja: {s['gateway']['ocitavanja']:,}   paketa: {s['kanal']['isporuceno']}/{s['kanal']['poslato']}"
          f"   gubitak: {s['kanal']['gubitak_%']}%")
    print(f"  baterija min/prosek: {s['baterija_min_%']}% / {s['baterija_prosek_%']}%"
          f"   lanac heseva: {'ispravan' if s['lanac']['ispravan'] else 'PREKINUT'}")
    print(f"  baza: {store.db.path} ({store.db.size_mb():.1f} MB)")
    print(f"  dokaza: {sum(result.detectors.stats().values())}   "
          f"presuda: {result.arbiter.stats()['presuda']}   "
          f"alarma: {result.control.summary()['alarma']}   "
          f"usteda javljanja: {result.control.summary()['usteda_javljanja_%']}%")
    print("\n  Ocena tacnosti:  python run.py evaluate")


def cmd_runs(_: argparse.Namespace) -> None:
    from storage import Store
    df = Store().runs.overview_df()
    if df.empty:
        print("Nema pokretanja u bazi.")
        return
    cols = ["run_id", "scenario", "status", "readings_count", "alarms_count", "faults_count"]
    print(df[cols].to_string(index=False))


def _resolve_run(store, run_id: str | None):
    run = store.runs.get(run_id) if run_id else store.runs.latest()
    if run is None:
        print("Nema pokretanja u bazi. Prvo: python run.py simulate 11_kombinovani")
    return run


def cmd_evaluate(args: argparse.Namespace) -> None:
    from storage import Store
    from config import Settings
    from evaluation import Evaluator

    store = Store()
    run = _resolve_run(store, args.run)
    if run is None:
        return

    result = Evaluator(store, Settings.load()).evaluate(run.run_id)
    print(f"\nPokretanje {run.run_id}  scenario: {run.scenario}")
    print("=" * 78)
    print(result.headline())
    print("\n-- Ishod po kvaru " + "-" * 60)
    print(result.outcomes_df().to_string(index=False))

    if result.per_cause is not None and not result.per_cause.empty:
        print("\n-- Po uzroku " + "-" * 65)
        print(result.per_cause.to_string(index=False))

    if result.false_alarms is not None and not result.false_alarms.empty:
        print("\n-- Lazni alarmi " + "-" * 62)
        print(result.false_alarms.to_string(index=False))

    if args.confusion and result.confusion is not None and not result.confusion.empty:
        print("\n-- Matrica konfuzije " + "-" * 57)
        print(result.confusion.to_string())

    print("\n-- Zbirno " + "-" * 68)
    for key, value in result.summary.items():
        print(f"   {key:<28} {value}")


def cmd_compare(args: argparse.Namespace) -> None:
    from storage import Store
    from config import Settings
    from evaluation import RunComparator

    store = Store()
    comparator = RunComparator(store, Settings.load())
    if args.scenario:
        df = comparator.compare_scenario(args.scenario)
    else:
        df = comparator.overview(limit=args.limit)
    if df.empty:
        print("Nema pokretanja za poredjenje.")
        return
    print(df.to_string(index=False))


def cmd_sweep(args: argparse.Namespace) -> None:
    from storage import Store
    from config import Settings
    from evaluation import RunComparator

    store = Store()
    run = _resolve_run(store, args.run)
    if run is None:
        return
    df = RunComparator(store, Settings.load()).threshold_sweep(run.run_id)
    if df.empty:
        print("Nema presuda za analizu praga.")
        return
    print(f"Osetljivost na prag poverenja — {run.scenario} ({run.run_id})")
    print(df.to_string(index=False))
    print("\nManji prag hvata vise kvarova, ali podize broj laznih presuda.")


def cmd_ablation(args: argparse.Namespace) -> None:
    """Kljucno poredjenje: koliko fuzija dokaza stvarno vredi."""
    from storage import Store
    from config import Settings
    from fusion import Reanalyzer

    store = Store()
    run = _resolve_run(store, args.run)
    if run is None:
        return

    analyzer = Reanalyzer(store, Settings.load())
    print(f"Pokretanje {run.run_id} — {run.scenario}\n")

    print("=" * 78)
    print("ARBITRAZA NASPRAM NEZAVISNIH DETEKTORA (pri istom pragu)")
    print("=" * 78)
    print(analyzer.compare_modes(run.run_id).to_string(index=False))

    print("\n" + "=" * 78)
    print("KRIVA KOMPROMISA — oba rezima kroz opseg pragova")
    print("=" * 78)
    curve = analyzer.mode_curve(run.run_id)
    pivot = curve.pivot(index="prag", columns="rezim",
                        values=["tacan_postupak", "laznih_mernih_mesta"])
    print(pivot.to_string())
    print("\nBolji je rezim koji pri istom broju laznih uzbuna hvata vise kvarova.")

    if not args.no_detectors:
        print("\n" + "=" * 78)
        print("DOPRINOS POJEDINACNOG DETEKTORA (izostavljanje jednog)")
        print("=" * 78)
        print(analyzer.detector_ablation(run.run_id).to_string(index=False))


def cmd_batch(args: argparse.Namespace) -> None:
    """Pokrece sve scenarije zaredom i ocenjuje svaki — jedna komanda za odbranu."""
    from storage import Store
    from config import Settings, list_scenarios
    from pipeline import run_full
    from evaluation import Evaluator, RunComparator

    store = Store(fresh=args.fresh)
    settings = Settings.load()
    evaluator = Evaluator(store, settings)
    names = [args.only] if args.only else list_scenarios()

    for index, name in enumerate(names, start=1):
        print(f"[{index}/{len(names)}] {name} ...", end=" ", flush=True)
        started = time.time()
        outcome = run_full(name, store=store, label="batch")
        result = evaluator.evaluate(outcome.run_id)
        print(f"{time.time() - started:.0f}s  {result.headline()}")

    print("\n" + "=" * 78)
    print(RunComparator(store, settings).overview(limit=len(names)).to_string(index=False))


def cmd_report(args: argparse.Namespace) -> None:
    from storage import Store
    from reporting import ReportBuilder

    store = Store()
    run = _resolve_run(store, args.run)
    if run is None:
        return

    builder = ReportBuilder(store)
    print(f"Izvestaj za {run.run_id} ({run.scenario}) ...")
    html_path = builder.html_report(run.run_id)
    print(f"  HTML: {html_path}")
    if not args.no_pdf:
        try:
            print(f"  PDF:  {builder.pdf_summary(run.run_id)}")
        except Exception as exc:  # noqa: BLE001
            print(f"  PDF preskocen ({exc}). Instaliraj fpdf2 ili koristi stampu iz pregledaca.")
    if args.compare:
        print(f"  Poredjenje: {builder.comparison_report()}")
    print("\nOtvori HTML u pregledacu; stampanjem u PDF dobija se verzija za predaju.")


def cmd_export(args: argparse.Namespace) -> None:
    from storage import Store
    from reporting import ReportBuilder

    store = Store()
    run = _resolve_run(store, args.run)
    if run is None:
        return
    files = ReportBuilder(store).csv_export(run.run_id)
    print(f"Izvezeno {len(files)} fajlova:")
    for path in files:
        print(f"  {path}")


def cmd_dashboard(args: argparse.Namespace) -> None:
    app = ROOT / "dashboard" / "app.py"
    if not app.exists():
        print("Dashboard nije pronadjen (dashboard/app.py ne postoji).")
        return
    command = [sys.executable, "-m", "streamlit", "run", str(app),
               "--server.port", str(args.port)]
    if args.no_browser:
        command += ["--server.headless", "true"]
    print(f"Dashboard: http://localhost:{args.port}   (prekid: Ctrl+C)")
    subprocess.run(command, check=False)


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    import warnings
    warnings.filterwarnings("ignore", category=UserWarning)

    parser = argparse.ArgumentParser(prog="aquavigil", description="AquaVigil — IoT vodomeri")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="spisak scenarija").set_defaults(func=cmd_list)

    p = sub.add_parser("simulate", help="pokretanje simulacije")
    p.add_argument("scenario", help="ime scenarija, npr. 03_pucanje_cevi")
    p.add_argument("--label", default="", help="oznaka pokretanja")
    p.add_argument("--fresh", action="store_true", help="obrisi bazu pre pokretanja")
    p.set_defaults(func=cmd_simulate)

    sub.add_parser("runs", help="pregled pokretanja").set_defaults(func=cmd_runs)

    p = sub.add_parser("evaluate", help="ocena tacnosti pokretanja")
    p.add_argument("--run", default=None, help="run_id (podrazumevano poslednje)")
    p.add_argument("--confusion", action="store_true", help="prikazi i matricu konfuzije")
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("compare", help="uporedna tabela pokretanja")
    p.add_argument("--scenario", default=None, help="samo pokretanja ovog scenarija")
    p.add_argument("--limit", type=int, default=25)
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("sweep", help="osetljivost na prag poverenja")
    p.add_argument("--run", default=None)
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("report", help="HTML i PDF izvestaj")
    p.add_argument("--run", default=None)
    p.add_argument("--no-pdf", action="store_true", help="samo HTML")
    p.add_argument("--compare", action="store_true", help="dodaj i uporedni izvestaj")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("export", help="izvoz podataka u CSV")
    p.add_argument("--run", default=None)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("ablation", help="arbitraza naspram nezavisnih detektora")
    p.add_argument("--run", default=None)
    p.add_argument("--no-detectors", action="store_true", help="preskoci izostavljanje detektora")
    p.set_defaults(func=cmd_ablation)

    p = sub.add_parser("batch", help="pokreni sve scenarije i oceni ih")
    p.add_argument("--fresh", action="store_true", help="obrisi bazu pre pocetka")
    p.add_argument("--only", default=None, help="samo jedan scenario")
    p.set_defaults(func=cmd_batch)
    p = sub.add_parser("dashboard", help="web aplikacija")
    p.add_argument("--port", type=int, default=8501)
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_dashboard)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
