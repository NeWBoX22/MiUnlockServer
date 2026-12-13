"""Fusos horários: detecta o fuso da máquina e converte tudo a partir de um instante absoluto.

O envio do pedido NUNCA depende do fuso da VPS: o relógio trabalha em ns desde a época Unix (UTC)
e a meia-noite de Pequim é calculada com UTC+8 fixo (clock.py). Este módulo serve para *mostrar*
os horários de forma clara (Pequim, o seu fuso e o da máquina) e para o relatório de diferenças.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional

from .clock import BEIJING, SEC

log = logging.getLogger("miunlock.tz")

DEFAULT_USER_TZ = "America/Fortaleza"  # GMT-3, sem horário de verão


def server_tz() -> tzinfo:
    """Fuso local da máquina (o que o sistema operacional informa)."""
    return datetime.now().astimezone().tzinfo or timezone.utc


def load_tz(name: str) -> tzinfo:
    """Nome IANA (America/Fortaleza) ou deslocamento fixo (GMT-3, UTC+5:30). Falhou: fuso da máquina."""
    name = (name or "").strip()
    if name:
        up = name.upper().replace("GMT", "UTC")
        if up.startswith("UTC") and len(up) > 3 and up[3] in "+-":
            sign = -1 if up[3] == "-" else 1
            hh, _, mm = up[4:].partition(":")
            try:
                return timezone(sign * timedelta(hours=int(hh), minutes=int(mm or 0)))
            except ValueError:
                pass
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception as exc:  # nome inexistente ou tzdata ausente
            log.warning("Fuso %r inválido (%s); usando o fuso da máquina", name, exc)
    return server_tz()


def is_valid_tz(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:
        up = name.strip().upper().replace("GMT", "UTC")
        return up.startswith("UTC") and len(up) > 3 and up[3] in "+-" and load_tz(name) is not server_tz()


def offset_of(tz: tzinfo, ns: Optional[int] = None) -> timedelta:
    when = datetime.fromtimestamp((ns if ns is not None else time.time_ns()) / SEC, tz)
    return when.utcoffset() or timedelta(0)


def gmt_label(offset: timedelta) -> str:
    """timedelta -> 'GMT-3', 'GMT+8', 'GMT+5:30'."""
    minutes = int(offset.total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    h, m = divmod(abs(minutes), 60)
    return f"GMT{sign}{h}" + (f":{m:02d}" if m else "")


def fmt(ns: int, tz: tzinfo, millis: bool = False) -> str:
    when = datetime.fromtimestamp(ns / SEC, tz)
    text = when.strftime("%d/%m/%Y %H:%M:%S") + (f".{when.microsecond // 1000:03d}" if millis else "")
    return f"{text} ({gmt_label(when.utcoffset() or timedelta(0))})"


def discord_ts(ns: int, style: str = "F") -> str:
    """Marcador de horário do Discord: cada pessoa vê no próprio fuso (R = relativo)."""
    return f"<t:{ns // SEC}:{style}>"


def describe_zones(user_tz_name: str, ns: Optional[int] = None) -> dict:
    """Resumo dos três fusos para o painel de status."""
    ns = time.time_ns() if ns is None else ns
    user = load_tz(user_tz_name)
    srv = server_tz()
    bj_off, user_off, srv_off = offset_of(BEIJING, ns), offset_of(user, ns), offset_of(srv, ns)
    diff_h = (bj_off - user_off).total_seconds() / 3600
    return {
        "beijing": fmt(ns, BEIJING),
        "user": fmt(ns, user),
        "server": fmt(ns, srv),
        "user_name": user_tz_name or "fuso da máquina",
        "server_name": datetime.fromtimestamp(ns / SEC).astimezone().tzname() or "local",
        "bj_ahead_of_user_h": diff_h,
        "bj_ahead_of_server_h": (bj_off - srv_off).total_seconds() / 3600,
    }


def midnight_in_user_tz(midnight_ns: int, user_tz_name: str) -> str:
    return fmt(midnight_ns, load_tz(user_tz_name))
