from miunlock_server.community import parse_apply, parse_state, recommended_delay


def test_state_granted():
    r = parse_state({"code": 0, "data": {"is_pass": 1, "button_state": 1, "deadline_format": "2027-08-06 00:00"}})
    assert r.code == 1 and "2027-08-06" in r.message and r.is_pass == 1


def test_state_can_apply_blocked_new_unknown():
    assert parse_state({"code": 0, "data": {"is_pass": 4, "button_state": 1}}).code == 2
    blocked = parse_state({"code": 0, "data": {"is_pass": 4, "button_state": 2, "deadline_format": "2026-12-01 00:00"}})
    assert blocked.code == 3 and blocked.deadline == "2026-12-01 00:00"
    assert parse_state({"code": 0, "data": {"is_pass": 4, "button_state": 3}}).code == 4
    unk = parse_state({"code": 0, "data": {"is_pass": 7, "button_state": 9}})
    assert unk.code == 5 and "is_pass=7" in unk.message


def test_state_login_required():
    r = parse_state({"code": 100004})
    assert r.code == -1 and r.raw_code == 100004


def test_apply_results():
    assert parse_apply({"code": 0, "data": {"apply_result": 1}}).successful
    q = parse_apply({"code": 0, "data": {"apply_result": 3, "deadline_format": "2026-08-07 00:00"}})
    assert q.code == 3 and not q.successful
    maybe = parse_apply({"code": 100003, "message": "system busy"})
    assert maybe.code == 7 and maybe.needs_state_check and not maybe.successful
    unk = parse_apply({"code": 0, "data": {"apply_result": 9}})
    assert unk.code == 6 and unk.needs_state_check and "apply_result=9" in unk.message
    err = parse_apply({"code": 100500, "message": "system busy"})
    assert err.code == -1 and "system busy" in err.message


def test_recommended_delay_in_steps_and_bounds():
    d = recommended_delay([200, 210, 220, 230, 240, 250, 900])
    assert d % 50 == 0 and 50 <= d <= 3000
    assert recommended_delay([1, 1, 1]) == 100  # 0,5 + 0 + 50 de folga = 50,5 -> sobe para o próximo passo de 50
