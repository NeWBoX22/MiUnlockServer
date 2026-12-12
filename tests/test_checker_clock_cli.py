from datetime import datetime

from miunlock_server.checker import check_account
from miunlock_server.clock import BEIJING, SEC, format_bj, next_midnight_bj_ns, parse_bj
from miunlock_server.cli import parse_token_text
from miunlock_server.community import StateResult
from miunlock_server.unlock_status import Outcome, domain_for_zone, zone_for_region


def bbs(**kw):
    return lambda: StateResult(**kw)


def test_token_success_skips_bbs():
    def boom():
        raise AssertionError("bbs não deveria ser chamado")
    st = check_account(boom, lambda: Outcome(True, code=0))
    assert st.granted and st.source == "token"


def test_wait_hours_means_granted():
    st = check_account(bbs(code=2, message="x", is_pass=4, button_state=1),
                       lambda: Outcome(False, "ждём", 20036, wait_hours=60))
    assert st.granted and st.wait_hours == 60


def test_not_bound_defers_to_bbs():
    st = check_account(bbs(code=1, message="ok", deadline="2026-11-16"), lambda: Outcome(False, "nb", 20031))
    assert st.granted and st.source == "bbs" and st.deadline == "2026-11-16"


def test_network_error_is_not_denial():
    st = check_account(bbs(code=2, message="x"), lambda: Outcome(False, "timeout", None))
    assert not st.granted and st.can_apply and not st.failed


def test_unknown_bbs_is_failure_not_denial():
    st = check_account(bbs(code=0, message="busy"), None)
    assert st.failed and not st.can_apply and not st.granted


def test_no_sources_does_not_invent_status():
    st = check_account(None, None)
    assert st.failed and "Status desconhecido" in st.message


def test_no_bbs_and_transport_failure_mentions_network():
    st = check_account(None, lambda: Outcome(False, "x", None))
    assert st.failed and "Sem conexão" in st.message


def test_blocked_and_too_new():
    b = check_account(bbs(code=3, message="", deadline="2026-12-01 00:00"), None)
    assert not b.can_apply and b.deadline == "2026-12-01 00:00"
    assert check_account(bbs(code=4, message=""), None).too_new


def test_login_required_flag():
    st = check_account(bbs(code=-1, message="login", raw_code=100004), None)
    assert st.failed and st.needs_login


def test_next_midnight_beijing():
    # 2026-08-06 15:59:59 UTC == 2026-08-06 23:59:59 em Pequim -> meia-noite em 1 s
    t = int(datetime(2026, 8, 6, 15, 59, 59, tzinfo=BEIJING).timestamp()) - 8 * 3600 + 8 * 3600
    now = int(datetime(2026, 8, 6, 23, 59, 59, tzinfo=BEIJING).timestamp()) * SEC
    assert next_midnight_bj_ns(now) - now == SEC
    just_after = int(datetime(2026, 8, 7, 0, 0, 1, tzinfo=BEIJING).timestamp()) * SEC
    assert format_bj(next_midnight_bj_ns(just_after)).startswith("2026-08-08 00:00:00")


def test_parse_bj():
    assert parse_bj("2026-08-07 00:00") == int(datetime(2026, 8, 7, tzinfo=BEIJING).timestamp()) * SEC
    assert parse_bj("lixo") is None


def test_zones():
    assert zone_for_region("LV") == "Europe" and zone_for_region("br") == "Singapore"
    assert domain_for_zone("???") == "https://unlock.update.intl.miui.com"


def test_parse_token_text():
    assert parse_token_text("(bootloader) token: AAAA\n(bootloader) token: BBBB\nfinished") == "AAAABBBB"
    raw = "VQEBIgEQD_zAEg4MkusFZBGwVMbe_AMEZGFkYQIIAAAEWgwmsRg"
    assert parse_token_text(raw) == raw
    assert parse_token_text("FAILED: unknown command") == ""
