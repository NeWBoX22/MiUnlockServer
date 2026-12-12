"""Status do pedido via servidor unlock.update.* usando o token do aparelho.

É a única fonte que informa as horas restantes de espera (data.waitHour).
Portado de UnlockApi.kt, DataCenter.kt, StatusCheck.kt e das partes de
mi_auth.py usadas no modo desbloqueio. O fastboot (ler o token do telefone) NÃO
existe aqui: o token é lido uma vez em um PC (ou no app Android) e informado
com o comando `token set`.
"""
from __future__ import annotations

import json
import logging
import random
import string
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

from .passport import (
    REQUIRED, SID_UNLOCK, Client, XiaomiError, block_cookies, client_sign, parse_json, service_login,
)
from .unlock_crypto import decrypt_response, md5_hex, sign

log = logging.getLogger("miunlock.unlock")

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
PC_SUITE_UA = "XiaomiPCSuite"
REGION_URL = "https://account.xiaomi.com/pass/user/login/region"
REGION_CONFIG = "https://account.xiaomi.com/pass2/config"
IDC_URL = "https://api.account.xiaomi.com/pass/configuration"

ZONE_CHINA, ZONE_SINGAPORE, ZONE_INDIA, ZONE_RUSSIA, ZONE_EUROPE = (
    "China", "Singapore", "India", "Russia", "Europe")
DOMAINS = {
    ZONE_SINGAPORE: "https://unlock.update.intl.miui.com",
    ZONE_CHINA: "https://unlock.update.miui.com",
    ZONE_INDIA: "https://in-unlock.update.intl.miui.com",
    ZONE_RUSSIA: "https://ru-unlock.update.intl.miui.com",
    ZONE_EUROPE: "https://eu-unlock.update.intl.miui.com",
}
EUROPE = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "EL", "HU", "IS", "IE", "IT",
          "LV", "LI", "LT", "LU", "MT", "NL", "NO", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "UK", "GB"}
# Respostas que significam "zona errada / não vinculado": vale tentar outro data center.
ZONE_CODES = {20031, 20045, 30002}


def zone_for_region(region: Optional[str]) -> str:
    r = (region or "").strip().upper()
    if r == "CN":
        return ZONE_CHINA
    if r == "IN":
        return ZONE_INDIA
    if r == "RU":
        return ZONE_RUSSIA
    return ZONE_EUROPE if r in EUROPE else ZONE_SINGAPORE


def domain_for_zone(zone: str) -> str:
    return DOMAINS.get(zone, DOMAINS[ZONE_SINGAPORE])


@dataclass
class ApiResult:
    code: int
    json: dict

    @property
    def ok(self) -> bool:
        return self.code == 0

    @property
    def desc(self) -> str:
        return self.json.get("descEN") or self.json.get("description") or f"code {self.code}"


@dataclass
class Outcome:
    ok: bool
    message: str = ""
    code: Optional[int] = None  # None = o servidor nem respondeu (rede/DNS/sessão)
    wait_hours: Optional[int] = None


class UnlockHttpError(XiaomiError):
    pass


class UnlockHttp:
    def __init__(self, proxy: str = "") -> None:
        self.http = Client(proxy)
        block_cookies(self.http)

    def post(self, domain: str, path: str, params: Dict[str, str], ssecurity: str,
             cookies: Dict[str, str]) -> ApiResult:
        signed, _ = sign(path, params, ssecurity)
        url = f"{domain}{path}?{urlencode(signed)}"
        headers = {"User-Agent": PC_SUITE_UA, "Content-Type": "application/octet-stream"}
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        resp = self.http.post(url, data=b"", headers=headers, timeout=(15, 30))
        if resp.status_code >= 400:
            gate = resp.headers.get("WWW-Authenticate")
            log.warning("POST %s: HTTP %s%s", path, resp.status_code, f" (exige «{gate}»)" if gate else "")
            raise UnlockHttpError(f"HTTP {resp.status_code} em {path}")
        data = decrypt_response(resp.text, ssecurity)
        return ApiResult(int(data.get("code", -1)), data)

    def nonce(self, domain: str, ssecurity: str, cookies: Dict[str, str]) -> ApiResult:
        rnd = "".join(random.choice(string.ascii_lowercase) for _ in range(16))
        return self.post(domain, "/api/v2/nonce", {"r": rnd}, ssecurity, cookies)

    def aha_unlock(self, domain: str, product: str, device_token: str, nonce: str, ssecurity: str,
                   device_id: str, user_id: str, cookies: Dict[str, str]) -> ApiResult:
        data = {
            "clientId": "2",
            "clientVersion": "7.6.727.43",
            "deviceInfo": {"boardVersion": "", "deviceName": "", "product": product, "socId": ""},
            "deviceToken": device_token,
            "language": "en",
            "operate": "unlock",
            "pcId": md5_hex(device_id),
            "region": "",
            "uid": user_id,
        }
        return self.post(domain, "/api/v3/ahaUnlock",
                         {"appId": "1", "nonce": nonce, "data": json.dumps(data, separators=(",", ":"))},
                         ssecurity, cookies)


# ---------- data center do uid ----------
_ranges_cache: Optional[List[Tuple[str, List[Tuple[int, int]]]]] = None


def fetch_ranges(proxy: str = "") -> List[Tuple[str, List[Tuple[int, int]]]]:
    global _ranges_cache
    if _ranges_cache is not None:
        return _ranges_cache
    client = Client(proxy)
    text = client.get(IDC_URL, params={"keys": "idc"}, headers={"User-Agent": PC_SUITE_UA}).text
    idc = json.loads(text.replace("&&&START&&&", "", 1)).get("data", {}).get("idc") or {}
    out: List[Tuple[str, List[Tuple[int, int]]]] = []
    for zone, info in idc.items():
        ranges: List[Tuple[int, int]] = []
        if "userId.min" in info:
            ranges.append((int(info["userId.min"]), int(info["userId.max"])))
        for item in info.get("extend.idRange") or []:
            if "userId.min" in item:
                ranges.append((int(item["userId.min"]), int(item["userId.max"])))
        if ranges:
            out.append((zone, ranges))
    _ranges_cache = out
    return out


def zone_for_uid(uid: str, proxy: str = "") -> Optional[str]:
    """Data center do uid. Atenção: região da conta ≠ data center (conta LV pode ser Singapore)."""
    try:
        number = int(str(uid).strip())
        for zone, ranges in fetch_ranges(proxy):
            if any(lo <= number <= hi for lo, hi in ranges):
                return zone
    except Exception as exc:
        log.warning("data center por uid indisponível: %s", exc)
    return None


def account_zone(cookies: Dict[str, str], proxy: str = "") -> str:
    """Zona declarada pela própria conta (região -> zona do config da Xiaomi)."""
    client = Client(proxy)
    for k, v in cookies.items():
        client.cookies.set(k, v)
    region = (parse_json(client.get(REGION_URL)).get("data") or {}).get("region") or ""
    try:
        config = parse_json(client.get(REGION_CONFIG, params={"key": "regionConfig"})).get("regionConfig") or {}
        for name, info in config.items():
            if region and region in (info.get("region.codes") or []):
                return name
    except Exception:
        pass
    return zone_for_region(region)


# ---------- sessão do serviço unlockApi ----------
def sts_obtain(location: str, nonce: str, ssecurity: str, cookies: Dict[str, str],
               proxy: str = "") -> Tuple[Dict[str, str], List[str]]:
    """Pega os cookies do serviço no STS. Devolve (cookies, resumo das tentativas)."""
    sign_q = client_sign(nonce, ssecurity)
    parsed = urlparse(location)
    hosts = [parsed.netloc]
    if parsed.netloc.endswith(".intl.miui.com"):
        hosts.append(parsed.netloc[: -len(".intl.miui.com")] + ".miui.com")
    elif parsed.netloc.endswith(".miui.com"):
        hosts.append(parsed.netloc[: -len(".miui.com")] + ".intl.miui.com")
    path = parsed.path + ("?" + parsed.query if parsed.query else "")
    sets = [("3", {k: cookies.get(k) for k in REQUIRED}), ("all", dict(cookies))]
    attempts: List[str] = []
    for host in hosts:
        base = f"{parsed.scheme}://{host}{path}"
        for name, jar in sets:
            if not all(jar.values()):
                continue
            for mode, url in (("sign", f"{base}&clientSign={sign_q}"), ("plain", base)):
                probe = Client(proxy)
                for k, v in jar.items():
                    probe.cookies.set(k, v)
                try:
                    resp = probe.get(url, headers={"User-Agent": BROWSER_UA,
                                                   "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"})
                except Exception as exc:
                    attempts.append(f"{host}/{name}/{mode}: falha de rede ({type(exc).__name__})")
                    continue
                got = probe.cookies.get_dict()
                fresh = {k: v for k, v in got.items() if jar.get(k) != v}
                attempts.append(f"{host}/{name}/{mode}: HTTP {resp.status_code}")
                if any(k.lower().endswith("servicetoken") for k in fresh):
                    return got, attempts
    return {}, attempts


def _token_of(cookies: Dict[str, str]) -> str:
    return next((v for k, v in sorted(cookies.items()) if k.lower().endswith("servicetoken")), "")


def build_unlock_session(passport_cookies: Dict[str, str], proxy: str = "") -> dict:
    """Login (já feito por senha+código com checkSafeAddress) -> sessão do unlockApi."""
    answer, client, _ = service_login(passport_cookies, SID_UNLOCK, proxy)
    nonce, ssecurity, location = answer.get("nonce"), answer.get("ssecurity"), answer.get("location")
    if not (nonce and ssecurity and location):
        raise XiaomiError(f"O serviço {SID_UNLOCK} não entregou os dados de login (código {answer.get('code')})")
    svc, attempts = sts_obtain(location, nonce, ssecurity, passport_cookies, proxy)
    if not svc:
        raise XiaomiError("O STS não entregou cookies: " + "; ".join(attempts))
    parsed = urlparse(location)
    cookies = {**{k: passport_cookies[k] for k in REQUIRED}, **svc}
    try:
        zone = account_zone(cookies, proxy)
    except Exception as exc:
        log.warning("zona da conta indisponível (%s); usando Singapore", exc)
        zone = ZONE_SINGAPORE
    return {
        "sid": SID_UNLOCK,
        "user_id": passport_cookies["userId"],
        "device_id": passport_cookies["deviceId"],
        "ssecurity": ssecurity,
        "service_token": _token_of(svc),
        "cookies": cookies,
        "zone": zone,
        "sts_domain": f"{parsed.scheme}://{parsed.netloc}",
    }


def session_valid(sess: Optional[dict]) -> bool:
    return bool(sess and sess.get("ssecurity") and sess.get("user_id") and sess.get("cookies")
                and sess.get("sid"))


def refresh_unlock_session(sess: dict, proxy: str = "") -> dict:
    """O token do unlock vale ~1 h; renova pelos cookies salvos (sem senha). Falhou? devolve a original."""
    try:
        cookies = sess["cookies"]
        answer, client, _ = service_login(cookies, sess["sid"], proxy)
        nonce, ssecurity, location = answer.get("nonce"), answer.get("ssecurity"), answer.get("location")
        if client is None or not (nonce and ssecurity and location):
            raise XiaomiError(f"código {answer.get('code')}")
        svc, attempts = sts_obtain(location, nonce, ssecurity, cookies, proxy)
        if not svc:
            raise XiaomiError("; ".join(attempts))
        parsed = urlparse(location)
        new = dict(sess)
        new.update({
            "cookies": {**{k: cookies[k] for k in REQUIRED}, **svc},
            "ssecurity": ssecurity,
            "service_token": _token_of(svc) or sess.get("service_token", ""),
            "sts_domain": f"{parsed.scheme}://{parsed.netloc}",
        })
        return new
    except Exception as exc:
        log.warning("sessão do unlock não renovada: %s", exc)
        return sess


def domains_for(sess: dict, proxy: str = "") -> List[str]:
    out: List[str] = []
    zone = zone_for_uid(sess["user_id"], proxy)
    if zone:
        out.append(domain_for_zone(zone))
    if sess.get("sts_domain") and sess["sts_domain"] not in out:
        out.append(sess["sts_domain"])
    zoned = domain_for_zone(sess.get("zone", ZONE_SINGAPORE))
    if zoned not in out:
        out.append(zoned)
    return out


def status_by_token(sess: dict, saved: dict, proxy: str = "") -> Outcome:
    """Pergunta ao servidor se há permissão (ok) ou quantas horas faltam (wait_hours)."""
    if not session_valid(sess):
        return Outcome(False, "sem sessão Mi Account — faça login do tipo unlock")
    api = UnlockHttp(proxy)
    domains = domains_for(sess, proxy)
    log.info("status por token: %s, uid %s, domínios %s", saved["product"], sess["user_id"], " → ".join(domains))
    last: Optional[ApiResult] = None
    for domain in domains:
        try:
            nonce = api.nonce(domain, sess["ssecurity"], sess["cookies"])
        except Exception as exc:
            log.warning("nonce em %s: %s", domain, exc)
            continue
        if not nonce.ok:
            log.warning("nonce em %s: código %s %s", domain, nonce.code, nonce.desc)
            continue
        try:
            result = api.aha_unlock(domain, saved["product"], saved["token"], nonce.json.get("nonce", ""),
                                    sess["ssecurity"], sess["device_id"], sess["user_id"], sess["cookies"])
        except Exception as exc:
            log.warning("ahaUnlock em %s: %s", domain, exc)
            continue
        log.info("status por token em %s: código %s %s", domain, result.code, result.desc)
        if result.ok:
            return Outcome(True, "Permissão concedida — já é possível desbloquear", 0)
        last = result
        if result.code not in ZONE_CODES:
            break
    if last is None:
        return Outcome(False, "o servidor não respondeu em nenhuma zona", None)
    hours = (last.json.get("data") or {}).get("waitHour") or 0
    return Outcome(False, last.desc, last.code, int(hours) if hours and int(hours) > 0 else None)
