"""
AquaVigil / network

Komunikacioni sloj izmedju mernih uredjaja i platforme.

  * payload.py    — format poruke, CRC, AES-128-GCM, izvodjenje kljuceva
  * transport.py  — model radio kanala sa gubitkom paketa i ponavljanjem
  * gateway.py    — prijem, provera, pretvaranje u ocitavanja, downlink komandi
  * ledger.py     — lanac heseva nad porukama, komandama i alarmima
"""

from .payload import (
    SAMPLE_SIZE,
    KeyRing,
    Packet,
    PayloadError,
    Sample,
    crc16,
    decode_packet,
    encode_packet,
    peek_header,
)
from .transport import Delivery, LinkStats, RadioChannel
from .gateway import Gateway, GatewayStats
from .ledger import IntegrityService

__all__ = [
    "Sample", "Packet", "KeyRing", "PayloadError", "encode_packet", "decode_packet",
    "peek_header", "crc16", "SAMPLE_SIZE",
    "RadioChannel", "Delivery", "LinkStats",
    "Gateway", "GatewayStats", "IntegrityService",
]
