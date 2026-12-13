"""API do Mi Community: status do pedido e envio (portado de XiaomiApi.kt)."""
from __future__ import annotations

import logging
import math
import statistics
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .passport import Client, XiaomiError, block_cookies

log = logging.getLogger("miunlock.community")

STATE_URL = "https://sgp-api.buy.mi.com/bbs/api/global/user/bl-switch/state"
APPLY_URL = "https://sgp-api.buy.mi.com/bbs/api/global/apply/bl-auth"
CODE_MAYBE_APPLIED = 100003
LOGIN_CODES = (100004, 10004)

CHECK_SAMPLES = 7
MIN_DELAY_MS, MAX_DELAY_MS, STEP_MS, SAFETY_MS = 50, 3000, 50, 50


@dataclass
class StateResult:
    code: int  # 1 liberado, 2 pode pedir, 3 bloqueado até deadline, 4 conta nova, 5 desconhecido, -1 erro
    message: str
    deadline: str = ""
    is_pass: int = -1
    button_state: int = -1
    raw_code: int = 0


@dataclass
class ApplyResult:
    code: int
    message: str
    server_ts: Optional[int] = None
    successful: bool = False
    needs_state_check: bool = False
    deadline: str = ""  # "tente novamente depois de" (GMT+8), quando a Xiaomi informa


def error_message(code: int, fallback: str) -> str:
    return {
        100001: "Erro de parâmetros",
        100002: "Erro de token CSRF",
        100003: "Operação não concluída",
        100004: "É preciso fazer login novamente",
        10004: "É preciso fazer login novamente",
        100009: "Conta bloqueada",
    }.get(code, f"{fallback} (código {code})")


def _server_message(root: dict) -> str:
    return root.get("msg") or root.get("message") or "Erro da API"


def parse_state(root: dict) -> StateResult:
    code = root.get("code", -1)
    if code != 0:
        return StateResult(-1, error_message(code, _server_message(root)), raw_code=code)
    data = root.get("data")
    if not isinstance(data, dict):
        return StateResult(-1, "Resposta vazia do servidor")
    deadline = data.get("deadline_format") or ""
    is_pass, button = data.get("is_pass", -1), data.get("button_state", -1)
    # Combinações explícitas: não inventamos motivo que o servidor não deu.
    if is_pass == 1:
        return StateResult(1, f"Acesso ao desbloqueio já concedido até {deadline}", deadline, is_pass, button)
    if is_pass == 4 and button == 1:
        return StateResult(2, "Pode enviar o pedido", deadline, is_pass, button)
    if is_pass == 4 and button == 2:
        return StateResult(3, f"Erro da conta. Tente novamente depois de {deadline} (GMT+8)", deadline, is_pass, button)
    if is_pass == 4 and button == 3:
        return StateResult(4, "Conta criada há menos de 30 dias", deadline, is_pass, button)
    return StateResult(
        5,
        f"A Xiaomi devolveu um status desconhecido (is_pass={is_pass}, button_state={button}). "
        "Confira o pedido no Mi Community",
        deadline, is_pass, button,
    )


def parse_apply(root: dict) -> ApplyResult:
    ts = root.get("ts") or None
    code = root.get("code", -1)
    if code == CODE_MAYBE_APPLIED:
        # Nem confirmação nem recusa: quem decide é a consulta de status.
        return ApplyResult(7, "A Xiaomi não confirmou o pedido explicitamente. Verificando o status…", ts,
                           needs_state_check=True)
    if code != 0:
        return ApplyResult(-1, error_message(code, _server_message(root)), ts)
    data = root.get("data")
    if not isinstance(data, dict):
        return ApplyResult(-1, "Resposta vazia do servidor", ts)
    deadline = data.get("deadline_format") or ""
    result = data.get("apply_result", -1)
    if result == 1:
        return ApplyResult(1, "Pedido enviado com sucesso", ts, True)
    if result in (2, 4):
        return ApplyResult(2, f"Erro da conta. Tente novamente depois de {deadline}", ts, deadline=deadline)
    if result == 3:
        return ApplyResult(3, f"Limite de pedidos esgotado. Tente novamente depois de {deadline} (GMT+8)", ts,
                           deadline=deadline)
    return ApplyResult(6, f"A Xiaomi não informou o resultado (apply_result={result}). Verificando o status…", ts,
                       needs_state_check=True)


def recommended_delay(samples_ms: List[float]) -> int:
    """Antecedência = (metade mais rápida dos RTTs)/2 + desvio + folga, em passos de 50 ms."""
    fastest = sorted(samples_ms)[: (len(samples_ms) + 1) // 2]
    avg = statistics.mean(fastest)
    dev = statistics.stdev(fastest) if len(fastest) > 1 else 0.0
    value = min(max(avg / 2 + dev + SAFETY_MS, MIN_DELAY_MS), MAX_DELAY_MS)
    return int(math.ceil(value / STEP_MS) * STEP_MS)


class CommunityClient:
    def __init__(self, token: str, device_id: str, proxy: str = "",
                 version_name: str = "5.4.11", version_code: int = 500411) -> None:
        self.token, self.device_id = token, device_id
        self.version_name, self.version_code = version_name, version_code
        self.http = Client(proxy)  # uma sessão só: a conexão TLS aquecida é reaproveitada no envio
        block_cookies(self.http)

    def _headers(self) -> dict:
        return {
            "User-Agent": "okhttp/4.12.0",
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
            "Cookie": (f"new_bbs_serviceToken={self.token};versionCode={self.version_code};"
                       f"versionName={self.version_name};deviceId={self.device_id};"),
        }

    def state(self) -> StateResult:
        resp = self.http.get(STATE_URL, headers=self._headers(), timeout=(5, 10))
        log.debug("state: HTTP %s %s", resp.status_code, resp.text[:300])
        if not resp.ok:
            raise XiaomiError(f"HTTP {resp.status_code} ao consultar o status")
        return parse_state(resp.json())

    def warm_up(self) -> None:
        try:
            r = self.http.get(STATE_URL, headers=self._headers(), timeout=(5, 10))
            log.debug("aquecimento: HTTP %s", r.status_code)
        except Exception as exc:
            log.debug("aquecimento falhou: %s", exc)

    def apply(self) -> ApplyResult:
        resp = self.http.post(APPLY_URL, headers=self._headers(), data=b'{"is_retry":true}', timeout=(5, 10))
        log.info("apply: HTTP %s, %d bytes", resp.status_code, len(resp.content))
        log.debug("apply corpo: %s", resp.text[:600])
        if not resp.ok:
            raise XiaomiError(f"HTTP {resp.status_code} ao enviar o pedido")
        return parse_apply(resp.json())

    def measure(self, samples: int = CHECK_SAMPLES) -> Tuple[List[int], int]:
        rtts: List[float] = []
        for i in range(samples):
            t0 = time.perf_counter()
            self.state()
            rtts.append((time.perf_counter() - t0) * 1000)
            log.info("RTT %d/%d: %d ms", i + 1, samples, rtts[-1])
        return [int(r) for r in rtts], recommended_delay(rtts)
