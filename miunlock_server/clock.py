"""Hora sincronizada por NTP e cálculo da meia-noite de Pequim (UTC+8, sem horário de verão)."""
from __future__ import annotations

import logging
import socket
import struct
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

log = logging.getLogger("miunlock.clock")

BEIJING = timezone(timedelta(hours=8))
NTP_EPOCH_OFFSET = 2_208_988_800
SEC = 10**9


def query_ntp(host: str, timeout: float = 5.0) -> Tuple[int, int]:
    """Devolve (unix_ns estimado, monotonic_ns do mesmo instante)."""
    packet = b"\x1b" + 47 * b"\0"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        t0 = time.monotonic_ns()
        sock.sendto(packet, (host, 123))
        data, _ = sock.recvfrom(512)
        t1 = time.monotonic_ns()
    if len(data) < 48:
        raise OSError("resposta NTP curta")
    secs, frac = struct.unpack("!II", data[40:48])
    unix_ns = (secs - NTP_EPOCH_OFFSET) * SEC + ((frac * SEC) >> 32)
    return unix_ns + (t1 - t0) // 2, t1  # compensa metade do RTT


def next_midnight_bj_ns(now_ns: int) -> int:
    now = datetime.fromtimestamp(now_ns // SEC, BEIJING)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(nxt.timestamp()) * SEC


def parse_bj(text: str) -> Optional[int]:
    """'2026-08-07 00:00' (GMT+8) -> ns, ou None."""
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(text.strip(), fmt).replace(tzinfo=BEIJING).timestamp()) * SEC
        except ValueError:
            continue
    return None


def format_bj(ns: int) -> str:
    return datetime.fromtimestamp(ns / SEC, BEIJING).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


class Clock:
    def __init__(self, servers: Optional[List[str]] = None) -> None:
        self.servers = servers or ["ntp1.aliyun.com", "time.google.com", "pool.ntp.org"]
        self._base_ns = time.time_ns()
        self._mono_ns = time.monotonic_ns()
        self.synced = False

    def sync(self) -> bool:
        for host in self.servers:
            try:
                base, mono = query_ntp(host)
            except Exception as exc:  # rede, DNS, timeout
                log.warning("NTP %s falhou: %s", host, exc)
                continue
            offset_ms = (base - time.time_ns()) / 1e6
            self._base_ns, self._mono_ns, self.synced = base, mono, True
            log.info("NTP %s: relógio local %+.1f ms em relação à referência", host, -offset_ms)
            return True
        log.warning("Sem NTP: usando o relógio do sistema (confira se o chrony/timesyncd está ativo)")
        self._base_ns, self._mono_ns, self.synced = time.time_ns(), time.monotonic_ns(), False
        return False

    def now_ns(self) -> int:
        return self._base_ns + (time.monotonic_ns() - self._mono_ns)
