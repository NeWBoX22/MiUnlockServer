"""Notificações: Telegram, webhook do Discord e webhook genérico (JSON)."""
from __future__ import annotations

import logging

import requests

from .config import Config
from .store import Store

log = logging.getLogger("miunlock.notify")


class Notifier:
    def __init__(self, cfg: Config, store: Store) -> None:
        self.cfg, self.store = cfg, store

    @property
    def enabled(self) -> bool:
        c = self.cfg
        return bool((c.telegram_token and c.telegram_chat_id) or c.discord_webhook or c.webhook_url)

    def send(self, text: str) -> None:
        c = self.cfg
        # Sem proxy aqui: o proxy configurado é só para a Xiaomi.
        if c.telegram_token and c.telegram_chat_id:
            self._post(f"https://api.telegram.org/bot{c.telegram_token}/sendMessage",
                       {"chat_id": c.telegram_chat_id, "text": text}, "telegram")
        if c.discord_webhook:
            self._post(c.discord_webhook, {"content": text[:1900]}, "discord")
        if c.webhook_url:
            self._post(c.webhook_url, {"text": text}, "webhook")

    def once(self, key: str, text: str) -> None:
        """Só notifica quando a chave muda (evita spam a cada ciclo)."""
        state = self.store.read("state.json", {}) or {}
        if state.get("last_notified") == key:
            return
        state["last_notified"] = key
        self.store.write("state.json", state)
        self.send(text)

    @staticmethod
    def _post(url: str, payload: dict, name: str) -> None:
        try:
            r = requests.post(url, json=payload, timeout=15)
            if not r.ok:
                log.warning("notificação %s: HTTP %s", name, r.status_code)
        except Exception as exc:
            # a mensagem de erro do requests pode conter o token na URL: não a registramos
            log.warning("notificação %s falhou (%s)", name, type(exc).__name__)
