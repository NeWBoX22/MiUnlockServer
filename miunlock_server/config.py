"""Configuração: arquivo JSON opcional + variáveis de ambiente (úteis no Docker)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Union


def default_home() -> Path:
    return Path(os.environ.get("MIUNLOCK_HOME", "~/.miunlock-server")).expanduser()


@dataclass
class Config:
    home: Path
    # Antecedência do envio em ms. "auto" = mede o RTT e calcula (como o app Android).
    delay_ms: Union[int, str] = "auto"
    proxy: str = ""  # ex.: http://user:senha@host:porta (só para chamadas à Xiaomi)
    retry_minutes: int = 15
    stop_when_granted: bool = True
    ntp_servers: List[str] = field(
        default_factory=lambda: ["ntp1.aliyun.com", "time.google.com", "pool.ntp.org"]
    )
    telegram_token: str = ""
    telegram_chat_id: str = ""
    discord_webhook: str = ""
    webhook_url: str = ""
    log_level: str = "INFO"
    # Seu fuso (nome IANA ou GMT-3): só para exibir horários. O envio usa sempre UTC+8 de Pequim.
    user_timezone: str = "America/Fortaleza"
    discord_bot_token: str = ""
    discord_guild_id: int = 0
    discord_owner_id: int = 0  # 0 = dono do aplicativo no Discord Developer Portal


def load_config(path=None) -> Config:
    home = default_home()
    file = Path(path).expanduser() if path else Path(os.environ.get("MIUNLOCK_CONFIG", str(home / "config.json")))
    raw = {}
    if file.exists():
        raw = json.loads(file.read_text(encoding="utf-8"))
    notify = raw.get("notify", {})
    tg = notify.get("telegram", {})
    bot = raw.get("discord_bot", {})

    delay = raw.get("delay_ms", "auto")
    if isinstance(delay, str) and delay.strip().isdigit():
        delay = int(delay)
    cfg = Config(
        home=Path(raw.get("home", home)).expanduser(),
        delay_ms=delay,
        proxy=raw.get("proxy", ""),
        retry_minutes=int(raw.get("retry_minutes", 15)),
        stop_when_granted=bool(raw.get("stop_when_granted", True)),
        telegram_token=tg.get("token", ""),
        telegram_chat_id=str(tg.get("chat_id", "")),
        discord_webhook=notify.get("discord_webhook", ""),
        webhook_url=notify.get("webhook_url", ""),
        log_level=raw.get("log_level", "INFO"),
        user_timezone=raw.get("user_timezone", "America/Fortaleza"),
        discord_bot_token=bot.get("token", ""),
        discord_guild_id=int(bot.get("guild_id") or 0),
        discord_owner_id=int(bot.get("owner_id") or 0),
    )
    if "ntp_servers" in raw:
        cfg.ntp_servers = list(raw["ntp_servers"])

    env = os.environ.get
    cfg.proxy = env("MIUNLOCK_PROXY", cfg.proxy)
    cfg.telegram_token = env("MIUNLOCK_TELEGRAM_TOKEN", cfg.telegram_token)
    cfg.telegram_chat_id = env("MIUNLOCK_TELEGRAM_CHAT_ID", cfg.telegram_chat_id)
    cfg.discord_webhook = env("MIUNLOCK_DISCORD_WEBHOOK", cfg.discord_webhook)
    cfg.webhook_url = env("MIUNLOCK_WEBHOOK_URL", cfg.webhook_url)
    cfg.discord_bot_token = env("MIUNLOCK_DISCORD_BOT_TOKEN", cfg.discord_bot_token)
    cfg.discord_guild_id = int(env("MIUNLOCK_DISCORD_GUILD_ID", cfg.discord_guild_id) or 0)
    cfg.discord_owner_id = int(env("MIUNLOCK_DISCORD_OWNER_ID", cfg.discord_owner_id) or 0)
    cfg.user_timezone = env("MIUNLOCK_TIMEZONE", cfg.user_timezone)
    # ajustes feitos pelo bot (/fuso) valem mais que o config.json
    settings = cfg.home / "settings.json"
    if settings.exists():
        try:
            cfg.user_timezone = json.loads(settings.read_text(encoding="utf-8")).get("user_timezone", cfg.user_timezone)
        except (OSError, ValueError):
            pass
    return cfg
