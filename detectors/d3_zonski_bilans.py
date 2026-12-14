"""
AquaVigil / detectors / d3_zonski_bilans.py

D3 — Zonski bilans mase.

Jedini detektor koji vidi ono sto nijedno pojedinacno brojilo ne moze:
razliku izmedju vode koja je usla u zonu i vode koja je obracunata.
Visak iznad naucenog osnovnog gubitka mora negde da bude — i D3 ga
raspodeljuje:

  1. Brojila sa MANJKOM (registruju manje nego sto blizanac ocekuje)
     su kandidati. Ali manjak ima dva potpuno razlicita uzroka:
       - voda NIJE potrosena (odsustvo)   -> ne pravi visak u zoni
       - voda JESTE potrosena, a nije
         registrovana (zaglavljeno, magnet,
         obilazni vod)                    -> pravi visak u zoni

  2. Presudjuje VREMENSKA KORELACIJA: trenutak kada je visak u zoni
     poceo da raste poredi se sa trenutkom kada je brojilo prestalo
     da broji. Poklapanje ukazuje na brojilo; izostanak na odsustvo.

  3. Sto ostane neobjasnjeno posle brojila je GUBITAK U MREZI — voda
     koja otice pre ikakvog brojila.

Ovo je detektor koji razlikuje odmor od zaglavljenog brojila i koji
otkriva obilazni vod oko brojila, koje je samo po sebi ispravno.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from core.enums import CauseType, DetectorId

from .base import Detector, saturate, subset


class ZoneBalanceDetector(Detector):
    id = DetectorId.D3_ZONE_BALANCE
    REPEAT_MINUTES = 180        # bilans se menja sporo: isti nalaz najvise na 3 sata

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.excess_floor = float(self.cfg.get("excess_ratio_floor", 0.025))
        self.critical = float(self.cfg.get("loss_critical_ratio", 0.30))
        self.min_inlet = float(self.cfg.get("min_inlet_m3", 1.0))
        self.series: dict[str, deque] = {z: deque(maxlen=200) for z in ctx.registry.zone_ids}
        self.rises: dict[str, list[datetime]] = {z: [] for z in ctx.registry.zone_ids}
        self._last_learn: dict[str, datetime] = {}
        self.last_balance: dict[str, object] = {}

    def on_tick(self, summary, ts: datetime) -> None:
        if ts.minute != 0:
            return
        twins = self.ctx.twins
        for zone_id in self.ctx.registry.zone_ids:
            ztwin = twins.zone(zone_id)
            bal = ztwin.balance(ts)
            if bal is None or bal.inlet_m3 < self.min_inlet:
                continue
            self.last_balance[zone_id] = bal

            # jednom dnevno blizanac uci osnovni gubitak
            last = self._last_learn.get(zone_id)
            if last is None or ts - last >= timedelta(hours=24):
                ztwin.learn(bal)
                self._last_learn[zone_id] = ts

            series = self.series[zone_id]
            series.append((ts, bal.excess_ratio))
            self._track_rises(zone_id, series, ts)

            if bal.excess_ratio <= self.excess_floor:
                # nema viska: brojila sa manjkom najverovatnije jednostavno ne trose
                self._attribute_absence(zone_id, ts)
                continue

            self._attribute_excess(zone_id, bal, ts)

    # -- pomocne ----------------------------------------------------------------

    def _track_rises(self, zone_id: str, series: deque, ts: datetime) -> None:
        """
        Belezi trenutke kada je visak u zoni NAGLO PORASTAO.

        Poredi se visak sada i pre 24 h; skok veci od 60% praga je "dogadjaj
        porasta". Prozor bilansa je 24 h, pa se pun efekat vidi tek posto ceo
        prozor "prodje" kroz dogadjaj; uz vreme koje skok treba da bi presao
        prag, stvarni pocetak je oko 18 h ranije. Vise dogadjaja u zoni
        (curenje pa zaglavljeno brojilo) daju vise zapisa, i svako brojilo
        se poredi sa svakim od njih.
        """
        if len(series) < 25:
            return
        now_v = series[-1][1]
        then_v = series[-25][1]
        # u zoni koja vec ima veliki gubitak, sitni porasti se gube u sumu bilansa
        threshold = max(0.6 * self.excess_floor, 0.08 * max(now_v, then_v))
        if now_v - then_v > threshold:
            approx = ts - timedelta(hours=18)
            rises = self.rises[zone_id]
            if not rises or (approx - rises[-1]) > timedelta(hours=30):
                rises.append(approx)
        # zadrzi samo poslednjih 10 dana
        self.rises[zone_id] = [r for r in self.rises[zone_id] if ts - r < timedelta(days=10)]

    def _drop_time(self, meter_id: str) -> datetime | None:
        """Kada je brojilo prestalo (ili gotovo prestalo) da registruje."""
        return self._drop_info(meter_id)[0]

    def _drop_info(self, meter_id: str) -> tuple[datetime | None, bool]:
        """
        Kada je brojilo prestalo da registruje i da li je zastoj POTPUN.

        Razlika je fizicka i vazna: zaglavljen mehanizam ili magnet koji ga
        zaustavi daju tacnu nulu, dok obilazni vod oko brojila propusta deo
        potrosnje pored njega — brojilo i dalje broji, samo manje. Zato se
        neovlasceni prikljucak ne razmatra kod potpunog zastoja.
        """
        twin = self.ctx.twins.meter(meter_id)
        if twin.last_reading is not None and twin.hours_since_volume_change(twin.last_reading.ts) >= 12:
            return twin.last_volume_change, True
        # delimicna registracija: pocetak niza dana sa odnosom ispod 0.5
        recs = twin.recent_days(12)
        start = None
        for rec in reversed(recs):
            if rec.ratio is not None and rec.ratio < 0.5:
                start = datetime.combine(rec.day, datetime.min.time()) + timedelta(hours=12)
            else:
                break
        return start, False

    def _matches_rise(self, zone_id: str, when: datetime | None) -> datetime | None:
        if when is None:
            return None
        # Procena trenutka porasta nosi neizvesnost od nekoliko sati u oba smera,
        # jer zavisi od toga koliko brzo je skok presao prag u prozoru bilansa.
        for rise in self.rises.get(zone_id, []):
            if (rise - timedelta(hours=18)) <= when <= (rise + timedelta(hours=8)):
                return rise
        return None

    def _significant_deficits(self, zone_id: str) -> dict[str, float]:
        """Brojila ciji je manjak veci od 45% ocekivane potrosnje kroz dva dana (sum jednog dana je do 40%)."""
        twins = self.ctx.twins
        result = {}
        for meter_id, deficit in twins.meter_deficits(zone_id, days=2).items():
            expected = 2.0 * twins.meter(meter_id).expected_daily()
            if expected > 80.0 and deficit > 0.45 * expected:
                result[meter_id] = deficit / 2.0          # po danu
        return result

    def _attribute_absence(self, zone_id: str, ts: datetime) -> None:
        if ts.hour != 6:
            return                                     # jednom dnevno, posle zatvorenog dana
        for meter_id, deficit in self._significant_deficits(zone_id).items():
            expected = self.ctx.twins.meter(meter_id).expected_daily()
            share = deficit / expected
            self.emit(meter_id, {CauseType.VACATION: 0.45 + 0.25 * min(1.0, share)},
                      strength=0.6, ts=ts,
                      features={"manjak_l": deficit, "visak_zone": 0.0, "zona": zone_id},
                      note="Brojilo registruje manje, a zona nema visak: voda nije ni potrosena")

    def _attribute_excess(self, zone_id: str, bal, ts: datetime) -> None:
        twins = self.ctx.twins
        excess_l = bal.excess_m3 * 1000.0
        deficits = self._significant_deficits(zone_id)

        matched: dict[str, tuple[float, datetime, datetime, bool]] = {}
        unmatched: dict[str, float] = {}
        for meter_id, deficit in deficits.items():
            stop, full_stop = self._drop_info(meter_id)
            rise = self._matches_rise(zone_id, stop)
            if rise is not None:
                matched[meter_id] = (deficit, stop, rise, full_stop)
            else:
                unmatched[meter_id] = deficit

        # Vremenska podudarnost nije dovoljna: kada vise brojila stane u istom
        # periodu, presudjuje VELICINA. Manjak od 480 l ne moze da objasni visak
        # od 3200 l. Brojila se obradjuju od najveceg manjka nanize, a svako
        # "trosi" deo viska koji objasnjava; sledecem ostaje samo ostatak.
        explained = sum(v[0] for v in matched.values())
        residual = excess_l
        attributions: list[tuple[str, float, float, datetime, datetime, bool]] = []
        for meter_id, (deficit, stop, rise, full_stop) in sorted(matched.items(), key=lambda kv: -kv[1][0]):
            share = min(deficit, residual) / max(excess_l, 1.0)
            attributions.append((meter_id, deficit, share, stop, rise, full_stop))
            residual = max(0.0, residual - deficit)

        unexplained = max(0.0, excess_l - min(explained, excess_l))
        unexplained_ratio = unexplained / max(excess_l, 1.0)

        for meter_id, deficit, share, stop, rise, full_stop in attributions:
            if share < 0.30:
                # Manjak postoji, ali je premali da objasni visak — verovatno
                # ovaj korisnik jednostavno ne trosi vodu.
                self.emit(meter_id, {CauseType.VACATION: 0.40 + 0.25 * (1.0 - share)},
                          strength=0.5, ts=ts,
                          features={"manjak_l": deficit, "visak_zone_l": excess_l, "udeo_u_visku": share,
                                    "zona": zone_id},
                          note=f"Manjak objasnjava samo {share*100:.0f}% viska u zoni: premalo da bi bio uzrok")
                continue
            mass = 0.28 + saturate(share, 0.45, 0.55)
            extra: dict = {}
            if full_stop:
                # tacna nula: obilazni vod otpada, jer bi propustao deo kroz brojilo
                causes = subset(CauseType.STUCK_METER, CauseType.METER_TAMPERING)
                kind = "brojilo je potpuno stalo"
                # Ovde je poznato i da voda protice (visak u zoni). Magnet koji
                # zaustavi tacno 100% protoka je redji od zaglavljenog mehanizma,
                # pa mehanicki kvar dobija malu prednost.
                extra[CauseType.STUCK_METER] = 0.12 * min(1.0, share / 0.5)
            else:
                # brojilo i dalje broji, samo manje: mehanicki kvar otpada
                causes = subset(CauseType.METER_TAMPERING, CauseType.ILLEGAL_CONNECTION)
                kind = "brojilo registruje samo deo potrosnje"
            self.emit(meter_id, {causes: mass, **extra},
                      strength=min(1.0, 0.5 + share * 0.5), ts=ts,
                      features={"manjak_l": deficit, "visak_zone_l": excess_l, "udeo_u_visku": share,
                                "potpun_zastoj": full_stop, "porast_viska": rise.isoformat(),
                                "brojilo_stalo": stop.isoformat(), "zona": zone_id},
                      note=f"Visak u zoni porastao kada je {kind}; objasnjava {share*100:.0f}% viska: "
                           f"voda se trosi, a ne registruje")

        # -- brojila sa manjkom koji se ne poklapa sa viskom
        for meter_id, deficit in unmatched.items():
            if unexplained_ratio > 0.6:
                # visak objasnjava nesto drugo (curenje u mrezi); ovo brojilo verovatno samo ne trosi
                self.emit(meter_id, {CauseType.VACATION: 0.30,
                                     subset(CauseType.STUCK_METER, CauseType.METER_TAMPERING): 0.10},
                          strength=0.35, ts=ts,
                          features={"manjak_l": deficit, "neobjasnjeno_%": unexplained_ratio * 100, "zona": zone_id},
                          note="Manjak bez vremenske veze sa viskom zone")
            else:
                self.emit(meter_id,
                          {subset(CauseType.STUCK_METER, CauseType.METER_TAMPERING, CauseType.ILLEGAL_CONNECTION): 0.30},
                          strength=0.4, ts=ts,
                          features={"manjak_l": deficit, "zona": zone_id},
                          note="Manjak u zoni sa viskom, bez jasne vremenske veze")

        # -- ostatak viska koji nijedno brojilo ne objasnjava
        # Neobjasnjeni ostatak mora da bude i znacajan udeo i znacajna kolicina:
        # inace bi svako brojilo koje ne objasni visak u celini proizvelo lazan
        # nalaz o curenju u mrezi.
        if unexplained_ratio > 0.55 and unexplained > 600.0:
            # mali visak moze biti i zbir sitnih gresaka merenja: masa raste sa velicinom viska
            mass = 0.2 + saturate(bal.excess_ratio - self.excess_floor, 0.10, 0.62)
            self.emit(zone_id, {CauseType.NETWORK_LEAK: mass}, subject_kind="zone",
                      strength=min(1.0, 0.5 + bal.excess_ratio * 1.5), ts=ts,
                      features={"visak_%": bal.excess_ratio * 100, "gubitak_%": bal.loss_ratio * 100,
                                "osnova_%": bal.baseline_ratio * 100, "neobjasnjeno_l": unexplained,
                                "ulaz_m3": bal.inlet_m3, "obracunato_m3": bal.billed_m3},
                      note=f"Gubitak zone {bal.loss_ratio*100:.1f}% ({unexplained:.0f} l/dan bez objasnjenja na brojilima)")

    def zone_status(self) -> dict[str, dict]:
        """Za dashboard: trenutni bilans svake zone."""
        return {z: {"gubitak_%": round(b.loss_ratio * 100, 2), "osnova_%": round(b.baseline_ratio * 100, 2),
                    "visak_%": round(b.excess_ratio * 100, 2), "ulaz_m3": round(b.inlet_m3, 2)}
                for z, b in self.last_balance.items()}
