"""
AquaVigil / network / payload.py

Format poruke izmedju mernog uredjaja i platforme.

Poruka nosi paket uzoraka: uredjaj meri na svakih 15 minuta, a salje
na svakih nekoliko sati, pa jedna poruka sadrzi vise uzoraka. Tako rade
stvarni NB-IoT vodomeri — svako javljanje kosta bateriju, pa se podaci
skupljaju.

Slojevi poruke:
  1. binarno pakovanje uzoraka (struct) — 25 bajtova po uzorku
  2. CRC-16 nad celim sadrzajem — otkriva ostecenje
  3. AES-128-GCM sifrovanje — poverljivost i potvrda porekla
  4. zaglavlje u otvorenom: identifikator uredjaja i redni broj,
     jer platforma mora da zna ciji kljuc da upotrebi

Kljuc svakog uredjaja se izvodi iz glavnog kljuca preko HKDF-a sa
identifikatorom uredjaja. Kompromitovanje jednog brojila ne otkriva
kljuceve ostalih.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core.enums import DeviceMode, ValveState

EPOCH = datetime(2020, 1, 1)
PROTOCOL_VERSION = 1
METER_ID_BYTES = 12

# Zastavice uzorka (jedan bajt)
FLAG_REVERSE = 0x01
FLAG_MAGNET = 0x02
FLAG_TAMPER = 0x04
FLAG_HAS_QUALITY = 0x08
FLAG_ALARM_PUSH = 0x10

MODES = list(DeviceMode)
VALVES = list(ValveState)

# Format jednog uzorka (little-endian):
#   I  minuta od EPOCH             (4)
#   I  stanje brojila u litrima    (4)
#   i  protok l/h x10              (4)
#   H  potrosnja intervala l x10   (2)
#   H  pritisak bar x100           (2)
#   h  temperatura C x10           (2)
#   H  mutnoca NTU x100            (2)
#   B  zastavice                   (1)
#   B  baterija %                  (1)
#   b  RSSI dBm                    (1)
#   B  rezim                       (1)
#   B  ventil                      (1)
SAMPLE_FMT = "<IIiHHhHBBbBB"
SAMPLE_SIZE = struct.calcsize(SAMPLE_FMT)

BODY_HEADER_FMT = "<BHH"                              # verzija, broj uzoraka, CRC
CLEAR_HEADER_FMT = f"<{METER_ID_BYTES}sI12s"          # meter_id, seq, nonce
CLEAR_HEADER_SIZE = struct.calcsize(CLEAR_HEADER_FMT)
GCM_TAG_SIZE = 16


@dataclass
class Sample:
    """Jedno merenje na uredjaju — sirovi oblik pre nego sto postane Reading."""

    ts: datetime
    volume_l: float
    flow_lph: float
    interval_l: float
    pressure_bar: float
    temperature_c: float
    turbidity_ntu: float
    reverse: bool = False
    magnet: bool = False
    tamper: bool = False
    has_quality: bool = False
    battery_pct: float = 100.0
    rssi_dbm: float = -90.0
    mode: DeviceMode = DeviceMode.NORMAL
    valve: ValveState = ValveState.OPEN
    alarm_push: bool = False

    @property
    def flags(self) -> int:
        value = 0
        if self.reverse:
            value |= FLAG_REVERSE
        if self.magnet:
            value |= FLAG_MAGNET
        if self.tamper:
            value |= FLAG_TAMPER
        if self.has_quality:
            value |= FLAG_HAS_QUALITY
        if self.alarm_push:
            value |= FLAG_ALARM_PUSH
        return value


@dataclass
class Packet:
    """Paket uzoraka koji uredjaj salje u jednom javljanju."""

    meter_id: str
    seq: int
    samples: list[Sample] = field(default_factory=list)
    sent_at: datetime | None = None
    is_alarm: bool = False

    @property
    def size_bytes(self) -> int:
        return (CLEAR_HEADER_SIZE + struct.calcsize(BODY_HEADER_FMT)
                + len(self.samples) * SAMPLE_SIZE + GCM_TAG_SIZE)


class PayloadError(Exception):
    """Neispravna, ostecena ili lazna poruka."""


def crc16(data: bytes) -> int:
    """CRC-16/CCITT."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


class KeyRing:
    """Izvodi kljuc svakog uredjaja iz glavnog kljuca (HKDF-SHA256)."""

    def __init__(self, master_key_hex: str) -> None:
        self.master = bytes.fromhex(master_key_hex)
        self.generation = 0
        self._cache: dict[tuple[str, int], bytes] = {}

    def key_for(self, meter_id: str, generation: int | None = None) -> bytes:
        gen = self.generation if generation is None else generation
        cache_key = (meter_id, gen)
        if cache_key not in self._cache:
            self._cache[cache_key] = HKDF(
                algorithm=hashes.SHA256(), length=16,
                salt=f"aquavigil-gen-{gen}".encode(), info=meter_id.encode(),
            ).derive(self.master)
        return self._cache[cache_key]

    def rotate(self) -> int:
        """Nova generacija kljuceva — svi uredjaji dobijaju nove kljuceve."""
        self.generation += 1
        return self.generation


def _clamp(value: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, round(value))))


def encode_sample(sample: Sample) -> bytes:
    minutes = int((sample.ts - EPOCH).total_seconds() // 60)
    return struct.pack(
        SAMPLE_FMT,
        _clamp(minutes, 0, 0xFFFFFFFF),
        _clamp(sample.volume_l, 0, 0xFFFFFFFF),
        _clamp(sample.flow_lph * 10, -2**31, 2**31 - 1),
        _clamp(sample.interval_l * 10, 0, 0xFFFF),
        _clamp(sample.pressure_bar * 100, 0, 0xFFFF),
        _clamp(sample.temperature_c * 10, -32768, 32767),
        _clamp(sample.turbidity_ntu * 100, 0, 0xFFFF),
        sample.flags,
        _clamp(sample.battery_pct, 0, 100),
        _clamp(sample.rssi_dbm, -128, 127),
        MODES.index(sample.mode),
        VALVES.index(sample.valve),
    )


def decode_sample(raw: bytes) -> Sample:
    (minutes, volume, flow, interval, pressure, temp, turb,
     flags, battery, rssi, mode, valve) = struct.unpack(SAMPLE_FMT, raw)
    return Sample(
        ts=EPOCH + timedelta(minutes=minutes),
        volume_l=float(volume),
        flow_lph=flow / 10.0,
        interval_l=interval / 10.0,
        pressure_bar=pressure / 100.0,
        temperature_c=temp / 10.0,
        turbidity_ntu=turb / 100.0,
        reverse=bool(flags & FLAG_REVERSE),
        magnet=bool(flags & FLAG_MAGNET),
        tamper=bool(flags & FLAG_TAMPER),
        has_quality=bool(flags & FLAG_HAS_QUALITY),
        alarm_push=bool(flags & FLAG_ALARM_PUSH),
        battery_pct=float(battery),
        rssi_dbm=float(rssi),
        mode=MODES[mode] if mode < len(MODES) else DeviceMode.NORMAL,
        valve=VALVES[valve] if valve < len(VALVES) else ValveState.OPEN,
    )


def encode_packet(packet: Packet, key: bytes) -> bytes:
    """Pakuje, potpisuje CRC-om i sifruje. Vraca bajtove spremne za slanje."""
    if len(packet.samples) > 0xFFFF:
        raise PayloadError("Previse uzoraka u paketu.")

    body = b"".join(encode_sample(s) for s in packet.samples)
    plaintext = struct.pack(BODY_HEADER_FMT, PROTOCOL_VERSION, len(packet.samples), crc16(body)) + body

    meter_bytes = packet.meter_id.encode()[:METER_ID_BYTES].ljust(METER_ID_BYTES, b"\x00")
    nonce = os.urandom(12)
    header = struct.pack(CLEAR_HEADER_FMT, meter_bytes, packet.seq & 0xFFFFFFFF, nonce)

    # Zaglavlje ulazi u autentifikaciju (AAD): izmena seq-a ili meter_id-a rusi potpis.
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, header)
    return header + ciphertext


def peek_header(raw: bytes) -> tuple[str, int]:
    """Cita meter_id i seq iz otvorenog zaglavlja bez desifrovanja."""
    if len(raw) < CLEAR_HEADER_SIZE:
        raise PayloadError("Poruka kraca od zaglavlja.")
    meter_bytes, seq, _ = struct.unpack(CLEAR_HEADER_FMT, raw[:CLEAR_HEADER_SIZE])
    return meter_bytes.rstrip(b"\x00").decode(errors="replace"), seq


def decode_packet(raw: bytes, key: bytes) -> Packet:
    """Desifruje i proverava. Baca PayloadError za svaku neispravnost."""
    meter_id, seq = peek_header(raw)
    header = raw[:CLEAR_HEADER_SIZE]
    _, _, nonce = struct.unpack(CLEAR_HEADER_FMT, header)

    try:
        plaintext = AESGCM(key).decrypt(nonce, raw[CLEAR_HEADER_SIZE:], header)
    except Exception as exc:  # noqa: BLE001 — InvalidTag i slicno
        raise PayloadError("Neispravan potpis: pogresan kljuc ili izmenjena poruka.") from exc

    head_size = struct.calcsize(BODY_HEADER_FMT)
    version, count, crc = struct.unpack(BODY_HEADER_FMT, plaintext[:head_size])
    if version != PROTOCOL_VERSION:
        raise PayloadError(f"Nepodrzana verzija protokola: {version}")

    body = plaintext[head_size:]
    if len(body) != count * SAMPLE_SIZE:
        raise PayloadError("Duzina tela ne odgovara broju uzoraka.")
    if crc16(body) != crc:
        raise PayloadError("CRC ne odgovara: osteceni podaci.")

    samples = [decode_sample(body[i * SAMPLE_SIZE:(i + 1) * SAMPLE_SIZE]) for i in range(count)]
    return Packet(meter_id=meter_id, seq=seq, samples=samples,
                  is_alarm=any(s.alarm_push for s in samples))
