"""Linha de comando: login, check, run, daemon, token, status…"""
from __future__ import annotations

import argparse
import getpass
import logging
import logging.handlers
import sys
import time
from typing import List, Optional

from . import __version__
from .config import Config, load_config
from .notify import Notifier
from .passport import (
    REQUIRED, SID_BBS, SID_UNLOCK, CodeRateLimited, Passport, XiaomiError, exchange_bbs,
)
from .runner import Runner, SessionExpired
from .store import Store
from .unlock_status import build_unlock_session, session_valid

log = logging.getLogger("miunlock")


def setup_logging(cfg: Config) -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(getattr(logging, cfg.log_level.upper(), logging.INFO))
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    try:
        logs = cfg.home / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(logs / "miunlock.log", maxBytes=2_000_000, backupCount=3,
                                                  encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    logging.getLogger("urllib3").setLevel(logging.WARNING)


# ---------------------------------------------------------------- login
def _pick_method(pp: Passport, methods: List[str], preferred: Optional[str]) -> str:
    if preferred and preferred in methods:
        return preferred
    available = []
    for m in methods:
        try:
            left = pp.quota(m)
        except Exception:
            left = None
        print(f"  método {m}: tentativas restantes = {left if left is not None else '?'}")
        if left is None or left > 0:  # desconhecido não é "zero"
            available.append(m)
    if not available:
        raise XiaomiError("Os códigos acabaram (e-mail e SMS). Espere um dia ou use outra conta.")
    return "EM" if "EM" in available else available[0]


def _password_login(pp: Passport, sid: str, safe: bool, account: Optional[str], preferred: Optional[str]) -> None:
    user = account or input("Xiaomi ID / e-mail / telefone: ").strip()
    password = getpass.getpass("Senha: ")
    methods = pp.begin_login(user, password, sid, safe)
    while methods:
        method = _pick_method(pp, methods, preferred)
        while True:
            try:
                pp.send_code(method)
                break
            except CodeRateLimited as exc:
                print(f"⚠️  {exc}. Aguardando…")
                time.sleep(exc.wait + 1)
        print("Código enviado por " + ("SMS (pode vir por ligação)." if method == "PH" else "e-mail."))
        for attempt in range(3):
            code = input("Código recebido: ").strip()
            try:
                methods = pp.verify_code(method, code, sid)
                break
            except XiaomiError as exc:
                print(f"❌ {exc}")
                if attempt == 2:
                    raise
        preferred = None


def _qr_login(pp: Passport) -> None:
    import qrcode

    params = pp.qr_prepare(SID_BBS)
    while True:
        url, lp, timeout = pp.qr_request(params)
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
        print("Escaneie com o app Xiaomi/Mi Home logado na conta. URL do QR (se preferir gerar em outro lugar):")
        print(url)
        print(f"Aguardando confirmação (até {timeout}s)…")
        if pp.qr_wait(lp, timeout):
            return
        print("QR expirou, gerando outro…")


def cmd_login(args, cfg: Config, store: Store) -> int:
    service = args.service
    sid = SID_UNLOCK if service == "unlock" else SID_BBS
    pp = Passport(cfg.proxy)
    if args.qr:
        if service == "unlock":
            print("O serviço unlock não aceita login por QR; use senha + código.")
            return 2
        _qr_login(pp)
    else:
        _password_login(pp, sid, safe=(service == "unlock"), account=args.account, preferred=args.method)
    cookies = pp.passport_cookies()
    if service == "apply":
        fresh = exchange_bbs(cookies, cfg.proxy)
        store.write("apply_session.json", {
            "passport": cookies,
            "service": {"token": fresh["token"], "device_id": fresh["device_id"],
                        "user_id": fresh["user_id"], "obtained_at": time.time()},
        })
        print(f"✅ Sessão do Mi Community salva (uid {fresh['user_id']}).")
    else:
        store.write("unlock_session.json", build_unlock_session(cookies, cfg.proxy))
        print(f"✅ Sessão do serviço unlock salva (uid {cookies['userId']}).")
    return 0


def cmd_import_session(args, cfg: Config, store: Store) -> int:
    """EXPERIMENTAL: usa cookies deviceId/passToken/userId de um login feito em outro lugar."""
    cookies = {}
    for part in args.cookies.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            cookies[k] = v
    missing = [k for k in REQUIRED if not cookies.get(k)]
    if missing:
        print("Faltam cookies: " + ", ".join(missing))
        return 2
    fresh = exchange_bbs(cookies, cfg.proxy)
    store.write("apply_session.json", {
        "passport": cookies,
        "service": {"token": fresh["token"], "device_id": fresh["device_id"], "user_id": fresh["user_id"],
                    "obtained_at": time.time()},
    })
    print(f"✅ Sessão importada (uid {fresh['user_id']}).")
    return 0


# ---------------------------------------------------------------- operação
def _runner(args, cfg, store, **kw) -> Runner:
    return Runner(cfg, store, Notifier(cfg, store), **kw)


def cmd_check(args, cfg: Config, store: Store) -> int:
    runner = _runner(args, cfg, store)
    try:
        client = runner.apply_client(force=True)
    except SessionExpired as exc:
        print(f"🔑 {exc}")
        return 1
    rtts, delay = client.measure()
    print(f"RTT (ms): {rtts} -> antecedência recomendada: {delay} ms")
    status = runner.status(client)
    print(status.message)
    if status.wait_hours:
        print(f"Horas restantes: {status.wait_hours}")
    return 0 if not status.failed else 1


def cmd_run(args, cfg: Config, store: Store) -> int:
    runner = _runner(args, cfg, store, dry_run=args.dry_run, test_in_s=args.test_in)
    runner.install_signals()
    res = runner.run_once()
    print(f"[{res.kind}] {res.message}")
    return 0 if res.kind in ("granted", "applied") or (args.dry_run and res.kind == "rejected") else 1


def cmd_daemon(args, cfg: Config, store: Store) -> int:
    return _runner(args, cfg, store).daemon()


def cmd_bot(args, cfg: Config, store: Store) -> int:
    try:
        from .discord_bot import run_bot
    except ImportError:
        print("Falta o discord.py: pip install -r requirements.txt")
        return 2
    return run_bot(cfg, store)


def cmd_status(args, cfg: Config, store: Store) -> int:
    apply = store.read("apply_session.json")
    unlock = store.read("unlock_session.json")
    token = store.read("device_token.json")
    if apply:
        age = (time.time() - apply.get("service", {}).get("obtained_at", 0)) / 60
        print(f"pedido : sessão salva (uid {apply['service'].get('user_id')}), token com {age:.0f} min")
    else:
        print("pedido : sem sessão")
    print("unlock : " + (f"sessão salva (uid {unlock['user_id']}, zona {unlock.get('zone')})"
                         if session_valid(unlock) else "sem sessão"))
    print("token  : " + (f"{token['product']} ({len(token['token'])} caracteres)" if token else "não informado"))
    print("proxy  : " + ("configurado" if cfg.proxy else "não"))
    print("avisos : " + ("configurados" if Notifier(cfg, store).enabled else "nenhum canal configurado"))
    print(f"dados  : {cfg.home}")
    return 0


def parse_token_text(text: str) -> str:
    """Aceita a saída crua do fastboot: junta as linhas 'token: …' ou usa a string inteira."""
    parts = []
    for line in text.splitlines():
        idx = line.lower().find("token:")
        if idx >= 0:
            piece = line[idx + 6:].strip()
            if piece:
                parts.append(piece)
    if parts:
        return "".join(parts)
    clean = "".join(text.split())
    ok = 16 <= len(clean) <= 512 and all(c.isalnum() or c in "+/=-_" for c in clean)
    return clean if ok else ""


def cmd_token(args, cfg: Config, store: Store) -> int:
    if args.action == "show":
        token = store.read("device_token.json")
        print(f"{token['product']}: {len(token['token'])} caracteres (uid {token.get('uid') or '?'})"
              if token else "Nenhum token salvo.")
        return 0
    raw = args.value if args.value else sys.stdin.read()
    token = parse_token_text(raw)
    if not token:
        print("Não reconheci um token no texto informado.")
        return 2
    unlock = store.read("unlock_session.json") or {}
    store.write("device_token.json", {"product": args.product, "token": token,
                                      "uid": args.uid or unlock.get("user_id", "")})
    print(f"✅ Token de {args.product} salvo ({len(token)} caracteres).")
    return 0


def cmd_notify_test(args, cfg: Config, store: Store) -> int:
    n = Notifier(cfg, store)
    if not n.enabled:
        print("Nenhum canal configurado (veja o README).")
        return 1
    n.send("✅ MiUnlockServer: teste de notificação.")
    print("Enviado (confira o canal).")
    return 0


def cmd_logout(args, cfg: Config, store: Store) -> int:
    for name in ("apply_session.json", "unlock_session.json") if args.all else ("apply_session.json",):
        store.delete(name)
    print("Sessão removida.")
    return 0


# ---------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="miunlock_server",
                                description="Pedido de desbloqueio de bootloader Xiaomi, para rodar em VPS 24/7.")
    p.add_argument("--config", help="caminho do config.json")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="entra na conta Xiaomi (interativo)")
    s.add_argument("--service", choices=["apply", "unlock"], default="apply")
    s.add_argument("--qr", action="store_true", help="login por QR (só serviço apply)")
    s.add_argument("--account")
    s.add_argument("--method", choices=["EM", "PH"], help="força e-mail (EM) ou SMS (PH)")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("import-session", help="(experimental) importa cookies deviceId;passToken;userId")
    s.add_argument("cookies")
    s.set_defaults(func=cmd_import_session)

    s = sub.add_parser("check", help="mede o RTT e mostra o status da conta")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("run", help="um ciclo em primeiro plano")
    s.add_argument("--dry-run", action="store_true", help="faz tudo, mas não envia o pedido")
    s.add_argument("--test-in", type=float, metavar="SEG", help="teste: dispara em SEG segundos (use com --dry-run)")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("daemon", help="loop 24/7 até a permissão sair")
    s.set_defaults(func=cmd_daemon)

    s = sub.add_parser("bot", help="bot do Discord (setup, status e logs) + envio automático 24/7")
    s.set_defaults(func=cmd_bot)

    s = sub.add_parser("status", help="o que está configurado")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("token", help="token do aparelho (lido via fastboot em um PC)")
    s.add_argument("action", choices=["set", "show"])
    s.add_argument("--product", help="codename (fastboot getvar product)")
    s.add_argument("--uid")
    s.add_argument("--value", help="token ou saída crua do fastboot (sem isso, lê da entrada padrão)")
    s.set_defaults(func=cmd_token)

    s = sub.add_parser("notify-test")
    s.set_defaults(func=cmd_notify_test)

    s = sub.add_parser("logout")
    s.add_argument("--all", action="store_true")
    s.set_defaults(func=cmd_logout)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "token" and args.action == "set" and not args.product:
        print("Informe --product (codename do aparelho).")
        return 2
    cfg = load_config(args.config)
    setup_logging(cfg)
    store = Store(cfg.home)
    try:
        return args.func(args, cfg, store) or 0
    except XiaomiError as exc:
        print(f"❌ {exc}")
        return 1
    except KeyboardInterrupt:
        return 130
