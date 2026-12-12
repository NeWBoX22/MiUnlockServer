"""Login na conta Xiaomi e troca de cookies por token de serviço.

Portado de app/src/main/python/mi_auth.py do app Android, mas sem estado global:
cada Passport tem a sua própria sessão HTTP.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
from http.cookiejar import DefaultCookiePolicy
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse

import requests

log = logging.getLogger("miunlock.auth")

SERVICE_LOGIN = "https://account.xiaomi.com/pass/serviceLogin"
SERVICE_LOGIN_AUTH2 = "https://account.xiaomi.com/pass/serviceLoginAuth2"
IDENTITY_LIST = "https://account.xiaomi.com/identity/list"
USER_QUOTA = "https://account.xiaomi.com/identity/pass/sms/userQuota"
SEND_EMAIL = "https://account.xiaomi.com/identity/auth/sendEmailTicket"
SEND_PHONE = "https://account.xiaomi.com/identity/auth/sendPhoneTicket"
VERIFY_EMAIL = "https://account.xiaomi.com/identity/auth/verifyEmail"
VERIFY_PHONE = "https://account.xiaomi.com/identity/auth/verifyPhone"
LONGPOLLING_URL = "https://account.xiaomi.com/longPolling/loginUrl"

SID_BBS = "18n_bbs_global"  # Mi Community (pedido de desbloqueio)
SID_UNLOCK = "unlockApi"  # serviço unlock.update.* (status por token)
USER_AGENT = "offici5l/migate"
REQUIRED = ("deviceId", "passToken", "userId")


class XiaomiError(Exception):
    pass


class LoginRequired(XiaomiError):
    """A sessão salva não vale mais: é preciso fazer login de novo."""


class CodeRateLimited(XiaomiError):
    def __init__(self, wait: int) -> None:
        super().__init__(f"A Xiaomi pediu para aguardar {wait}s antes de reenviar o código")
        self.wait = wait


class Client(requests.Session):
    """Session com timeout padrão e cabeçalhos do app original."""

    def __init__(self, proxy: str = "") -> None:
        super().__init__()
        self.headers.update({
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json;charset=UTF-8",
            "Accept-Language": "en-US,en;q=0.9",
        })
        if proxy:
            self.proxies.update({"http": proxy, "https": proxy})

    def request(self, *args, **kwargs):  # type: ignore[override]
        kwargs.setdefault("timeout", 20)
        return super().request(*args, **kwargs)


def block_cookies(session: requests.Session) -> None:
    """Impede o jar de sobrescrever o cabeçalho Cookie montado à mão."""
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))


def parse_json(resp: requests.Response) -> dict:
    resp.raise_for_status()
    text = resp.text
    if text.startswith("&&&START&&&"):
        text = text[11:]
    return json.loads(text)


class Passport:
    def __init__(self, proxy: str = "") -> None:
        self.proxy = proxy
        self.http = Client(proxy)
        self._auth_data: Optional[dict] = None
        self._context: Optional[str] = None

    def passport_cookies(self) -> Dict[str, str]:
        # get_dict() e não cookies.get(): o mesmo cookie pode vir de vários domínios.
        return self.http.cookies.get_dict()

    # ---------- login por senha + código ----------
    def begin_login(self, user: str, password: str, sid: str, safe_address: bool = False) -> List[str]:
        """Devolve os métodos de verificação exigidos (vazio = logado)."""
        self.http.cookies.clear()
        self._context = None
        params = {"sid": sid, "_json": True}
        if safe_address:  # o serviço de unlock exige; altera serviceParam e _sign
            params["checkSafeAddress"] = "true"
        initial = parse_json(self.http.get(SERVICE_LOGIN, params=params))
        self._auth_data = {
            "sid": sid,
            "_json": True,
            "checkSafeAddress": "true" if safe_address else "false",
            "serviceParam": initial["serviceParam"],
            "qs": initial["qs"],
            "callback": initial["callback"],
            "_sign": initial["_sign"],
            "user": user.strip(),
            "hash": hashlib.md5(password.encode()).hexdigest().upper(),
        }
        return self._finish(self.http.post(SERVICE_LOGIN_AUTH2, data=self._auth_data), sid)

    def _finish(self, resp: requests.Response, sid: str) -> List[str]:
        result = parse_json(resp)
        code = result.get("code", -1)
        if code == 70016:
            raise XiaomiError("Xiaomi ID, e-mail, telefone ou senha incorretos")
        notification = result.get("notificationUrl")
        if notification:
            ctx = parse_qs(urlparse(notification).query).get("context", [None])[0]
            if not ctx:
                raise XiaomiError("A Xiaomi não enviou o contexto de verificação")
            self._context = ctx
            options = parse_json(self.http.get(
                IDENTITY_LIST, params={"sid": sid, "supportedMask": "0", "context": ctx}
            )).get("options", [])
            methods = (["EM"] if 8 in options else []) + (["PH"] if 4 in options else [])
            if not methods:
                raise XiaomiError("Nenhum método de verificação suportado pela conta")
            return methods
        if code != 0:
            raise XiaomiError(result.get("desc") or f"Erro Xiaomi ({code})")
        missing = [k for k in REQUIRED if not self.passport_cookies().get(k)]
        if missing:
            raise XiaomiError("A Xiaomi não entregou: " + ", ".join(missing))
        return []

    def quota(self, method: str) -> Optional[int]:
        """Tentativas restantes. E-mail e SMS contam separado. None = servidor não disse."""
        data = parse_json(self.http.post(
            USER_QUOTA, data={"addressType": method, "contentType": "160040", "_json": "true"}
        ))
        try:
            return int(data.get("info"))
        except (TypeError, ValueError):
            return None

    def send_code(self, method: str) -> None:
        if not self._context:
            raise XiaomiError("A sessão de verificação expirou")
        left = self.quota(method)
        if left is None:
            raise XiaomiError("O servidor não informou as tentativas restantes. Tente mais tarde.")
        if left <= 0:
            raise XiaomiError("Limite de envio de códigos da Xiaomi esgotado")
        result = parse_json(self.http.post(SEND_PHONE if method == "PH" else SEND_EMAIL))
        code = result.get("code")
        if code == 20024:  # não é limite diário: é bloqueio de reenvio rápido
            raise CodeRateLimited(int((result.get("data") or {}).get("wt") or 60))
        if code != 0:
            raise XiaomiError(result.get("tips") or result.get("desc") or result.get("reason") or f"Código Xiaomi {code}")

    def verify_code(self, method: str, code: str, sid: str) -> List[str]:
        if not self._auth_data:
            raise XiaomiError("A sessão de login expirou")
        result = parse_json(self.http.post(
            VERIFY_PHONE if method == "PH" else VERIFY_EMAIL,
            data={"ticket": code.strip(), "trust": "true", "_json": "true"},
        ))
        if result.get("code") != 0:
            raise XiaomiError(result.get("desc") or "Código incorreto")
        first = self.http.get(result["location"], allow_redirects=False)
        follow = first.headers.get("Location")
        if not follow:
            raise XiaomiError("A Xiaomi não enviou o redirecionamento após o código")
        self.http.get(follow, allow_redirects=False)
        return self._finish(self.http.post(SERVICE_LOGIN_AUTH2, data=self._auth_data), sid)

    # ---------- login por QR (só para o serviço de pedido) ----------
    def qr_prepare(self, sid: str) -> dict:
        self.http.cookies.clear()
        initial = parse_json(self.http.get(SERVICE_LOGIN, params={"sid": sid, "_json": True}))
        return {
            "sid": sid,
            "_json": False,
            "serviceParam": initial["serviceParam"],
            "qs": initial["qs"],
            "callback": initial["callback"],
            "_sign": initial["_sign"],
        }

    def qr_request(self, params: dict) -> Tuple[str, str, int]:
        """(url do QR, url de long-poll, timeout em s)."""
        data = parse_json(self.http.get(LONGPOLLING_URL, params=params))
        return data["loginUrl"], data["lp"], int(data.get("timeout", 30))

    def qr_wait(self, lp: str, timeout: int) -> bool:
        """True = QR confirmado; False = expirou (peça outro)."""
        try:
            parse_json(self.http.get(lp, timeout=timeout + 5))
        except requests.exceptions.Timeout:
            return False
        missing = [k for k in REQUIRED if not self.passport_cookies().get(k)]
        if missing:
            raise XiaomiError("Login por QR incompleto, faltam: " + ", ".join(missing))
        return True


# ---------- troca de cookies do passport por sessão de serviço ----------
def service_login(cookies: Dict[str, str], sid: str, proxy: str = "") -> Tuple[dict, Optional[Client], str]:
    """serviceLogin com os cookies já salvos. Devolve (resposta, client, variante).

    Variantes na mesma ordem do app (a primeira que dá nonce+ssecurity vence).
    """
    required = {k: cookies.get(k) for k in REQUIRED}
    variants = [
        ("3+safe", required, True),
        ("all+safe", dict(cookies), True),
        ("3", required, False),
        ("all", dict(cookies), False),
    ]
    first: Optional[Tuple[dict, Client, str]] = None
    for name, jar, safe in variants:
        if not jar or not all(jar.values()):
            continue
        client = Client(proxy)
        for key, value in jar.items():
            client.cookies.set(key, value)  # sem domínio: vale para qualquer host Xiaomi
        params = {"sid": sid, "_json": True}
        if safe:
            params["checkSafeAddress"] = "true"
        answer = parse_json(client.get(SERVICE_LOGIN, params=params))
        log.debug("serviceLogin %s/%s: code=%s nonce=%s", sid, name, answer.get("code"), bool(answer.get("nonce")))
        if answer.get("nonce") and answer.get("ssecurity"):
            return answer, client, name
        if first is None:
            first = (answer, client, name)
    return first if first else ({}, None, "")


def client_sign(nonce: str, ssecurity: str) -> str:
    digest = hashlib.sha1(f"nonce={nonce}&{ssecurity}".encode()).digest()
    return quote(base64.b64encode(digest).decode())


def exchange_bbs(cookies: Dict[str, str], proxy: str = "") -> dict:
    """Cookies do passport -> new_bbs_serviceToken do Mi Community."""
    answer, client, variant = service_login(cookies, SID_BBS, proxy)
    location = answer.get("location")
    if client is None or not location:
        raise LoginRequired(
            f"A Xiaomi não aceitou a sessão salva (código {answer.get('code')}). Faça login novamente."
        )
    nonce, ssecurity = answer.get("nonce"), answer.get("ssecurity")
    if nonce and ssecurity:
        resp = client.get(f"{location}&clientSign={client_sign(nonce, ssecurity)}")
    else:  # caminho "login-back" direto, sem assinatura
        resp = client.get(location)
    log.debug("STS bbs: HTTP %s", resp.status_code)
    got = client.cookies.get_dict()
    token = got.get("new_bbs_serviceToken")
    if not token:
        raise XiaomiError(f"Não foi possível obter o serviceToken (STS respondeu HTTP {resp.status_code}).")
    return {
        "token": token,
        "device_id": cookies["deviceId"],
        "user_id": cookies["userId"],
        "passport_updates": {k: got[k] for k in REQUIRED if got.get(k)},
    }
