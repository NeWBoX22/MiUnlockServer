"""Status da conta combinando as fontes (portado de AccountStatusChecker.kt).

Ordem: 1) servidor de unlock por token do aparelho (confirma a permissão e diz as horas);
2) Mi Community (bbs), que às vezes mostra "sem pedido" mesmo com permissão já concedida.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from .community import LOGIN_CODES, StateResult
from .unlock_status import ZONE_CODES, Outcome

log = logging.getLogger("miunlock.checker")


@dataclass
class AccountStatus:
    granted: bool = False
    wait_hours: Optional[int] = None
    deadline: str = ""
    source: str = ""
    can_apply: bool = False
    message: str = ""
    failed: bool = False  # a checagem falhou (rede/sessão): isso NÃO é "sem permissão"
    needs_login: bool = False
    too_new: bool = False


def check_account(bbs_state: Optional[Callable[[], StateResult]],
                  by_token: Optional[Callable[[], Outcome]]) -> AccountStatus:
    transport_failed = False
    if by_token is not None:
        out = by_token()
        if out.ok:
            return AccountStatus(granted=True, source="token",
                                 message="🎉 PERMISSÃO CONCEDIDA — já é possível desbloquear")
        if out.wait_hours:  # código 20036: há permissão, falta cumprir a espera obrigatória
            return AccountStatus(granted=True, wait_hours=out.wait_hours, source="token",
                                 message=f"⏳ Permissão concedida, faltam {out.wait_hours} h de espera")
        if out.code in ZONE_CODES:
            pass  # "não vinculado/zona errada" não cancela a aprovação: decide o Mi Community
        elif out.code is None:
            log.info("status por token sem resposta do servidor: %s", out.message)
            transport_failed = True
        else:
            log.info("status por token sem conclusão: %s %s", out.code, out.message)
    return _bbs(bbs_state, transport_failed)


def _bbs(bbs_state: Optional[Callable[[], StateResult]], transport_failed: bool) -> AccountStatus:
    if bbs_state is None:
        return AccountStatus(
            source="nenhuma", failed=True,
            message=("Sem conexão com o servidor da Xiaomi — verifique a internet e tente de novo"
                     if transport_failed else
                     "Status desconhecido: faça login ou informe o token do aparelho"))
    state = bbs_state()
    if state.code == 1:
        msg = (f"🎉 PERMISSÃO CONCEDIDA! Acesso liberado até {state.deadline}" if state.deadline
               else "🎉 PERMISSÃO CONCEDIDA — já é possível desbloquear")
        return AccountStatus(granted=True, deadline=state.deadline, source="bbs", message=msg)
    if state.code == 2:
        return AccountStatus(can_apply=True, source="bbs", message="📋 Nenhum pedido enviado — pode pedir")
    if state.code == 3:
        return AccountStatus(source="bbs", deadline=state.deadline,
                             message=f"⛔ Erro da conta. Tente novamente depois de {state.deadline} (GMT+8)")
    if state.code == 4:
        return AccountStatus(source="bbs", too_new=True, message="⛔ Conta criada há menos de 30 dias")
    return AccountStatus(source="bbs", failed=True, message=state.message,
                         needs_login=state.raw_code in LOGIN_CODES)
