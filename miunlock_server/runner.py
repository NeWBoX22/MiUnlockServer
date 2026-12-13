"""Ciclo de pedido + modo daemon 24/7 (porta e amplia UnlockService.kt).

Um ciclo: renova a sessão -> consulta o status -> espera a meia-noite de Pequim
(menos a antecedência) -> envia o pedido -> confere o status real.
O daemon repete isso todos os dias até a permissão sair.
"""
from __future__ import annotations

import logging
import signal
import threading
import time
from dataclasses import dataclass
from typing import Optional

from .checker import AccountStatus, check_account
from .clock import SEC, Clock, format_bj, next_midnight_bj_ns, parse_bj
from .community import ApplyResult, CommunityClient
from .config import Config
from .events import ERROR, INFO, OK, WARN, Reporter
from .notify import Notifier
from .passport import LoginRequired, XiaomiError, exchange_bbs
from .store import Store
from .unlock_status import refresh_unlock_session, session_valid, status_by_token

log = logging.getLogger("miunlock.runner")

LEAD_NS = 600 * SEC          # acorda 10 min antes: renova sessão, mede RTT, sincroniza NTP
TOKEN_MAX_AGE_S = 6 * 3600   # renova o token do Mi Community a cada 6 h


class SessionExpired(Exception):
    pass


@dataclass
class CycleResult:
    kind: str  # granted | applied | rejected | blocked | too_new | failed | session | stopped
    message: str
    sleep_s: float = 0.0
    retry_ns: int = 0  # quando a Xiaomi mandou tentar de novo (instante absoluto), se informou


class Runner:
    def __init__(self, cfg: Config, store: Store, notifier: Notifier,
                 dry_run: bool = False, test_in_s: Optional[float] = None,
                 reporter: Optional[Reporter] = None) -> None:
        self.cfg, self.store, self.notifier = cfg, store, notifier
        self.reporter = reporter or Reporter()
        self._last_event_key = ""
        self.dry_run, self.test_in_s = dry_run, test_in_s
        self.clock = Clock(cfg.ntp_servers)
        self.stop = threading.Event()

    # ------------------------------------------------------------ sessões
    def apply_client(self, force: bool = False) -> CommunityClient:
        sess = self.store.read("apply_session.json")
        if not sess or not sess.get("passport"):
            self.reporter.update(session_saved=False, auth="sem sessão")
            raise SessionExpired("Nenhuma sessão salva. Rode /setup no Discord (ou: python -m miunlock_server login)")
        svc = sess.get("service") or {}
        self.reporter.update(session_saved=True, uid=str(svc.get("user_id", "")))
        stale = time.time() - svc.get("obtained_at", 0) > TOKEN_MAX_AGE_S
        if force or stale or not svc.get("token"):
            try:
                fresh = exchange_bbs(sess["passport"], self.cfg.proxy)
            except LoginRequired as exc:
                self.reporter.update(auth="expirada")
                self.reporter.event(ERROR, "Sessão expirada", "A Xiaomi pediu login de novo. Use /setup.")
                raise SessionExpired(str(exc))
            except Exception as exc:
                if not svc.get("token"):
                    raise
                log.warning("Não foi possível renovar o token (%s); usando o salvo", exc)
            else:
                svc = {"token": fresh["token"], "device_id": fresh["device_id"],
                       "user_id": fresh["user_id"], "obtained_at": time.time()}
                sess["service"] = svc
                sess["passport"].update(fresh.get("passport_updates", {}))
                self.store.write("apply_session.json", sess)
                log.info("Token do Mi Community renovado")
                self.reporter.update(auth="autenticado", token_renewed_ns=self.clock.now_ns())
                self.reporter.event(OK, "Sessão renovada", "Token do Mi Community renovado.")
        self.reporter.update(auth="autenticado")
        return CommunityClient(svc["token"], svc["device_id"], self.cfg.proxy)

    def _unlock_session(self) -> Optional[dict]:
        sess = self.store.read("unlock_session.json")
        if not session_valid(sess):
            return None
        fresh = refresh_unlock_session(sess, self.cfg.proxy)
        if fresh != sess:
            self.store.write("unlock_session.json", fresh)
        return fresh

    def status(self, client: Optional[CommunityClient]) -> AccountStatus:
        unlock = self._unlock_session()
        saved = self.store.read("device_token.json")
        self.reporter.update(unlock_session=bool(unlock), device_token=bool(saved),
                             device_product=(saved or {}).get("product", ""))
        by_token = None
        if unlock and saved:
            if saved.get("uid") and saved["uid"] != unlock.get("user_id"):
                log.warning("Token lido sob o uid %s, sessão do uid %s: ignorando o token",
                            saved["uid"], unlock.get("user_id"))
            else:
                by_token = lambda: status_by_token(unlock, saved, self.cfg.proxy)  # noqa: E731
        last: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                st = check_account(client.state if client else None, by_token)
                self.reporter.update(account_message=st.message, account_source=st.source,
                                     granted=st.granted, wait_hours=st.wait_hours,
                                     blocked_deadline=("" if st.can_apply else st.deadline),
                                     checked_ns=self.clock.now_ns())
                return st
            except Exception as exc:
                last = exc
                log.warning("Consulta de status falhou (%d/3): %s", attempt, exc)
                if self.stop.wait(1.0 * attempt):
                    break
        return AccountStatus(source="erro", failed=True, message=f"Erro ao consultar o status: {last}")

    # ------------------------------------------------------------ espera
    def _sleep_until(self, target_ns: int) -> bool:
        beat = 0
        while not self.stop.is_set():
            rem = target_ns - self.clock.now_ns()
            if rem <= 0:
                return True
            if beat % 60 == 0:  # ~1 vez por hora
                log.info("Aguardando… faltam %.1f h para %s (Pequim)", rem / SEC / 3600, format_bj(target_ns))
            beat += 1
            self.stop.wait(min(rem / SEC, 60.0))
        return False

    def _wait_until(self, target_ns: int, client: CommunityClient) -> bool:
        """Espera precisa: dorme em blocos e, nos últimos ~300 ms, fica em laço ativo."""
        warmed = set()
        while not self.stop.is_set():
            rem = target_ns - self.clock.now_ns()
            if rem <= 0:
                return True
            for mark in (10 * SEC, 2 * SEC):
                if rem <= mark and mark not in warmed:
                    warmed.add(mark)
                    threading.Thread(target=client.warm_up, daemon=True).start()
            if rem > 300_000_000:
                time.sleep(min(1.0, (rem - 200_000_000) / SEC))
        return False

    # ------------------------------------------------------------ ciclo
    def cycle(self) -> CycleResult:
        client = self.apply_client()
        status = self.status(client)
        if status.needs_login:
            client = self.apply_client(force=True)
            status = self.status(client)
        log.info("Status: %s (fonte: %s)", status.message, status.source)
        if status.needs_login:
            raise SessionExpired("O Mi Community recusou a sessão. Faça login de novo.")
        if status.granted:
            return CycleResult("granted", status.message)
        if status.failed:
            return CycleResult("failed", status.message, self.cfg.retry_minutes * 60)
        if status.too_new:
            return CycleResult("too_new", status.message, 6 * 3600)
        if not status.can_apply:
            return CycleResult("blocked", status.message, self._until_deadline(status.deadline))
        return self._attempt(client)

    def _until_deadline(self, deadline: str) -> float:
        target = parse_bj(deadline) if deadline else None
        if target is None:
            return 3600.0
        secs = (target - LEAD_NS - self.clock.now_ns()) / SEC
        return min(max(secs, 600.0), 12 * 3600.0)

    def _attempt(self, client: CommunityClient) -> CycleResult:
        self.clock.sync()
        now = self.clock.now_ns()
        if self.test_in_s is not None:  # modo de teste: dispara daqui a N s, sem esperar a meia-noite
            midnight = now + int(self.test_in_s * SEC)
        else:
            midnight = next_midnight_bj_ns(now)
            if midnight - now > LEAD_NS:
                log.info("Janela de envio: %s (Pequim)", format_bj(midnight))
                self.notifier.once(f"agendado:{midnight}",
                                   f"⏳ Pedido agendado para {format_bj(midnight)[:19]} (Pequim).")
                self.reporter.update(phase="aguardando a janela", next_send_ns=midnight)
                self.reporter.event(INFO, "Pedido agendado",
                                    f"Envio na meia-noite de Pequim: {format_bj(midnight)[:19]} (GMT+8).")
                if not self._sleep_until(midnight - LEAD_NS):
                    return CycleResult("stopped", "interrompido")
                self.clock.sync()
                client = self.apply_client(force=True)
                status = self.status(client)  # pode ter mudado durante a espera
                if status.granted:
                    return CycleResult("granted", status.message)
                if not status.can_apply:
                    return CycleResult("failed", status.message, 300)
                now = self.clock.now_ns()
                if now >= midnight:
                    midnight = next_midnight_bj_ns(now)

        delay = self.cfg.delay_ms
        if delay == "auto":
            try:
                rtts, delay = client.measure()
                log.info("RTTs: %s ms -> antecedência recomendada %d ms", rtts, delay)
                self.reporter.update(rtts_ms=rtts)
            except Exception as exc:
                delay = 500
                log.warning("Não deu para medir o RTT (%s); usando %d ms", exc, delay)
        target = midnight - int(delay) * 10**6
        if self.test_in_s is not None:
            target = midnight
        log.info("Envio alvo: %s (Pequim), antecedência %s ms", format_bj(target), delay)
        self.reporter.update(phase="pronto para enviar", next_send_ns=midnight, target_send_ns=target,
                             lead_ms=int(delay), ntp_synced=self.clock.synced)
        if not self._wait_until(target, client):
            return CycleResult("stopped", "interrompido")

        self.reporter.update(phase="enviando")
        t_send = self.clock.now_ns()
        result = self._send(client)
        t_recv = self.clock.now_ns()
        if not self.dry_run:
            self.reporter.bump_attempt(format_bj(t_send)[:10])
        sent = f"enviado {format_bj(t_send)}, resposta {format_bj(t_recv)} (Pequim)"
        if result.server_ts:
            sent += f", ts do servidor {format_bj(int(result.server_ts) * SEC)[:19]}"
        log.info("Resultado: %s | %s", result.message, sent)

        if not result.successful and not self.dry_run:
            log.info("Resposta sem sucesso explícito: conferindo o status real…")
            self.stop.wait(1.5)
            after = self.status(client)
            if after.granted:
                result = ApplyResult(1, "Acesso obtido! (a Xiaomi devolveu limite/erro, mas a permissão está ativa)",
                                     result.server_ts, True)
            elif result.needs_state_check:
                result.message = f"A Xiaomi não confirmou o pedido. {after.message}"
        message = f"{result.message}\n{sent}"
        self.reporter.update(last_attempt={"sent_ns": t_send, "received_ns": t_recv, "ok": result.successful,
                                           "message": result.message, "dry_run": self.dry_run})
        if result.successful:
            return CycleResult("applied", message, 300)
        # A Xiaomi disse quando tentar de novo? Então dormimos até lá (menos a antecedência), em vez de insistir.
        retry_ns = parse_bj(result.deadline) if result.deadline else None
        if retry_ns:
            return CycleResult("rejected", message, self._until_deadline(result.deadline), retry_ns or 0)
        return CycleResult("rejected", message, 60)

    def _send(self, client: CommunityClient) -> ApplyResult:
        last: Optional[Exception] = None
        for attempt in range(1, 7):  # só falhas de rede/HTTP são repetidas, como no app
            try:
                if self.dry_run:
                    client.state()
                    return ApplyResult(0, "[dry-run] o pedido NÃO foi enviado (consultei o status no lugar)")
                return client.apply()
            except Exception as exc:
                last = exc
                log.warning("Envio falhou (%d/6): %s", attempt, exc)
                time.sleep(min(0.3 * attempt, 2.0))
        raise XiaomiError(f"Falha de rede ao enviar o pedido: {last}")

    # ------------------------------------------------------------ daemon
    def _notify(self, res: CycleResult) -> None:
        day = format_bj(self.clock.now_ns())[:10]
        table = {
            "granted": ("granted", "🎉 " + res.message),
            "applied": (f"applied:{day}", "✅ Pedido enviado.\n" + res.message),
            "rejected": (f"rejected:{day}", "❌ Pedido não aceito.\n" + res.message),
            "blocked": (f"blocked:{res.message}", res.message),
            "too_new": ("too_new", res.message),
            "failed": (f"failed:{res.message}", "⚠️ " + res.message),
            "session": ("session", "🔑 " + res.message),
        }
        if res.kind in table:
            key, text = table[res.kind]
            self.notifier.once(key, text)
            self._report(res, key)

    def _report(self, res: CycleResult, key: str) -> None:
        """Uma linha no histórico (canal #logs) por evento novo; repetições idênticas não fazem spam."""
        if key == self._last_event_key:
            return
        self._last_event_key = key
        titles = {
            "granted": (OK, "Permissão concedida"),
            "applied": (OK, "Pedido enviado"),
            "rejected": (WARN, "Pedido não aceito"),
            "blocked": (WARN, "Conta bloqueada até uma data"),
            "too_new": (WARN, "Conta com menos de 30 dias"),
            "failed": (ERROR, "Falha"),
            "session": (ERROR, "Sessão expirada"),
        }
        level, title = titles[res.kind]
        text = res.message
        if res.retry_ns:
            text += f"\nNova tentativa a partir de: {format_bj(res.retry_ns)[:19]} (Pequim, GMT+8)"
        self.reporter.event(level, title, text)

    def install_signals(self) -> None:
        def handler(signum, _frame):
            log.info("Sinal %s recebido: encerrando…", signum)
            self.stop.set()
        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)

    def run_once(self) -> CycleResult:
        try:
            res = self.cycle()
        except SessionExpired as exc:
            res = CycleResult("session", str(exc), 3600)
        self._notify(res)
        return res

    def daemon(self, handle_signals: bool = True) -> int:
        if handle_signals:  # o bot roda o daemon numa thread: lá só o thread principal pode registrar sinais
            self.install_signals()
        log.info("Daemon iniciado (proxy: %s, antecedência: %s)", "sim" if self.cfg.proxy else "não",
                 self.cfg.delay_ms)
        failures = 0
        self.reporter.update(daemon_running=True, daemon_started_ns=time.time_ns(), phase="iniciando")
        while not self.stop.is_set():
            try:
                res = self.run_once()
            except Exception as exc:
                failures += 1
                log.exception("Erro inesperado no ciclo")
                res = CycleResult("failed", f"Erro inesperado: {exc}",
                                  min(self.cfg.retry_minutes * 60 * failures, 3600))
                self._notify(res)
            else:
                failures = 0
            log.info("Ciclo: %s — %s", res.kind, res.message.splitlines()[0] if res.message else "")
            self.reporter.update(last_cycle=res.kind, last_cycle_message=res.message.splitlines()[0] if res.message else "")
            if res.kind == "granted" and self.cfg.stop_when_granted:
                log.info("Permissão concedida: encerrando o daemon.")
                self.reporter.update(daemon_running=False, phase="concluído (permissão concedida)")
                return 0
            if res.sleep_s > 0:
                log.info("Próxima checagem em %.0f min", res.sleep_s / 60)
                self.reporter.update(phase="dormindo até a próxima checagem",
                                     next_check_ns=self.clock.now_ns() + int(res.sleep_s * SEC))
                self.stop.wait(res.sleep_s)
        self.reporter.update(daemon_running=False, phase="parado")
        return 0
