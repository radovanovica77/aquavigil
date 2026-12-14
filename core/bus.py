"""
AquaVigil / core / bus.py

Interna magistrala dogadjaja (publish / subscribe).

Zasto postoji: simulacija, mreza, detektori, fuzija i kontrola ne smeju
da se medjusobno pozivaju direktno. Ako bi detektor pozivao fuziju, a
fuzija kontrolu, dobili bismo cvrsto spregnut sistem u kome se nijedan
deo ne moze zameniti ni testirati zasebno.

Umesto toga svaki modul objavljuje sta se desilo, a zainteresovani se
pretplacuju. Dashboard se pretplacuje na sve i samo prikazuje.

Magistrala je sinhrona i radi u jednoj niti: redosled dogadjaja je
determinisan, sto je uslov za ponovljivost simulacije.
"""

from __future__ import annotations

import fnmatch
import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Deque, Iterable

from .enums import Topic

logger = logging.getLogger("aquavigil.bus")


@dataclass
class Event:
    """Omotac oko svakog objavljenog dogadjaja."""

    topic: str
    payload: Any
    ts: datetime | None = None          # virtuelno vreme iz simulacionog sata
    source: str = ""                    # ko je objavio, radi lakseg trazenja gresaka
    meta: dict[str, Any] = field(default_factory=dict)
    seq: int = 0                        # redni broj na magistrali

    def __str__(self) -> str:
        stamp = f"{self.ts:%Y-%m-%d %H:%M}" if self.ts else "—"
        return f"<{self.seq} {self.topic} @ {stamp} od {self.source or '?'}>"


Handler = Callable[[Event], None]


@dataclass
class _Subscription:
    pattern: str
    handler: Handler
    name: str
    priority: int = 100        # manji broj = ranije se poziva
    active: bool = True
    calls: int = 0
    errors: int = 0


class EventBus:
    """
    Sinhrona magistrala sa podrskom za dzoker teme.

    Primer:
        bus = EventBus()
        bus.subscribe(Topic.READING_STORED, upisi_u_bazu)
        bus.subscribe("detector.*", prikazi_dokaz)
        bus.publish(Topic.READING_STORED, reading, ts=tick.ts, source="gateway")

    Greska u jednom pretplatniku ne prekida ostale: belezi se i ide dalje.
    Time jedan neispravan detektor ne moze da srusi celu simulaciju.
    """

    def __init__(self, history_size: int = 2000, raise_on_error: bool = False) -> None:
        self._subs: list[_Subscription] = []
        self._exact: dict[str, list[_Subscription]] = defaultdict(list)
        self._history: Deque[Event] = deque(maxlen=history_size)
        self._counts: dict[str, int] = defaultdict(int)
        self._seq = 0
        self._muted: set[str] = set()
        self.raise_on_error = raise_on_error

    # -- pretplata ----------------------------------------------------------

    def subscribe(
        self,
        topic: "str | Topic",
        handler: Handler,
        name: str = "",
        priority: int = 100,
    ) -> Callable[[], None]:
        """
        Registruje pretplatnika. Tema moze da sadrzi dzoker: 'detector.*'.

        Vraca funkciju za odjavu, sto je zgodno u testovima:
            odjavi = bus.subscribe(...)
            odjavi()
        """
        pattern = str(topic)
        sub = _Subscription(
            pattern=pattern,
            handler=handler,
            name=name or getattr(handler, "__name__", "handler"),
            priority=priority,
        )
        self._subs.append(sub)

        if not self._is_pattern(pattern):
            self._exact[pattern].append(sub)
            self._exact[pattern].sort(key=lambda s: s.priority)

        def unsubscribe() -> None:
            sub.active = False
            if sub in self._subs:
                self._subs.remove(sub)
            if sub in self._exact.get(pattern, []):
                self._exact[pattern].remove(sub)

        return unsubscribe

    def subscribe_many(self, topics: Iterable["str | Topic"], handler: Handler, name: str = "") -> None:
        for topic in topics:
            self.subscribe(topic, handler, name=name)

    def unsubscribe_all(self) -> None:
        self._subs.clear()
        self._exact.clear()

    # -- objavljivanje ------------------------------------------------------

    def publish(
        self,
        topic: "str | Topic",
        payload: Any = None,
        ts: datetime | None = None,
        source: str = "",
        **meta: Any,
    ) -> Event:
        """Objavljuje dogadjaj svim odgovarajucim pretplatnicima."""
        name = str(topic)
        self._seq += 1
        event = Event(topic=name, payload=payload, ts=ts, source=source, meta=meta, seq=self._seq)

        self._history.append(event)
        self._counts[name] += 1

        if name in self._muted:
            return event

        for sub in self._match(name):
            if not sub.active:
                continue
            try:
                sub.handler(event)
                sub.calls += 1
            except Exception as exc:  # noqa: BLE001 — namerno hvatamo sve
                sub.errors += 1
                logger.exception("Greska u pretplatniku '%s' na temu '%s': %s", sub.name, name, exc)
                if self.raise_on_error:
                    raise

        return event

    def emit(self, event: Event) -> Event:
        """Ponovno objavljivanje vec sastavljenog dogadjaja."""
        return self.publish(event.topic, event.payload, ts=event.ts, source=event.source, **event.meta)

    # -- kontrola toka ------------------------------------------------------

    def mute(self, topic: "str | Topic") -> None:
        """Privremeno gasi temu — korisno kada se dashboard prikljucuje na dugu simulaciju."""
        self._muted.add(str(topic))

    def unmute(self, topic: "str | Topic") -> None:
        self._muted.discard(str(topic))

    # -- uvid i dijagnostika ------------------------------------------------

    def history(self, topic: "str | Topic | None" = None, limit: int = 100) -> list[Event]:
        """Poslednji dogadjaji, opciono filtrirani po temi ili sablonu."""
        items = list(self._history)
        if topic is not None:
            pattern = str(topic)
            items = [e for e in items if self._matches(e.topic, pattern)]
        return items[-limit:]

    def counts(self) -> dict[str, int]:
        """Broj objavljenih dogadjaja po temi — prikazuje se na stranici Bezbednost."""
        return dict(self._counts)

    def stats(self) -> list[dict[str, Any]]:
        """Statistika pretplatnika: broj poziva i gresaka."""
        return [
            {
                "pretplatnik": sub.name,
                "tema": sub.pattern,
                "prioritet": sub.priority,
                "poziva": sub.calls,
                "gresaka": sub.errors,
                "aktivan": sub.active,
            }
            for sub in sorted(self._subs, key=lambda s: (s.pattern, s.priority))
        ]

    def clear_history(self) -> None:
        self._history.clear()
        self._counts.clear()
        self._seq = 0

    # -- interno ------------------------------------------------------------

    @staticmethod
    def _is_pattern(topic: str) -> bool:
        return any(ch in topic for ch in "*?[")

    @staticmethod
    def _matches(topic: str, pattern: str) -> bool:
        return topic == pattern or fnmatch.fnmatch(topic, pattern)

    def _match(self, topic: str) -> list[_Subscription]:
        """Tacna poklapanja se traze recnikom, sablonska prolaskom kroz listu."""
        found = list(self._exact.get(topic, ()))
        for sub in self._subs:
            if self._is_pattern(sub.pattern) and fnmatch.fnmatch(topic, sub.pattern):
                found.append(sub)
        found.sort(key=lambda s: s.priority)
        return found

    def __repr__(self) -> str:
        return f"EventBus(pretplatnika={len(self._subs)}, dogadjaja={self._seq})"


class Recorder:
    """
    Pomocni pretplatnik koji belezi dogadjaje u listu.

    Koristi se u testovima ("da li je detektor emitovao dokaz?") i na
    dashboardu za prikaz toka dogadjaja u realnom vremenu.
    """

    def __init__(self, bus: EventBus, topic: "str | Topic" = "*", limit: int = 5000) -> None:
        self.events: Deque[Event] = deque(maxlen=limit)
        self._unsubscribe = bus.subscribe(topic, self._on_event, name="recorder", priority=999)

    def _on_event(self, event: Event) -> None:
        self.events.append(event)

    def payloads(self, topic: "str | Topic | None" = None) -> list[Any]:
        if topic is None:
            return [e.payload for e in self.events]
        pattern = str(topic)
        return [e.payload for e in self.events if EventBus._matches(e.topic, pattern)]

    def count(self, topic: "str | Topic | None" = None) -> int:
        return len(self.payloads(topic))

    def stop(self) -> None:
        self._unsubscribe()

    def __len__(self) -> int:
        return len(self.events)


#: Zajednicka magistrala. Moduli je uvoze, a testovi prave sopstvenu instancu.
default_bus = EventBus()
