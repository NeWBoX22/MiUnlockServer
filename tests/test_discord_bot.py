import time
from pathlib import Path

from miunlock_server import tz
from miunlock_server.clock import BEIJING, SEC
from miunlock_server.community import ApplyResult, parse_apply
from miunlock_server.config import Config
from miunlock_server.events import ERROR, OK, Reporter
from miunlock_server.notify import Notifier
from miunlock_server.runner import Runner
from miunlock_server.store import Store


def cfg(tmp_path: Path) -> Config:
    return Config(home=tmp_path, user_timezone="America/Fortaleza")


def test_tz_labels_and_difference():
    assert tz.gmt_label(tz.offset_of(BEIJING)) == "GMT+8"
    assert tz.gmt_label(tz.offset_of(tz.load_tz("America/Fortaleza"))) == "GMT-3"
    z = tz.describe_zones("America/Fortaleza")
    assert z["bj_ahead_of_user_h"] == 11.0
    assert tz.is_valid_tz("GMT-3") and not tz.is_valid_tz("Marte/Olympus")


def test_send_time_does_not_depend_on_machine_tz(monkeypatch):
    from miunlock_server.clock import next_midnight_bj_ns
    now = 1_797_000_000 * SEC
    a = next_midnight_bj_ns(now)
    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    time.tzset()
    assert next_midnight_bj_ns(now) == a
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()


def test_parse_apply_keeps_deadline():
    r = parse_apply({"code": 0, "data": {"apply_result": 3, "deadline_format": "2026-12-14"}})
    assert r.code == 3 and r.deadline == "2026-12-14" and not r.successful


def test_reporter_persists_and_drains(tmp_path):
    store = Store(tmp_path)
    rep = Reporter(store)
    rep.update(auth="autenticado")
    assert rep.bump_attempt("2026-12-14") == 1 and rep.bump_attempt("2026-12-14") == 2
    rep.event(OK, "a")
    rep.event(ERROR, "b", "texto")
    assert [e.title for e in rep.drain_events()] == ["a", "b"] and rep.drain_events() == []
    assert Reporter(store).snapshot()["attempts_total"] == 2  # sobreviveu ao reinício
    assert "senha" not in (tmp_path / "status.json").read_text().lower()


def test_embeds_render(tmp_path):
    from miunlock_server.discord_bot import log_embed, status_embed, wizard_embed
    c = cfg(tmp_path)
    rep = Reporter()
    now = time.time_ns()
    rep.update(session_saved=True, auth="autenticado", daemon_running=True, phase="aguardando a janela",
               next_send_ns=now + 3600 * SEC, lead_ms=150, rtts_ms=[80, 90], ntp_synced=True,
               last_attempt={"sent_ns": now, "received_ns": now + 400_000_000, "ok": False,
                             "message": "Limite de pedidos esgotado", "dry_run": False})
    emb = status_embed(rep.snapshot(), c, now)
    names = [f.name for f in emb.fields]
    assert any("Autenticação" in n for n in names) and any("Próximo envio" in n for n in names)
    assert all(len(f.value) <= 1024 for f in emb.fields) and len(emb) < 6000
    rep.event(ERROR, "Pedido não aceito", "x" * 5000)
    ev = rep.drain_events()[0]
    assert len(log_embed(ev, c).description) <= 3500
    assert "✅" in wizard_embed({"session_saved": True}).description


class FakeClient:
    def __init__(self, result):
        self.result = result
    def warm_up(self): pass
    def measure(self): return [80, 90, 85], 100
    def state(self): raise AssertionError("não deveria consultar")
    def apply(self): return self.result


def test_rejected_with_deadline_sleeps_and_reports(tmp_path, monkeypatch):
    c, store = cfg(tmp_path), Store(tmp_path)
    rep = Reporter(store)
    r = Runner(c, store, Notifier(c, store), test_in_s=0.3, reporter=rep)
    monkeypatch.setattr(r.clock, "sync", lambda: False)
    monkeypatch.setattr(r, "status", lambda client: type("S", (), {"granted": False, "message": "m"})())
    deadline = time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 3 * 86400 + 8 * 3600))
    res = r._attempt(FakeClient(ApplyResult(3, "Limite de pedidos esgotado", 1, deadline=deadline)))
    assert res.kind == "rejected" and res.retry_ns > 0 and res.sleep_s >= 600
    r._notify(res)
    ev = rep.drain_events()
    assert ev and ev[0].title == "Pedido não aceito" and "Nova tentativa" in ev[0].text
    snap = rep.snapshot()
    assert snap["attempts_total"] == 1 and snap["last_attempt"]["ok"] is False
    r._notify(res)  # repetição idêntica não faz spam
    assert rep.drain_events() == []
