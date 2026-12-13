"""Bot do Discord: setup passo a passo, painel de status e canal de logs (tudo em embeds).

Estrutura criada no servidor (só o dono e o bot enxergam):
    📂 MiUnlock Server
        📊-status  -> um painel fixo, editado sempre que algo muda
        📜-logs    -> um embed por evento (pedido não aceito, limite esgotado, sessão renovada…)

O daemon (Runner) roda numa thread do mesmo processo e fala com o bot pelo `Reporter`.
Senha e código digitados nos formulários (modals) NUNCA são salvos nem registrados em log.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import discord
from discord import app_commands

from .clock import BEIJING, SEC, format_bj
from .cli import parse_token_text
from .config import Config
from .events import ERROR, INFO, OK, WARN, Event, Reporter
from .notify import Notifier
from .passport import (
    SID_BBS, SID_UNLOCK, CodeRateLimited, Passport, XiaomiError, exchange_bbs,
)
from .runner import Runner
from .store import Store
from .unlock_status import build_unlock_session, session_valid
from . import tz

log = logging.getLogger("miunlock.discord")

CATEGORY_NAME = "MiUnlock Server"
STATUS_NAME = "📊-status"
LOGS_NAME = "📜-logs"
STATE_FILE = "discord_state.json"

COLORS = {INFO: 0x3498DB, OK: 0x2ECC71, WARN: 0xF39C12, ERROR: 0xE74C3C}
EMOJI = {INFO: "ℹ️", OK: "✅", WARN: "⚠️", ERROR: "❌"}


def cut(text: str, n: int = 1000) -> str:
    text = str(text)
    return text if len(text) <= n else text[: n - 1] + "…"


# ===================================================================== embeds (funções puras)
def times_block(ns: int, cfg: Config, millis: bool = False) -> str:
    """O mesmo instante em Pequim, no seu fuso e no da VPS."""
    user = tz.load_tz(cfg.user_timezone)
    return (f"🇨🇳 Pequim: {tz.fmt(ns, BEIJING, millis)}\n"
            f"🏠 Você ({cfg.user_timezone or 'fuso da máquina'}): {tz.fmt(ns, user, millis)}\n"
            f"🖥️ Servidor: {tz.fmt(ns, tz.server_tz(), millis)}")


def log_embed(ev: Event, cfg: Config) -> discord.Embed:
    emb = discord.Embed(title=f"{EMOJI.get(ev.level, '')} {ev.title}", description=cut(ev.text, 3500),
                        colour=COLORS.get(ev.level, COLORS[INFO]))
    emb.add_field(name="Horário", value=times_block(ev.at_ns, cfg), inline=False)
    return emb


def status_embed(state: Dict[str, Any], cfg: Config, now_ns: Optional[int] = None) -> discord.Embed:
    now_ns = now_ns or time.time_ns()
    running = bool(state.get("daemon_running"))
    saved = bool(state.get("session_saved"))
    auth = state.get("auth") or ("autenticado" if saved else "sem sessão")
    ok_auth = auth == "autenticado"

    if state.get("granted"):
        colour, head = COLORS[OK], "🎉 Permissão concedida"
    elif ok_auth and running:
        colour, head = COLORS[OK], "🟢 Rodando"
    elif ok_auth:
        colour, head = COLORS[WARN], "🟡 Autenticado, mas o daemon está parado"
    else:
        colour, head = COLORS[ERROR], "🔴 Precisa de login (/setup)"
    emb = discord.Embed(title="MiUnlock Server — status", description=head, colour=colour,
                        timestamp=datetime.fromtimestamp(now_ns / SEC).astimezone())

    sess = "salva ✅" if saved else "nenhuma ❌"
    if state.get("token_renewed_ns"):
        sess += f"\nToken renovado {tz.discord_ts(state['token_renewed_ns'], 'R')}"
    emb.add_field(name="🔐 Autenticação", value=f"{'✅' if ok_auth else '❌'} {auth}\nSessão: {sess}", inline=True)

    dev = []
    dev.append("sessão unlock: " + ("✅" if state.get("unlock_session") else "—"))
    dev.append("token do aparelho: " + (f"✅ {state.get('device_product', '')}" if state.get("device_token") else "—"))
    emb.add_field(name="📱 Aparelho (opcional)", value="\n".join(dev), inline=True)

    acct = cut(state.get("account_message") or "ainda não consultado", 300)
    if state.get("wait_hours"):
        acct += f"\nEspera restante: {state['wait_hours']} h"
    if state.get("checked_ns"):
        acct += f"\nConsultado {tz.discord_ts(state['checked_ns'], 'R')}"
    emb.add_field(name="📋 Conta Xiaomi", value=acct, inline=False)

    nxt = state.get("next_send_ns")
    if nxt and nxt > now_ns - 3600 * SEC:
        emb.add_field(name="⏰ Próximo envio (meia-noite de Pequim)",
                      value=f"{tz.discord_ts(nxt, 'R')}\n{times_block(nxt, cfg)}", inline=False)
    chk = state.get("next_check_ns")
    phase = state.get("phase") or "—"
    if chk and chk > now_ns:
        phase += f"\nPróxima checagem {tz.discord_ts(chk, 'R')}"
    if state.get("blocked_deadline"):
        phase += f"\nBloqueada até {state['blocked_deadline']} (GMT+8)"
    emb.add_field(name="⚙️ Fase", value=phase, inline=False)

    tech = []
    if state.get("lead_ms") is not None:
        tech.append(f"Antecedência: {state['lead_ms']} ms")
    if state.get("rtts_ms"):
        tech.append(f"RTT (ms): {state['rtts_ms']}")
    if "ntp_synced" in state:
        tech.append("NTP: " + ("sincronizado ✅" if state["ntp_synced"] else "relógio do sistema ⚠️"))
    if tech:
        emb.add_field(name="📡 Precisão", value="\n".join(tech), inline=True)

    today = format_bj(now_ns)[:10]
    by_day = state.get("attempts_by_day", {})
    att = f"Hoje (dia de Pequim): {by_day.get(today, 0)}\nTotal: {state.get('attempts_total', 0)}"
    last = state.get("last_attempt")
    if last:
        tag = "🧪 teste" if last.get("dry_run") else ("✅" if last.get("ok") else "❌")
        att += (f"\nÚltima: {tag} {cut(last.get('message', ''), 120)}\n"
                f"Enviada {tz.fmt(last['sent_ns'], BEIJING, True)}\n"
                f"Resposta {tz.fmt(last['received_ns'], BEIJING, True)}")
    emb.add_field(name="🎯 Tentativas", value=att, inline=False)

    z = tz.describe_zones(cfg.user_timezone, now_ns)
    d = z["bj_ahead_of_user_h"]
    rel = "no mesmo horário que" if d == 0 else f"{abs(d):g} h {'à frente de' if d > 0 else 'atrás de'}"
    emb.add_field(
        name="🕒 Fusos agora",
        value=(f"🇨🇳 {z['beijing']}\n🏠 {z['user']} — {z['user_name']}\n🖥️ {z['server']} — servidor ({z['server_name']})\n"
               f"Pequim está {rel} você. O envio não depende do fuso da VPS."),
        inline=False)
    return emb


def wizard_embed(state: Dict[str, Any], note: str = "") -> discord.Embed:
    def mark(ok: bool) -> str:
        return "✅" if ok else "⬜"
    desc = (
        f"{mark(bool(state.get('session_saved')))} **1. Entrar na conta Xiaomi** (Mi Community) — senha e, se pedir, código do e-mail/SMS\n"
        f"{mark(bool(state.get('unlock_session')))} **2. (Opcional) Login do serviço unlock** — para ver as horas de espera\n"
        f"{mark(bool(state.get('device_token')))} **3. (Opcional) Token do aparelho** — saída do `fastboot getvar token`\n"
        f"{mark(bool(state.get('daemon_running')))} **4. Concluir e iniciar** o envio automático\n"
    )
    if note:
        desc += f"\n{note}"
    emb = discord.Embed(title="Configuração — MiUnlock Server", description=desc, colour=COLORS[INFO])
    emb.set_footer(text="A senha passa pelos servidores do Discord ao ser digitada. Use só a SUA conta. "
                        "Alternativa: login pelo terminal da VPS.")
    return emb


def msg_embed(level: str, title: str, text: str = "") -> discord.Embed:
    return discord.Embed(title=f"{EMOJI.get(level, '')} {title}", description=cut(text, 3500), colour=COLORS[level])


# ===================================================================== daemon em thread
class RunnerHandle:
    def __init__(self, cfg: Config, store: Store, reporter: Reporter) -> None:
        self.cfg, self.store, self.reporter = cfg, store, reporter
        self.runner: Optional[Runner] = None
        self.thread: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self) -> bool:
        if self.running:
            return False
        self.runner = Runner(self.cfg, self.store, Notifier(self.cfg, self.store), reporter=self.reporter)
        self.thread = threading.Thread(target=lambda: self.runner.daemon(handle_signals=False),
                                       name="miunlock-daemon", daemon=True)
        self.thread.start()
        return True

    def stop(self) -> None:
        if self.runner:
            self.runner.stop.set()
        if self.thread:
            self.thread.join(timeout=10)
        self.reporter.update(daemon_running=False, phase="parado")


# ===================================================================== login passo a passo
class LoginSession:
    """Um login em andamento (um só dono). Guarda o Passport entre as etapas, nunca a senha."""

    def __init__(self, service: str, cfg: Config) -> None:
        self.service = service  # "apply" | "unlock"
        self.sid = SID_UNLOCK if service == "unlock" else SID_BBS
        self.safe = service == "unlock"
        self.pp = Passport(cfg.proxy)
        self.methods: List[str] = []
        self.method = ""


class OwnerView(discord.ui.View):
    def __init__(self, app: "BotApp", timeout: float = 900) -> None:
        super().__init__(timeout=timeout)
        self.app = app

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await self.app.is_owner(interaction.user.id)


class LoginModal(discord.ui.Modal):
    def __init__(self, app: "BotApp", service: str) -> None:
        super().__init__(title="Login Xiaomi" + (" (unlock)" if service == "unlock" else ""))
        self.app, self.service = app, service
        self.account = discord.ui.TextInput(label="Xiaomi ID / e-mail / telefone", max_length=128)
        self.password = discord.ui.TextInput(label="Senha", max_length=128)
        self.add_item(self.account)
        self.add_item(self.password)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        sess = LoginSession(self.service, self.app.cfg)
        self.app.login = sess
        user, password = self.account.value, self.password.value
        try:
            methods = await asyncio.to_thread(sess.pp.begin_login, user, password, sess.sid, sess.safe)
        except Exception as exc:
            self.app.login = None
            await interaction.followup.send(embed=msg_embed(ERROR, "Login recusado", str(exc)), ephemeral=True)
            return
        finally:
            del password
        await self.app.after_login_step(interaction, sess, methods)


class CodeModal(discord.ui.Modal):
    def __init__(self, app: "BotApp", sess: LoginSession) -> None:
        super().__init__(title="Código de verificação")
        self.app, self.sess = app, sess
        self.code = discord.ui.TextInput(label="Código recebido (e-mail/SMS)", max_length=12)
        self.add_item(self.code)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            methods = await asyncio.to_thread(self.sess.pp.verify_code, self.sess.method, self.code.value, self.sess.sid)
        except Exception as exc:
            await interaction.followup.send(
                embed=msg_embed(ERROR, "Código recusado", f"{exc}\nClique em **Inserir código** e tente de novo."),
                view=CodeView(self.app, self.sess), ephemeral=True)
            return
        await self.app.after_login_step(interaction, self.sess, methods)


class TokenModal(discord.ui.Modal):
    def __init__(self, app: "BotApp") -> None:
        super().__init__(title="Token do aparelho")
        self.app = app
        self.product = discord.ui.TextInput(label="Codename (fastboot getvar product)", max_length=64)
        self.token = discord.ui.TextInput(label="Saída de fastboot getvar token", style=discord.TextStyle.paragraph,
                                          max_length=4000)
        self.add_item(self.product)
        self.add_item(self.token)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        token = parse_token_text(self.token.value)
        if not token:
            await interaction.response.send_message(
                embed=msg_embed(ERROR, "Token não reconhecido", "Cole a saída crua do `fastboot getvar token`."),
                ephemeral=True)
            return
        unlock = self.app.store.read("unlock_session.json") or {}
        self.app.store.write("device_token.json", {"product": self.product.value.strip(), "token": token,
                                                   "uid": unlock.get("user_id", "")})
        self.app.reporter.update(device_token=True, device_product=self.product.value.strip())
        self.app.reporter.event(OK, "Token do aparelho salvo", f"Aparelho: {self.product.value.strip()}")
        await interaction.response.send_message(
            embed=wizard_embed(self.app.reporter.snapshot(), "✅ Token salvo."), view=WizardView(self.app),
            ephemeral=True)


class MethodView(OwnerView):
    """Escolha de onde receber o código (e-mail e/ou SMS)."""

    def __init__(self, app: "BotApp", sess: LoginSession) -> None:
        super().__init__(app)
        self.sess = sess
        for m in sess.methods:
            btn = discord.ui.Button(label="Receber por e-mail" if m == "EM" else "Receber por SMS",
                                    style=discord.ButtonStyle.primary, emoji="📧" if m == "EM" else "💬")
            btn.callback = self._make(m)
            self.add_item(btn)

    def _make(self, method: str):
        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            self.sess.method = method
            try:
                await asyncio.to_thread(self.sess.pp.send_code, method)
            except CodeRateLimited as exc:
                await interaction.followup.send(
                    embed=msg_embed(WARN, "Aguarde para reenviar", f"A Xiaomi pediu {exc.wait}s de espera. Clique de novo depois."),
                    view=MethodView(self.app, self.sess), ephemeral=True)
                return
            except Exception as exc:
                await interaction.followup.send(embed=msg_embed(ERROR, "Não foi possível enviar o código", str(exc)),
                                                view=MethodView(self.app, self.sess), ephemeral=True)
                return
            where = "SMS (pode vir por ligação)" if method == "PH" else "o e-mail da conta"
            await interaction.followup.send(
                embed=msg_embed(INFO, "Código enviado", f"A Xiaomi enviou o código por {where}. Clique em **Inserir código**."),
                view=CodeView(self.app, self.sess), ephemeral=True)
        return callback


class CodeView(OwnerView):
    def __init__(self, app: "BotApp", sess: LoginSession) -> None:
        super().__init__(app)
        self.sess = sess

    @discord.ui.button(label="Inserir código", style=discord.ButtonStyle.success, emoji="🔢")
    async def enter(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await interaction.response.send_modal(CodeModal(self.app, self.sess))


class WizardView(OwnerView):
    def __init__(self, app: "BotApp") -> None:
        super().__init__(app)

    @discord.ui.button(label="1. Entrar na conta", style=discord.ButtonStyle.primary, row=0)
    async def login_apply(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await interaction.response.send_modal(LoginModal(self.app, "apply"))

    @discord.ui.button(label="2. Login unlock (opcional)", style=discord.ButtonStyle.secondary, row=1)
    async def login_unlock(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await interaction.response.send_modal(LoginModal(self.app, "unlock"))

    @discord.ui.button(label="3. Token do aparelho (opcional)", style=discord.ButtonStyle.secondary, row=1)
    async def token(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await interaction.response.send_modal(TokenModal(self.app))

    @discord.ui.button(label="4. Concluir e iniciar", style=discord.ButtonStyle.success, row=2)
    async def finish(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        if not self.app.reporter.snapshot().get("session_saved"):
            await interaction.response.send_message(
                embed=msg_embed(WARN, "Falta o login", "Faça o passo 1 antes de iniciar."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        started = await asyncio.to_thread(self.app.runner_handle.start)
        self.app.reporter.event(OK, "Daemon iniciado" if started else "Daemon já estava rodando",
                                "O envio automático roda todo dia até a permissão sair.")
        await self.app.refresh_status()
        await interaction.followup.send(
            embed=msg_embed(OK, "Tudo certo", f"Acompanhe em {self.app.status_mention()} e {self.app.logs_mention()}."),
            ephemeral=True)


# ===================================================================== o bot
class BotApp:
    def __init__(self, cfg: Config, store: Store) -> None:
        self.cfg, self.store = cfg, store
        self.reporter = Reporter(store)
        self.runner_handle = RunnerHandle(cfg, store, self.reporter)
        self.login: Optional[LoginSession] = None
        self.guild: Optional[discord.Guild] = None
        self.owner_id = cfg.discord_owner_id
        self.client = discord.Client(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self.client)
        self.ds: Dict[str, int] = store.read(STATE_FILE, {}) or {}
        self._ready_once = False
        self._pump_task: Optional[asyncio.Task] = None
        self._register()

    # ---------------------------------------------------------- dono
    async def is_owner(self, user_id: int) -> bool:
        if not self.owner_id:
            info = await self.client.application_info()
            self.owner_id = (info.team.owner_id if info.team else info.owner.id)
        return user_id == self.owner_id

    # ---------------------------------------------------------- canais
    def _chan(self, key: str) -> Optional[discord.TextChannel]:
        cid = self.ds.get(key)
        ch = self.client.get_channel(cid) if cid else None
        return ch if isinstance(ch, discord.TextChannel) else None

    def status_mention(self) -> str:
        ch = self._chan("status_id")
        return ch.mention if ch else "#status"

    def logs_mention(self) -> str:
        ch = self._chan("logs_id")
        return ch.mention if ch else "#logs"

    async def ensure_channels(self) -> None:
        guild = self.guild
        assert guild is not None
        await self.is_owner(0)  # resolve e guarda o owner_id
        owner = guild.get_member(self.owner_id) or await guild.fetch_member(self.owner_id)
        base = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                                  read_message_history=True, manage_channels=True),
            owner: discord.PermissionOverwrite(view_channel=True, read_message_history=True,
                                               send_messages=False, use_application_commands=True),
        }
        cat = guild.get_channel(self.ds.get("category_id", 0)) or discord.utils.get(guild.categories, name=CATEGORY_NAME)
        if not isinstance(cat, discord.CategoryChannel):
            cat = await guild.create_category(CATEGORY_NAME, overwrites=base, reason="MiUnlock Server")
        else:
            await cat.edit(overwrites=base)
        self.ds["category_id"] = cat.id
        for key, name in (("status_id", STATUS_NAME), ("logs_id", LOGS_NAME)):
            ch = self._chan(key) or discord.utils.get(cat.text_channels, name=name)
            if ch is None:
                ch = await guild.create_text_channel(name, category=cat, overwrites=base, reason="MiUnlock Server")
            else:
                await ch.edit(category=cat, overwrites=base)
            self.ds[key] = ch.id
        self.store.write(STATE_FILE, self.ds)

    async def refresh_status(self) -> None:
        ch = self._chan("status_id")
        if ch is None:
            return
        emb = status_embed(self.reporter.snapshot(), self.cfg)
        msg = None
        if self.ds.get("status_message_id"):
            try:
                msg = await ch.fetch_message(self.ds["status_message_id"])
            except discord.NotFound:
                msg = None
        if msg is None:
            msg = await ch.send(embed=emb)
            self.ds["status_message_id"] = msg.id
            self.store.write(STATE_FILE, self.ds)
            try:
                await msg.pin()
            except discord.HTTPException:
                pass
        else:
            await msg.edit(embed=emb)

    async def _pump(self) -> None:
        """A cada 5 s: despeja eventos no #logs e atualiza o painel (quando mudou, ou a cada 60 s)."""
        last_full = 0.0
        while not self.client.is_closed():
            try:
                logs = self._chan("logs_id")
                for ev in self.reporter.drain_events():
                    if logs:
                        await logs.send(embed=log_embed(ev, self.cfg))
                dirty = self.reporter.consume_dirty()
                if dirty or time.monotonic() - last_full > 60:
                    await self.refresh_status()
                    last_full = time.monotonic()
            except Exception:
                log.exception("Falha ao atualizar os canais do Discord")
            await asyncio.sleep(5)

    # ---------------------------------------------------------- login
    async def after_login_step(self, interaction: discord.Interaction, sess: LoginSession, methods: List[str]) -> None:
        if methods:
            sess.methods = methods
            await interaction.followup.send(
                embed=msg_embed(INFO, "Verificação necessária",
                                "A Xiaomi exige um código. Escolha onde receber (e-mail ou SMS)."),
                view=MethodView(self, sess), ephemeral=True)
            return
        try:
            cookies = sess.pp.passport_cookies()
            if sess.service == "apply":
                fresh = await asyncio.to_thread(exchange_bbs, cookies, self.cfg.proxy)
                self.store.write("apply_session.json", {
                    "passport": cookies,
                    "service": {"token": fresh["token"], "device_id": fresh["device_id"],
                                "user_id": fresh["user_id"], "obtained_at": time.time()},
                })
                self.reporter.update(session_saved=True, auth="autenticado", uid=str(fresh["user_id"]),
                                     token_renewed_ns=time.time_ns())
                self.reporter.event(OK, "Login concluído", f"Sessão do Mi Community salva (uid {fresh['user_id']}).")
            else:
                sess_unlock = await asyncio.to_thread(build_unlock_session, cookies, self.cfg.proxy)
                self.store.write("unlock_session.json", sess_unlock)
                self.reporter.update(unlock_session=session_valid(sess_unlock))
                self.reporter.event(OK, "Login unlock concluído", f"Sessão do serviço unlock salva (uid {cookies['userId']}).")
        except Exception as exc:
            await interaction.followup.send(embed=msg_embed(ERROR, "Login incompleto", str(exc)), ephemeral=True)
            return
        finally:
            self.login = None
        await interaction.followup.send(
            embed=wizard_embed(self.reporter.snapshot(), "✅ Login concluído."), view=WizardView(self), ephemeral=True)

    # ---------------------------------------------------------- comandos
    def _register(self) -> None:
        tree, app = self.tree, self

        async def owner_only(interaction: discord.Interaction) -> bool:
            return await app.is_owner(interaction.user.id)

        @tree.command(name="setup", description="Configura o MiUnlock Server passo a passo (só o dono)")
        @app_commands.check(owner_only)
        async def setup(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await app.ensure_channels()
            snap = app.reporter.snapshot()
            snap["session_saved"] = bool(app.store.read("apply_session.json"))
            snap["unlock_session"] = session_valid(app.store.read("unlock_session.json"))
            snap["device_token"] = bool(app.store.read("device_token.json"))
            app.reporter.update(session_saved=snap["session_saved"], unlock_session=snap["unlock_session"],
                                device_token=snap["device_token"])
            await interaction.followup.send(embed=wizard_embed(snap), view=WizardView(app), ephemeral=True)

        @tree.command(name="status", description="Mostra e atualiza o painel de status")
        @app_commands.check(owner_only)
        async def status(interaction: discord.Interaction) -> None:
            await interaction.response.send_message(
                embed=status_embed(app.reporter.snapshot(), app.cfg), ephemeral=True)
            await app.refresh_status()

        @tree.command(name="iniciar", description="Inicia o envio automático diário")
        @app_commands.check(owner_only)
        async def start(interaction: discord.Interaction) -> None:
            if not app.store.read("apply_session.json"):
                await interaction.response.send_message(
                    embed=msg_embed(WARN, "Sem sessão", "Use /setup primeiro."), ephemeral=True)
                return
            started = await asyncio.to_thread(app.runner_handle.start)
            app.reporter.event(OK if started else INFO, "Daemon iniciado" if started else "Daemon já estava rodando")
            await interaction.response.send_message(
                embed=msg_embed(OK if started else INFO, "Iniciado" if started else "Já estava rodando"), ephemeral=True)

        @tree.command(name="parar", description="Para o envio automático (o bot continua online)")
        @app_commands.check(owner_only)
        async def stop(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await asyncio.to_thread(app.runner_handle.stop)
            app.reporter.event(WARN, "Daemon parado", "Parado pelo dono (/parar).")
            await interaction.followup.send(embed=msg_embed(WARN, "Parado"), ephemeral=True)

        @tree.command(name="fuso", description="Define o seu fuso para exibir horários (ex.: America/Fortaleza ou GMT-3)")
        @app_commands.describe(nome="Nome IANA (America/Sao_Paulo) ou deslocamento (GMT-3)")
        @app_commands.check(owner_only)
        async def fuso(interaction: discord.Interaction, nome: str) -> None:
            if not tz.is_valid_tz(nome):
                await interaction.response.send_message(
                    embed=msg_embed(ERROR, "Fuso inválido", "Exemplos: `America/Fortaleza`, `America/Sao_Paulo`, `GMT-3`."),
                    ephemeral=True)
                return
            app.cfg.user_timezone = nome.strip()
            settings = app.store.read("settings.json", {}) or {}
            settings["user_timezone"] = app.cfg.user_timezone
            app.store.write("settings.json", settings)
            app.reporter.update(tz_changed_ns=time.time_ns())
            await interaction.response.send_message(
                embed=msg_embed(OK, "Fuso atualizado", times_block(time.time_ns(), app.cfg)), ephemeral=True)

        @tree.command(name="sair", description="Apaga as sessões salvas e para o envio")
        @app_commands.check(owner_only)
        async def logout(interaction: discord.Interaction) -> None:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await asyncio.to_thread(app.runner_handle.stop)
            for name in ("apply_session.json", "unlock_session.json", "device_token.json"):
                app.store.delete(name)
            app.reporter.update(session_saved=False, auth="sem sessão", unlock_session=False, device_token=False,
                                granted=False)
            app.reporter.event(WARN, "Sessões apagadas", "Use /setup para entrar de novo.")
            await interaction.followup.send(embed=msg_embed(WARN, "Sessões apagadas"), ephemeral=True)

        @tree.error
        async def on_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
            if isinstance(error, app_commands.CheckFailure):
                text = "Só o dono pode usar este bot."
            else:
                log.exception("Erro em comando", exc_info=error)
                text = f"Erro: {type(error).__name__}"
            send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
            await send(embed=msg_embed(ERROR, "Não deu", text), ephemeral=True)

        @self.client.event
        async def on_ready() -> None:
            if app._ready_once:
                return
            app._ready_once = True
            await app._on_first_ready()

    async def _on_first_ready(self) -> None:
        client = self.client
        guild = client.get_guild(self.cfg.discord_guild_id) if self.cfg.discord_guild_id else None
        if guild is None and len(client.guilds) == 1:
            guild = client.guilds[0]
        if guild is None:
            log.error("Não sei em qual servidor atuar: informe discord_bot.guild_id (ou convide o bot a um só servidor).")
            return
        self.guild = guild
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        await self.ensure_channels()
        # depois de reiniciar a VPS: se já existe sessão, volta a rodar sozinho (24/7)
        self.reporter.update(daemon_running=False, phase="iniciando")
        self.reporter.event(INFO, "Bot online", f"Fuso da máquina: {tz.gmt_label(tz.offset_of(tz.server_tz()))}. "
                                              f"Pequim (GMT+8) é a referência do envio.")
        if self.store.read("apply_session.json"):
            await asyncio.to_thread(self.runner_handle.start)
        else:
            self.reporter.update(phase="aguardando /setup")
        self._pump_task = asyncio.create_task(self._pump())


def run_bot(cfg: Config, store: Store) -> int:
    if not cfg.discord_bot_token:
        print("Falta o token do bot: defina discord_bot.token no config.json ou MIUNLOCK_DISCORD_BOT_TOKEN.")
        return 2
    app = BotApp(cfg, store)
    perms = discord.Permissions(view_channel=True, send_messages=True, embed_links=True, read_message_history=True,
                                manage_channels=True, manage_roles=True)
    log.info("Convite do bot (escopos bot + applications.commands): permissions=%s", perms.value)
    try:
        app.client.run(cfg.discord_bot_token, log_handler=None)
    finally:
        app.runner_handle.stop()
    return 0
