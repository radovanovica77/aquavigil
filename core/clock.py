"""
AquaVigil / core / clock.py

Simulacioni sat.

Ceo sistem radi po virtuelnom vremenu, ne po stvarnom. Zahvaljujuci tome
se nedelja dana rada vodovodne mreze odvrti za nekoliko sekundi, a
dashboard moze da pusta, pauzira i premotava simulaciju.

Nijedan modul ne sme da zove datetime.now(). Vreme se uvek uzima od sata,
jer se time obezbedjuje ponovljivost: isti scenario i isto seme daju
identican rezultat.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Iterator


@dataclass(frozen=True)
class Tick:
    """Jedan korak simulacije."""

    index: int              # redni broj koraka od pocetka
    ts: datetime            # virtuelno vreme na kraju koraka
    step: timedelta         # trajanje koraka

    @property
    def step_seconds(self) -> float:
        return self.step.total_seconds()

    @property
    def step_hours(self) -> float:
        return self.step.total_seconds() / 3600.0

    @property
    def hour(self) -> float:
        """Sat u danu kao decimalan broj, npr. 3.25 za 03:15."""
        return self.ts.hour + self.ts.minute / 60.0

    @property
    def is_night(self) -> bool:
        """
        Nocni prozor 02:00-04:00.

        Kljucan za detektor D1: u to doba legitimna potrosnja pada na nulu,
        pa svaki preostali protok ukazuje na curenje.
        """
        return 2.0 <= self.hour < 4.0

    @property
    def is_weekend(self) -> bool:
        return self.ts.weekday() >= 5

    @property
    def day_index(self) -> int:
        return self.ts.timetuple().tm_yday

    def __str__(self) -> str:
        return f"[{self.index:05d}] {self.ts:%Y-%m-%d %H:%M}"


class SimulationClock:
    """
    Generator virtuelnog vremena.

    Primer:
        clock = SimulationClock(
            start=datetime(2025, 6, 1),
            step=timedelta(minutes=15),
            duration=timedelta(days=7),
        )
        for tick in clock:
            ...

    Parametar `pace` odredjuje koliko stvarnih sekundi traje jedan korak.
    Podrazumevano 0.0 znaci "najbrze moguce" (paketna obrada). Dashboard
    moze da postavi npr. 0.05 da bi se animacija videla.
    """

    def __init__(
        self,
        start: datetime,
        step: timedelta = timedelta(minutes=15),
        duration: timedelta | None = None,
        end: datetime | None = None,
        pace: float = 0.0,
    ) -> None:
        if step.total_seconds() <= 0:
            raise ValueError("Korak simulacije mora biti pozitivan.")

        self.start = start
        self.step = step
        self.pace = max(0.0, float(pace))

        if end is not None:
            self.end = end
        elif duration is not None:
            self.end = start + duration
        else:
            self.end = start + timedelta(days=7)

        if self.end <= self.start:
            raise ValueError("Kraj simulacije mora biti posle pocetka.")

        self._index = 0
        self._now = start
        self._paused = False
        self._stopped = False
        self._listeners: list[Callable[[Tick], None]] = []

    # -- osnovna svojstva ---------------------------------------------------

    @property
    def now(self) -> datetime:
        """Trenutno virtuelno vreme."""
        return self._now

    @property
    def index(self) -> int:
        return self._index

    @property
    def total_steps(self) -> int:
        span = (self.end - self.start).total_seconds()
        return int(span // self.step.total_seconds())

    @property
    def progress(self) -> float:
        """Napredak 0..1 — koristi ga traka napretka na dashboardu."""
        total = self.total_steps
        return min(1.0, self._index / total) if total else 1.0

    @property
    def elapsed(self) -> timedelta:
        return self._now - self.start

    @property
    def finished(self) -> bool:
        return self._stopped or self._now >= self.end

    # -- upravljanje --------------------------------------------------------

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def stop(self) -> None:
        """Prekid simulacije spolja, npr. dugmetom na dashboardu."""
        self._stopped = True

    def reset(self) -> None:
        self._index = 0
        self._now = self.start
        self._stopped = False
        self._paused = False

    def on_tick(self, handler: Callable[[Tick], None]) -> None:
        """Registruje funkciju koja se poziva pri svakom koraku."""
        self._listeners.append(handler)

    # -- kretanje kroz vreme ------------------------------------------------

    def advance(self) -> Tick | None:
        """Jedan korak unapred. Vraca None kada je simulacija zavrsena."""
        if self.finished:
            return None

        self._now = self._now + self.step
        self._index += 1
        tick = Tick(index=self._index, ts=self._now, step=self.step)

        for handler in self._listeners:
            handler(tick)

        if self.pace > 0:
            time.sleep(self.pace)

        return tick

    def ticks(self, max_steps: int | None = None) -> Iterator[Tick]:
        """
        Prolazak kroz sve korake do kraja simulacije.

        Ako je sat pauziran, petlja ceka — time dashboard moze da zaustavi
        simulaciju bez prekidanja niti.
        """
        emitted = 0
        while not self.finished:
            if self._paused:
                time.sleep(0.05)
                continue

            tick = self.advance()
            if tick is None:
                break

            yield tick
            emitted += 1

            if max_steps is not None and emitted >= max_steps:
                break

    def __iter__(self) -> Iterator[Tick]:
        return self.ticks()

    def __len__(self) -> int:
        return self.total_steps

    def __repr__(self) -> str:
        return (
            f"SimulationClock({self.start:%Y-%m-%d %H:%M} → {self.end:%Y-%m-%d %H:%M}, "
            f"korak={int(self.step.total_seconds() // 60)} min, "
            f"koraka={self.total_steps})"
        )


# ---------------------------------------------------------------------------
# Pomocne funkcije za rad sa vremenom
# ---------------------------------------------------------------------------

def steps_per_day(step: timedelta) -> int:
    """Broj koraka u jednom danu — koristi se za klizne prozore u detektorima."""
    return int(86400 // step.total_seconds())


def steps_per_hours(step: timedelta, hours: float) -> int:
    """Broj koraka koji pokriva zadati broj sati, najmanje 1."""
    return max(1, int(hours * 3600 // step.total_seconds()))


def night_window(day: datetime, from_hour: float = 2.0, to_hour: float = 4.0) -> tuple[datetime, datetime]:
    """Granice nocnog prozora za zadati dan."""
    base = day.replace(hour=0, minute=0, second=0, microsecond=0)
    return base + timedelta(hours=from_hour), base + timedelta(hours=to_hour)


def parse_duration(text: str) -> timedelta:
    """
    Pretvara zapis iz YAML konfiguracije u timedelta.

    Podrzano: '30m', '6h', '7d', '2h30m'.
    """
    text = str(text).strip().lower().replace(" ", "")
    if not text:
        raise ValueError("Prazan zapis trajanja.")

    total = timedelta()
    number = ""
    units = {"m": "minutes", "h": "hours", "d": "days", "s": "seconds"}
    found = False

    for char in text:
        if char.isdigit() or char == ".":
            number += char
        elif char in units:
            if not number:
                raise ValueError(f"Neispravan zapis trajanja: '{text}'")
            total += timedelta(**{units[char]: float(number)})
            number = ""
            found = True
        else:
            raise ValueError(f"Nepoznata jedinica u zapisu trajanja: '{text}'")

    if number or not found:
        raise ValueError(f"Neispravan zapis trajanja: '{text}'")

    return total
