"""
AquaVigil / reporting

Generisanje izvestaja iz baze projekta.

  * builder.py   — HTML izvestaj, PDF sazetak, CSV izvoz, uporedni izvestaj
  * templates/   — HTML sabloni sa ugradjenim stilom (bez spoljnih datoteka)

Izvestaj se svaki put racuna iznova preko modula evaluation, pa ne moze
da prikaze nista sto podaci u bazi ne potvrdjuju.
"""

from .builder import ReportBuilder, build_all

__all__ = ["ReportBuilder", "build_all"]
